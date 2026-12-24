"""更新对话框：显示新版本说明、下载进度并触发重启安装。"""
from __future__ import annotations

import logging
import tempfile
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox,
                               QProgressBar, QPushButton, QTextBrowser,
                               QVBoxLayout)

from app.config import APP_NAME, BASE_DIR, VERSION
from app.services import Services
from app.update import (ReleaseInfo, UpdateError, download, extract,
                        is_frozen, launch_apply)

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
            root = extract(package, self.work / "build")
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
        self.setWindowTitle(f"{APP_NAME} 更新")
        self.setModal(True)
        self.resize(620, 460)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        title = QLabel(f"发现新版本 v{info.version}")
        title.setObjectName("pageHeader")
        root.addWidget(title)

        sub = QLabel(f"当前版本 v{VERSION} · 安装包 {_human_size(info.asset_size)}")
        sub.setObjectName("muted")
        root.addWidget(sub)

        self.notes = QTextBrowser()
        self.notes.setOpenExternalLinks(True)
        self.notes.setMinimumHeight(200)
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
        self.btn_later = QPushButton("稍后")
        self.btn_now = QPushButton("立即更新")
        self.btn_now.setObjectName("primary")
        row.addWidget(self.btn_later)
        row.addWidget(self.btn_now)
        root.addLayout(row)

        self.btn_later.clicked.connect(self.reject)
        self.btn_now.clicked.connect(self.start_download)

        if not is_frozen():
            self.btn_now.setEnabled(False)
            self.status.setText("当前是源码方式运行，自动更新只在打包后的 EXE 里生效。")

    # ------------------------------------------------------------ 下载
    def start_download(self) -> None:
        if not is_frozen():
            return
        self.btn_now.setEnabled(False)
        self.btn_later.setEnabled(False)
        self.bar.setVisible(True)
        self.bar.setValue(0)
        self.status.setText("正在下载安装包…")
        work = Path(tempfile.gettempdir()) / "MultiRegionDownloader_update" / self.info.version
        self.worker = _Worker(self.info, self.services.repo.all_settings(), work)
        # 明确用队列连接：worker 在 python 线程里跑，界面更新必须在主线程执行
        self.worker.progress.connect(self._on_progress, Qt.QueuedConnection)
        self.worker.finished.connect(self._on_finished, Qt.QueuedConnection)
        threading.Thread(target=self.worker.run, daemon=True).start()

    def _on_progress(self, done: int, total: int) -> None:
        if total > 0:
            self.bar.setValue(int(done * 1000 / total))
        self.status.setText(f"正在下载安装包… {_human_size(done)} / {_human_size(total)}")

    def _on_finished(self, ok: bool, message: str) -> None:
        if not ok:
            self.bar.setVisible(False)
            self.btn_now.setEnabled(True)
            self.btn_later.setEnabled(True)
            self.status.setText(f"更新失败：{message}")
            return
        self._root = Path(message)
        self.bar.setValue(1000)
        self.status.setText("安装包已就绪，点击「确定」后软件会重启并完成更新。")
        answer = QMessageBox.question(
            self, "准备安装更新",
            f"新版本 v{self.info.version} 已下载完成。\n"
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
