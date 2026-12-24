"""更新对话框端到端测试（用本地 HTTP 服务当下载源，几秒跑完）。

验证：点「立即更新」→ 进度条与状态文字更新 → 下载与 SHA256 校验通过 →
弹出确认框（自动选“否”，不会真的替换本机文件）。

注意：主线程用 processEvents + sleep 等事件，而不是 QTest.qWait，后者在 Windows
上会让 python 写的本地 HTTP 服务线程拿不到 GIL，测试会误判为卡住。

用法：python tests/ui_update_e2e.py <安装包路径>
输出：docs/screenshots/update_progress.png
"""
from __future__ import annotations

import http.server
import shutil
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.config import VERSION  # noqa: E402
from app.update import ReleaseInfo, sha256_of  # noqa: E402
from app.ui import update_dialog as dialog_module  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "docs" / "screenshots" / "update_progress.png"


class _RepoStub:
    def __init__(self, settings: dict) -> None:
        self._settings = settings

    def all_settings(self) -> dict:
        return dict(self._settings)


class _ServicesStub:
    def __init__(self, settings: dict) -> None:
        self.repo = _RepoStub(settings)

    def shutdown(self) -> None:  # pragma: no cover - 测试里不会走到替换
        pass


def _serve(directory: Path, rate_mbps: float = 0.0) -> tuple[socketserver.TCPServer, int]:
    """本地静态服务；rate_mbps>0 时按该速率发送，用来截“下载中”的画面。"""

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, directory=str(directory), **kwargs)

        def copyfile(self, source, outputfile) -> None:
            if rate_mbps <= 0:
                return super().copyfile(source, outputfile)
            chunk = int(rate_mbps * 1048576 / 8 / 20)  # 20 次/秒
            while True:
                data = source.read(chunk)
                if not data:
                    break
                outputfile.write(data)
                time.sleep(0.05)

        def log_message(self, *args) -> None:  # 少刷点日志
            pass

    httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
    httpd.allow_reuse_address = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, httpd.server_address[1]


def _pump(app: QApplication, seconds: float) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.03)


def main() -> int:
    argv = [item for item in sys.argv[1:] if not item.startswith("--")]
    new_version = "1.2.0"
    old_version = "1.1.2"
    for item in sys.argv[1:]:
        if item.startswith("--version="):
            new_version = item.split("=", 1)[1]
        elif item.startswith("--current="):
            old_version = item.split("=", 1)[1]
    package = (Path(argv[0]).resolve() if argv
               else ROOT / "release" / f"MultiRegionDownloader_v{VERSION}.zip")
    if not package.exists():
        print(f"找不到安装包：{package}")
        return 1

    # 清掉上次留下的临时文件，否则下载会直接命中已完成的包、看不到进度
    leftover = Path(tempfile.gettempdir()) / "MultiRegionDownloader_update" / new_version
    if leftover.exists():
        shutil.rmtree(leftover, ignore_errors=True)

    httpd, port = _serve(package.parent, rate_mbps=5.0)
    info = ReleaseInfo(
        version=new_version,
        tag=f"v{new_version}",
        notes="更新下载提速：多通道实测择优 + 分段并发；新增增量补丁更新，升级只下改动的文件。",
        page_url="https://example.com/releases",
        asset_name=package.name,
        asset_url=f"http://127.0.0.1:{port}/{package.name}",
        asset_size=package.stat().st_size,
        asset_digest=f"sha256:{sha256_of(package)}",
    )
    # 截图上「当前版本」用真实的上一版版本号，别出现测试用的假版本
    dialog_module.VERSION = old_version
    print(f"本地源：{info.asset_url}  {info.asset_size} 字节", flush=True)

    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(app, "dark")

    dialog_module.is_frozen = lambda: True  # 让「立即更新」可点
    # 安全阀：任何情况下都不要真的触发文件替换
    applied: list[tuple[Path, Path]] = []
    dialog_module.launch_apply = lambda new_root, install_dir: applied.append(
        (new_root, install_dir)
    )
    dialog = dialog_module.UpdateDialog(_ServicesStub({}), info)
    dialog.show()
    _pump(app, 0.4)

    answered = {"no": 0}

    def answer_no() -> None:
        for widget in app.topLevelWidgets():
            if isinstance(widget, QMessageBox) and widget.isVisible():
                button = widget.button(QMessageBox.No)
                if button is not None:
                    answered["no"] += 1
                    print("  自动选择「否」关闭确认框", flush=True)
                    button.click()

    # 完成后弹出的确认框是模态的，用定时器在它的嵌套事件循环里自动选「否」
    from PySide6.QtCore import QTimer

    guard = QTimer()
    guard.timeout.connect(answer_no)
    guard.start(300)

    dialog.btn_now.click()
    print("已点击「立即更新」，开始下载…", flush=True)

    shots = []
    saved = {"mid": False}
    start = time.time()
    while time.time() - start < 300:
        app.processEvents()
        value = dialog.bar.value()
        text = dialog.status.text()
        if value > 0 and not shots:
            shots.append(value)
            print(f"  进度已走动：{value / 10:.0f}%  {text}", flush=True)
        if value >= 560 and not saved["mid"]:
            # 截“下载中”的画面，能同时看到进度、速度与剩余时间
            saved["mid"] = True
            dialog.grab().save(str(OUT))
            print(f"  已截取下载中画面：{value / 10:.0f}%  {text}", flush=True)
        if "已就绪" in text or "更新失败" in text:
            break
        time.sleep(0.03)

    if not saved["mid"]:
        dialog.grab().save(str(OUT))
    _pump(app, 0.3)
    print(f"最终状态：{dialog.status.text()}", flush=True)
    print(f"进度：{dialog.bar.value() / 10:.0f}%  确认框次数：{answered['no']}", flush=True)
    print(f"截图：{OUT}", flush=True)

    ok = dialog.bar.value() >= 1000 and answered["no"] >= 1 and "已就绪" in dialog.status.text()
    print(f"是否触发替换：{len(applied)} 次（应为 0）", flush=True)
    ok = ok and not applied
    dialog.close()
    httpd.shutdown()
    print("E2E OK" if ok else "E2E FAILED")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
