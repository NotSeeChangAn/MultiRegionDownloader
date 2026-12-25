"""主窗口：左侧导航 + 页面容器 + 系统托盘 + 状态栏。"""
from __future__ import annotations

import logging

from PySide6.QtCore import QSettings, QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QFont, QIcon, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_NAME, APP_NAME_EN, ORG, VERSION
from app.services import Services
from app.ui.events_bridge import EventBridge
from app.ui.async_task import AsyncRunner
from app.ui.phone_view import show_phone_window
from app.ui.pages.android_devices import AndroidDevicesPage
from app.ui.pages.browser import BrowserPage
from app.ui.pages.collector import CollectorPage
from app.ui.pages.downloads import DownloadsPage
from app.ui.pages.emulator_ops import EmulatorOpsPage
from app.ui.pages.history import HistoryPage
from app.ui.pages.home import HomePage
from app.ui.pages.importer import ImportPage
from app.ui.pages.install_test import InstallTestPage
from app.ui.pages.net_verify import NetVerifyPage
from app.ui.pages.nodes import NodesPage
from app.ui.pages.providers import ProvidersPage
from app.ui.pages.region import RegionPage
from app.ui.pages.settings import SettingsPage
from app.ui.pages.stats import StatsPage
from app.ui.pages.virtual_phones import VirtualPhonesPage
from app.ui.pages.windows_devices import WindowsDevicesPage
from app.ui.theme import apply_theme
from app.utils.helpers import format_speed, now_iso
from app.update import check_update, is_newer
from app.ui.update_dialog import UpdateDialog

logger = logging.getLogger(__name__)


def _make_icon() -> QIcon:
    from app.config import ICON_PATH

    if ICON_PATH.exists():
        icon = QIcon(str(ICON_PATH))
        if not icon.isNull():
            return icon
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    gradient = QLinearGradient(0, 0, 128, 128)
    gradient.setColorAt(0, QColor("#2563EB"))
    gradient.setColorAt(1, QColor("#0EA5E9"))
    painter.setBrush(gradient)
    painter.setPen(Qt.NoPen)
    painter.drawRoundedRect(8, 8, 112, 112, 24, 24)
    painter.setPen(QColor("#FFFFFF"))
    font = QFont("Segoe UI", 40, QFont.Bold)
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignCenter, "IP")
    painter.end()
    return QIcon(pixmap)


class MainWindow(QMainWindow):
    def __init__(self, services: Services) -> None:
        super().__init__()
        self.services = services
        self.repo = services.repo
        self._allow_close = False
        self._tray_hint_shown = False

        self.setWindowTitle(f"{APP_NAME} v{VERSION}")
        self.setWindowIcon(_make_icon())
        self.resize(1320, 860)
        self.setMinimumSize(1120, 720)
        self._phone_window = None
        self._update_runner = AsyncRunner(self)

        self.bridge = EventBridge()
        self.bridge.setParent(self)

        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # ---------------- 左侧导航 ----------------
        nav_panel = QFrame()
        nav_panel.setObjectName("navPanel")
        nav_panel.setFixedWidth(212)
        nav_layout = QVBoxLayout(nav_panel)
        nav_layout.setContentsMargins(14, 18, 10, 14)
        nav_layout.setSpacing(4)

        brand = QLabel(APP_NAME)
        brand.setObjectName("brandTitle")
        brand.setWordWrap(True)
        sub = QLabel("代理与模拟器管理中心")
        sub.setObjectName("brandSub")
        nav_layout.addWidget(brand)
        nav_layout.addWidget(sub)
        nav_layout.addSpacing(10)

        self.nav = QListWidget()
        self.nav.setObjectName("navList")
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        nav_layout.addWidget(self.nav, 1)

        self.version_label = QLabel(f"v{VERSION} · 本地数据")
        self.version_label.setObjectName("brandSub")
        nav_layout.addWidget(self.version_label)
        root.addWidget(nav_panel)

        # ---------------- 页面 ----------------
        self.stack = QStackedWidget()
        self.home = HomePage(services, self)
        self.downloads_page = DownloadsPage(services, self.bridge, self)
        self.nodes_page = NodesPage(services, self.bridge, self)
        self.collector_page = CollectorPage(services, self.bridge, self)
        self.providers_page = ProvidersPage(services, self.bridge, self)
        self.browser_page = BrowserPage(services, self.bridge, self)
        self.import_page = ImportPage(services, self.bridge, self)
        self.region_page = RegionPage(services, self.bridge, self)
        self.windows_devices_page = WindowsDevicesPage(services, self.bridge, self)
        self.android_devices_page = AndroidDevicesPage(services, self.bridge, self)
        self.virtual_phones_page = VirtualPhonesPage(services, self)
        self.emulator_ops_page = EmulatorOpsPage(services, self)
        self.net_verify_page = NetVerifyPage(services, self)
        self.install_page = InstallTestPage(services, self.bridge, self)
        self.stats_page = StatsPage(services, self.bridge, self)
        self.history_page = HistoryPage(services, self.bridge, self)
        self.settings_page = SettingsPage(services, self.bridge, self)

        self.pages: list[QWidget] = [
            self.home, self.downloads_page, self.nodes_page, self.collector_page,
            self.providers_page, self.browser_page, self.import_page, self.region_page,
            self.windows_devices_page, self.android_devices_page, self.virtual_phones_page,
            self.emulator_ops_page, self.net_verify_page,
            self.install_page,
            self.stats_page, self.history_page, self.settings_page,
        ]
        for page in self.pages:
            self.stack.addWidget(page)
        root.addWidget(self.stack, 1)
        self.setCentralWidget(central)

        # 导航按职责分组：EXE 只做代理/设备/任务管理，手机操作在模拟器里完成
        nav_items: list[tuple[str, QWidget | None]] = [
            ("总览", self.home),
            ("—— 代理管理 ——", None),
            ("代理管理中心", self.providers_page),
            ("IP 节点管理", self.nodes_page),
            ("自动获取代理", self.collector_page),
            ("手动导入代理", self.import_page),
            ("地区管理", self.region_page),
            ("—— 模拟器 ——", None),
            ("模拟器管理", self.virtual_phones_page),
            ("模拟器操作台", self.emulator_ops_page),
            ("Android 测试设备", self.android_devices_page),
            ("—— 网络 ——", None),
            ("网络验证", self.net_verify_page),
            ("—— 任务 ——", None),
            ("下载管理", self.downloads_page),
            ("安装测试", self.install_page),
            ("数据统计", self.stats_page),
            ("历史记录", self.history_page),
            ("—— 辅助工具 ——", None),
            ("桌面浏览器", self.browser_page),
            ("Windows 测试设备", self.windows_devices_page),
            ("—— 系统 ——", None),
            ("软件设置", self.settings_page),
        ]
        self._nav_pages: list[QWidget | None] = []
        self._nav_rows: dict[QWidget, int] = {}
        for title, page in nav_items:
            item = QListWidgetItem(title)
            item.setSizeHint(QSize(180, 32))
            if page is None:
                item.setFlags(Qt.NoItemFlags)
                font = item.font()
                font.setBold(True)
                item.setFont(font)
                item.setForeground(QColor("#7C8798"))
            else:
                self._nav_rows[page] = self.nav.count()
            self.nav.addItem(item)
            self._nav_pages.append(page)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        self.nav.setCurrentRow(0)

        self.nodes_page.gotoImport.connect(lambda: self._goto_page(self.import_page))
        self.bridge.historyUpdated.connect(lambda _payload: self.history_page._mark_dirty())
        self.bridge.taskUpdated.connect(lambda _payload: self.home.refresh_stats())
        self.bridge.nodeUpdated.connect(lambda _payload: self.home.refresh_stats())
        self.bridge.settingsChanged.connect(self._apply_theme)

        self._update_silent = True
        self._update_runner.succeeded.connect(self._on_update_checked)
        self._update_runner.failed.connect(self._on_update_failed)

        # ---------------- 状态栏 ----------------
        self.status_ip = QLabel("出口 IP：检测中…")
        self.status_stats = QLabel("")
        self.statusBar().setContentsMargins(14, 0, 14, 0)
        self.statusBar().addWidget(self.status_ip, 1)
        self.statusBar().addPermanentWidget(self.status_stats)
        self.statusBar().addPermanentWidget(QLabel(f"数据目录：{self.repo.db.path.parent}"))

        self._status_timer = QTimer(self)
        self._status_timer.setInterval(2000)
        self._status_timer.timeout.connect(self._update_status)
        self._status_timer.start()

        self._setup_tray()

        geo = QSettings(ORG, APP_NAME_EN)
        geometry = geo.value("window/geometry")
        if geometry:
            self.restoreGeometry(geometry)

        QTimer.singleShot(1200, self._startup_tasks)
        self.home.refresh_stats()

    # ------------------------------------------------------------ 导航
    def _on_nav_changed(self, index: int) -> None:
        if 0 <= index < len(self._nav_pages) and self._nav_pages[index] is not None:
            self.stack.setCurrentWidget(self._nav_pages[index])
            self.stack.currentWidget().setFocus()

    def _goto_page(self, page: QWidget) -> None:
        row = self._nav_rows.get(page)
        if row is not None:
            self.nav.setCurrentRow(row)

    def _apply_theme(self, *_payload) -> None:
        app = QApplication.instance()
        if app is not None:
            apply_theme(app, self.repo.get_setting("ui_theme", "dark"))

    # ------------------------------------------------------------ 托盘
    def _setup_tray(self) -> None:
        self.tray = QSystemTrayIcon(_make_icon(), self)
        self.tray.setToolTip(f"{APP_NAME} v{VERSION}")
        menu = QMenu()
        show_action = QAction("显示主窗口", self)
        show_action.triggered.connect(self._show_window)
        phone_action = QAction("手机屏幕", self)
        phone_action.triggered.connect(self.show_phone)
        pause_action = QAction("暂停全部下载", self)
        pause_action.triggered.connect(self._pause_all)
        update_action = QAction("检查更新", self)
        update_action.triggered.connect(lambda: self.check_updates(silent=False))
        quit_action = QAction("退出", self)
        quit_action.triggered.connect(self._quit)
        menu.addAction(show_action)
        menu.addAction(phone_action)
        menu.addAction(pause_action)
        menu.addSeparator()
        menu.addAction(update_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self._show_window()

    def _show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------ 手机屏幕
    def show_phone(self) -> None:
        self._phone_window = show_phone_window(self)

    # ------------------------------------------------------------ 更新
    def check_updates(self, silent: bool = True) -> None:
        """检查 GitHub Releases；静默模式下失败不打扰用户。"""
        if self._update_runner.busy:
            return
        self._update_silent = bool(silent)
        settings = self.repo.all_settings()
        self._update_runner.start(check_update, settings)

    def _on_update_checked(self, info) -> None:
        latest = getattr(info, "version", "") or ""
        self.repo.set_setting("update_last_check", now_iso())
        if latest and is_newer(latest):
            if self._update_silent and latest == self.repo.get_setting("update_skipped_version"):
                return
            dialog = UpdateDialog(self.services, info, self)
            dialog.exec()
            if dialog.result() == int(QDialog.Rejected):
                self.repo.set_setting("update_skipped_version", latest)
            return
        if not self._update_silent:
            QMessageBox.information(self, "检查更新", f"当前已是最新版本（v{VERSION}）。")

    def _on_update_failed(self, message: str) -> None:
        if not self._update_silent:
            QMessageBox.warning(self, "检查更新失败", message)

    def _pause_all(self) -> None:
        for task in self.repo.list_tasks(include_finished=False):
            self.services.downloads.pause_task(task["id"])

    # ------------------------------------------------------------ 状态
    def _update_status(self) -> None:
        stats = self.repo.dashboard_stats()
        speed = self.services.downloads.total_speed()
        self.status_stats.setText(
            f"可用节点 {stats['available_nodes']} · 任务 {stats['total_tasks']} · "
            f"下载中 {stats['running_tasks']} · 速度 {format_speed(speed) if speed else '-'}"
        )
        ip = self.services.verifier._direct_ip
        if ip:
            self.status_ip.setText(f"直连出口 IP：{ip}")

    def _startup_tasks(self) -> None:
        self.home.refresh_regions()
        resumed = 0
        try:
            resumed = self.services.downloads.auto_resume()
        except Exception:
            logger.exception("自动恢复任务失败")
        if resumed:
            self.statusBar().showMessage(f"已自动恢复 {resumed} 个未完成任务", 6000)
        if not self.tray.isVisible():
            logger.info("系统托盘不可用，关闭窗口将直接退出")
        self._update_status()
        if self.repo.get_bool("phone_on_start", True):
            QTimer.singleShot(350, self.show_phone)
        if self.repo.get_bool("auto_check_update", True):
            QTimer.singleShot(2500, lambda: self.check_updates(silent=True))

    # ------------------------------------------------------------ 退出
    def closeEvent(self, event) -> None:  # noqa: N802
        if self._allow_close:
            event.accept()
            return
        if self.repo.get_bool("minimize_to_tray", True) and QSystemTrayIcon.isSystemTrayAvailable():
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.tray.showMessage(
                    APP_NAME, "已最小化到系统托盘，下载任务继续运行。右键托盘图标可退出。",
                    QSystemTrayIcon.Information, 4000,
                )
            return
        self._quit()

    def _quit(self) -> None:
        self._allow_close = True
        QSettings(ORG, APP_NAME_EN).setValue("window/geometry", self.saveGeometry())
        active = self.repo.list_tasks(include_finished=False)
        if active and not getattr(self, "_confirmed_quit", False):
            answer = QMessageBox.question(
                self, "退出确认",
                f"还有 {len(active)} 个未完成任务。退出后任务会暂停，下次启动可继续。确定退出？",
            )
            if answer != QMessageBox.Yes:
                self._allow_close = False
                return
            self._confirmed_quit = True
        self.tray.hide()
        try:
            self.services.shutdown()
        finally:
            QApplication.instance().quit()

