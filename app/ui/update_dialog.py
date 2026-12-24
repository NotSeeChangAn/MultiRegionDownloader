"""更新对话框：显示新版本说明、下载进度并触发重启安装。"""
from __future__ import annotations

import logging
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QHBoxLayout,
                               QLabel, QMessageBox, QProgressBar, QPushButton,
                               QTextBrowser, QVBoxLayout)

from app.config import APP_NAME, BASE_DIR, VERSION
from app.services import Services
from app.update import (ReleaseInfo, UpdateError, download, extract,
                        is_frozen, launch_apply, launch_apply_patch)

logger = logging.getLogger(__name__)


class _Worker(QObject):
    progress = Signal(int, int)
    finished = Signal(bool, str)

    def __init__(self, info: ReleaseInfo, settings: dict, work: Path) -> None:
        super().__init__()
        self.info = info
        self.settings = settings
        self.work = work

    def run(self) -> None:
        try:
            package = download(self.info, self.work / "pkg", self.settings,
                               lambda done, total: self.progress.emit(done, total))
            root = extract(package, self.work / "build", patch=self.info.is_patch)
            self.finished.emit(True, str(root))
        except UpdateError as exc:
            self.finished.emit(False, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("下载更新失败")
            self.finished.emit(False, f"{exc}")


class UpdateDialog(QDialog):
    def __init__(self, services: Services, info: ReleaseInfo, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.info = info
        self._root: Path | None = None
        self._patch = bool(info.is_patch)
        self._speed = 0.0
        self.setWindowTitle(f"{APP_NAME} 更新")
        self.setModal(True)
        self.resize(620, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        title = QLabel(f"发现新版本 v{info.version}")
        title.setObjectName("pageHeader")
        root.addWidget(title)

        kind = "增量补丁" if info.is_patch else "完整安装包"
        sub = QLabel(f"当前版本 v{VERSION} · {kind} {_human_size(info.asset_size)}"
                     " · 多通道自动择优 + 分段并发下载")
        sub.setObjectName("muted")
        sub.setWordWrap(True)
        root.addWidget(sub)

        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMinimumHeight(120)
        body = info.notes or "（该版本没有填写更新说明）"
        try:
            self.notes.setMarkdown(body)
        except Exception:  # noqa: BLE001
            self.notes.setPlainText(body)
        root.addWidget(self.notes, 1)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setVisible(False)
        root.addWidget(self.bar)

        self.status = QLabel("")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        root.addWidget(self.status)

        row = QHBoxLayout()
        if info.page_url:
            link = QLabel(f'<a href="{info.page_url}">打开发布页</a>')
            link.setOpenExternalLinks(True)
            row.addWidget(link)
        row.addStretch(1)
        self.btn_file = QPushButton("已有安装包…")
        self.btn_file.setToolTip("网速慢时可以用浏览器或下载工具手动下好 zip，再从这里选择安装")
        self.btn_later = QPushButton("稍后")
        self.btn_now = QPushButton("立即更新")
        self.btn_now.setObjectName("primary")
        row.addWidget(self.btn_file)
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_now)
        root.addLayout(row)

        self.btn_later.clicked.connect(self.reject)
        self.btn_now.clicked.connect(self.start_download)
        self.btn_file.clicked.connect(self.pick_local_package)

        if not is_frozen():
            self.btn_now.setEnabled(False)
            self.status.setText("当前是源码方式运行，自动更新只在打包后的 EXE 里生效。")

    # ------------------------------------------------------------ 手工安装
    def pick_local_package(self) -> None:
        """用用户自己下好的 zip 完成更新（不联网也能升级）。"""
        path, _ = QFileDialog.getOpenFileName(self, "选择更新安装包", "", "安装包 (*.zip)")
        if not path:
            return
        package = Path(path)
        self.status.setText("正在解压安装包…")
        self.btn_now.setEnabled(False)
        self.btn_file.setEnabled(False)
        self.btn_later.setEnabled(False)
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            work = Path(tempfile.gettempdir()) / "MultiRegionDownloader_update" / "local"
            patch = package.name.startswith("MultiRegionDownloader_Patch")
            root = extract(package, work, patch=patch)
        except UpdateError as exc:
            QApplication.restoreOverrideCursor()
            self.status.setText(f"无法使用该安装包：{exc}")
            self.btn_now.setEnabled(True)
            self.btn_file.setEnabled(True)
            self.btn_later.setEnabled(True)
            return
        finally:
            if QApplication.overrideCursor() is not None:
                QApplication.restoreOverrideCursor()
        self._patch = patch
        self._on_finished(True, str(root))

    # ------------------------------------------------------------ 下载
    def start_download(self) -> None:
        if not is_frozen():
            return
        self.btn_now.setEnabled(False)
        self.btn_later.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        self.status.setText("正在探测下载通道…（会自动挑选最快的线路，无需代理设置）")
        self._started = time.time()
        self._last = (0.0, 0)
        self._speed = 0.0
        work = Path(tempfile.gettempdir()) / "MultiRegionDownloader_update" / self.info.version
        self.worker = _Worker(self.info, self.services.repo.all_settings(), work)
        # 明确用队列连接：worker 在 python 线程里跑，界面更新必须在主线程执行
        self.worker.progress.connect(self._on_progress, Qt.QueuedConnection)
        self.worker.finished.connect(self._on_finished, Qt.QueuedConnection)
        threading.Thread(target=self.worker.run, daemon=True).start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setValue(int(done * 1000 / total))
        now = time.time()
        last_time, last_done = self._last
        if now - last_time >= 0.4 and done >= last_done:
            self._speed = (done - last_done) / 1048576 / max(now - last_time, 0.001)
            self._last = (now, done)
        speed = self._speed
        text = f"正在下载 {_human_size(done)} / {_human_size(total)}"
        if speed > 0.01:
            text += f" · {speed:.1f} MB/s"
            if total > done:
                text += f" · 剩余约 {int((total - done) / 1048576 / speed)} 秒"
        self.status.setText(text)

    def _on_finished(self, ok: bool, message: str) -> None:
        if not ok:
            self.bar.setVisible(False)
            self.btn_now.setEnabled(True)
            self.btn_file.setEnabled(True)
            self.btn_later.setEnabled(True)
            self.status.setText(f"更新失败：{message}")
            return
        self._root = Path(message)
        self.bar.setValue(1000)
        self.status.setText("更新文件已就绪，点击「确定」后软件会重启并完成更新。")
        kind = "增量补丁" if self._patch else "安装包"
        answer = QMessageBox.question(
            self, "准备安装更新",
            f"新版本 v{self.info.version} 的{kind}已准备就绪。\n"
            "点击「确定」后当前窗口会关闭，随后自动替换文件并重新启动。\n"
            "正在运行的下载任务会被暂停，重启后可以继续。",
        )
        if answer != QMessageBox.Yes:
            self.btn_later.setEnabled(True)
            self.btn_now.setEnabled(True)
            return
        self.apply_now()

    def apply_now(self) -> None:
        if not self._root:
            return
        try:
            if self._patch:
                launch_apply_patch(self._root, BASE_DIR)
            else:
                launch_apply(self._root, BASE_DIR)
        except UpdateError as exc:
            QMessageBox.critical(self, "无法完成更新", str(exc))
            return
        logger.info("已启动更新进程，准备退出当前版本 %s", VERSION)
        window = self.parent()
        if hasattr(window, "_allow_close"):
            window._allow_close = True  # type: ignore[attr-defined]
        try:
            self.services.shutdown()
        except Exception:  # noqa: BLE001
            logger.exception("退出前关闭服务失败")
        from PySide6.QtWidgets import QApplication

        QApplication.instance().quit()


def _human_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} GB"
