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

    # 浏览器 worker：独立进程承载一个浏览器会话（每标签一个进程才能做到代理隔离）
    if "--browser-worker" in sys.argv:
        from app.browser.worker import run_worker_from_argv

        return run_worker_from_argv(sys.argv)

    # 打包自检：离屏构造主窗口与全部页面，用于验证 EXE 是否完整（不写真实数据库）
    if "--selftest" in sys.argv:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import tempfile

        from PySide6.QtWidgets import QApplication

        from app.services import Services
        from app.ui.main_window import MainWindow

        app = QApplication(sys.argv)
        tmp = Path(tempfile.mkdtemp(prefix="mrd-selftest-"))
        services = Services(db_path=tmp / "selftest.db")
        window = MainWindow(services)
        count = window.stack.count()
        names = [window.nav.item(i).text() for i in range(window.nav.count())]
        page_items = [p for p in getattr(window, "_nav_pages", []) if p is not None]
        print(f"SELFTEST pages={count} nav_items={len(names)} nav_pages={len(page_items)}")
        print("SELFTEST pages list: " + " / ".join(names))
        print(f"SELFTEST browser={'ok' if services.browser is not None else 'unavailable'}")
        print(f"SELFTEST virtual_devices={'ok' if services.virtual_devices is not None else 'unavailable'}")
        try:
            from app.android.netlock import AndroidNetLock  # noqa: F401
            from app.netguard.policy import NetGuard  # noqa: F401

            netlock_ok = True
        except Exception:  # noqa: BLE001
            netlock_ok = False
        print(f"SELFTEST netlock={'ok' if netlock_ok else 'unavailable'}")
        window._allow_close = True
        services.shutdown()
        app.quit()
        ok = netlock_ok and count == len(page_items) and count >= 16
        print("SELFTEST " + ("OK" if ok else "FAILED"))
        return 0 if ok else 2

    setup_logging("INFO")
    _set_app_id()
    _install_excepthook()

    from PySide6.QtWidgets import QApplication, QMessageBox

    from PySide6.QtGui import QIcon

    from app.config import ICON_PATH
    from app.services import Services
    from app.ui.main_window import MainWindow
    from app.ui.theme import apply_theme
    from app.utils.single_instance import SingleInstance

    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_NAME_EN)
    app.setQuitOnLastWindowClosed(False)

    # 单实例互斥：两个进程同时写同一个 app.db 会导致任务重复调度与锁冲突
    guard = SingleInstance()
    if not guard.acquire():
        logging.getLogger("main").warning("检测到程序已在运行，本次启动退出")
        QMessageBox.information(
            None, "程序已在运行",
            f"{APP_NAME} 已经在运行。\n请在任务栏或托盘里切换回已打开的窗口。",
        )
        return 0
    app._single_instance = guard  # 持有引用，进程退出时释放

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
