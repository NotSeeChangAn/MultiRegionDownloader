"""多地区 IP 下载管理器 —— 程序入口。"""
from __future__ import annotations

import logging
import os
import sys
import traceback
from pathlib import Path

# 保证源码目录在 sys.path 中（PyInstaller 冻结时同样有效）
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.config import APP_NAME, APP_NAME_EN, VERSION  # noqa: E402
from app.utils.logging_setup import set_log_level, setup_logging  # noqa: E402


def _set_app_id() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(f"{APP_NAME_EN}.{VERSION}")
    except Exception:
        pass


def _install_excepthook() -> None:
    def hook(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        logging.getLogger("uncaught").error(
            "未捕获异常：%s", "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        )

    sys.excepthook = hook


def main() -> int:
    # 更新进程：由新版本 exe 带着 --apply-update / --apply-patch 启动，
    # 替换文件后重新拉起正式程序
    if "--apply-update" in sys.argv or "--apply-patch" in sys.argv:
        from app.update import run_apply_from_argv

        return run_apply_from_argv(sys.argv)

    setup_logging("INFO")
    _set_app_id()
    _install_excepthook()

    from PySide6.QtWidgets import QApplication, QMessageBox

    from PySide6.QtGui import QIcon

    from app.config import ICON_PATH
    from app.services import Services
    from app.ui.main_window import MainWindow
    from app.ui.theme import apply_theme

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_NAME_EN)
    app.setQuitOnLastWindowClosed(False)
    if ICON_PATH.exists():
        app.setWindowIcon(QIcon(str(ICON_PATH)))

    apply_theme(app)

    try:
        services = Services()
    except Exception as exc:
        logging.exception("初始化失败")
        QMessageBox.critical(None, "启动失败", f"数据库或服务初始化失败：\n{exc}")
        return 1

    apply_theme(app, services.repo.get_setting("ui_theme", "dark"))
    services.apply_settings()
    set_log_level(services.repo.get_setting("log_level", "INFO"))

    window = MainWindow(services)
    window.show()
    logging.getLogger("main").info("%s v%s 已启动", APP_NAME, VERSION)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
