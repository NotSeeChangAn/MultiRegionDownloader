"""软件设置页。"""
from __future__ import annotations

import logging
import os

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import DATA_DIR, DB_PATH, DEFAULT_SETTINGS, LOG_PATH, VERSION
from app.database.backup import BackupError, backup_database, restore_database, validate_backup
from app.services import Services
from app.ui.widgets import PageHeader, make_item
from app.utils import autostart
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class SettingsPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 18, 24, 18)
        outer.setSpacing(10)
        outer.addWidget(PageHeader(
            "软件设置",
            f"版本 {VERSION}　配置保存在本地 SQLite，关闭软件后自动保留。",
        ))

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(12)

        # ---------------- 下载 ----------------
        download_box = QGroupBox("下载")
        dform = QFormLayout(download_box)
        dform.setSpacing(8)
        self.dir_edit = QLineEdit(self.repo.get_setting("download_dir"))
        browse = QPushButton("选择…")
        browse.clicked.connect(self._browse_dir)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse)
        self.concurrent_spin = self._spin(1, 10, self.repo.get_int("max_concurrent_tasks", 3))
        self.threads_spin = self._spin(1, 16, self.repo.get_int("default_threads", 4))
        self.retries_spin = self._spin(0, 10, self.repo.get_int("default_max_retries", 3))
        self.speed_spin = self._spin(0, 204800, self.repo.get_int("max_speed_kbps", 0), " KB/s（0 = 不限）")
        dform.addRow("默认下载目录", dir_row)
        dform.addRow("最大同时下载任务", self.concurrent_spin)
        dform.addRow("默认下载线程数", self.threads_spin)
        dform.addRow("默认失败重试次数", self.retries_spin)
        dform.addRow("每任务默认限速", self.speed_spin)
        layout.addWidget(download_box)

        # ---------------- 检测 ----------------
        check_box = QGroupBox("网络与 IP 检测")
        cform = QFormLayout(check_box)
        cform.setSpacing(8)
        self.interval_spin = self._spin(10, 600, self.repo.get_int("ip_check_interval_sec", 30), " 秒")
        self.timeout_spin = self._spin(3, 60, self.repo.get_int("proxy_test_timeout_sec", 10), " 秒")
        self.concurrency_spin = self._spin(1, 64, self.repo.get_int("proxy_test_concurrency", 16), " 个并发")
        self.geo_ttl_spin = self._spin(1, 720, self.repo.get_int("geo_cache_ttl_hours", 168), " 小时")
        self.transparent_check = QCheckBox("检测代理是否存在透明代理 / 头信息泄漏特征")
        self.transparent_check.setChecked(self.repo.get_bool("check_transparent_proxy", True))
        cform.addRow("下载中代理检测间隔", self.interval_spin)
        cform.addRow("代理检测超时", self.timeout_spin)
        cform.addRow("批量检测并发", self.concurrency_spin)
        cform.addRow("地理结果缓存有效期", self.geo_ttl_spin)
        cform.addRow("", self.transparent_check)
        layout.addWidget(check_box)

        # ---------------- 采集 ----------------
        collect_box = QGroupBox("代理自动采集")
        colform = QFormLayout(collect_box)
        colform.setSpacing(8)
        self.auto_collect_check = QCheckBox("启用定时采集")
        self.auto_collect_check.setChecked(self.repo.get_bool("auto_collect_enabled", False))
        self.auto_minutes_spin = self._spin(5, 1440, self.repo.get_int("proxy_auto_update_minutes", 60), " 分钟")
        self.max_candidates_spin = self._spin(1, 500, self.repo.get_int("collector_max_candidates", 80), " 个 / 次")
        self.test_after_check = QCheckBox("采集后自动检测出口 IP")
        self.test_after_check.setChecked(self.repo.get_bool("collector_test_after_fetch", True))
        colform.addRow("", self.auto_collect_check)
        colform.addRow("采集间隔", self.auto_minutes_spin)
        colform.addRow("每次最多新增候选", self.max_candidates_spin)
        colform.addRow("", self.test_after_check)
        layout.addWidget(collect_box)

        # ---------------- 系统 ----------------
        system_box = QGroupBox("界面与系统")
        sform = QFormLayout(system_box)
        sform.setSpacing(8)
        self.tray_check = QCheckBox("关闭窗口时最小化到系统托盘")
        self.tray_check.setChecked(self.repo.get_bool("minimize_to_tray", True))
        self.autostart_check = QCheckBox("开机自动启动")
        self.autostart_check.setChecked(autostart.is_autostart_enabled())
        self.resume_check = QCheckBox("启动时自动恢复上次未完成的任务")
        self.resume_check.setChecked(self.repo.get_bool("auto_resume_on_start", True))
        self.phone_check = QCheckBox("启动时打开手机屏幕窗口（每次随机一台设备）")
        self.phone_check.setChecked(self.repo.get_bool("phone_on_start", True))
        self.log_combo = QComboBox()
        for level in ("DEBUG", "INFO", "WARNING", "ERROR"):
            self.log_combo.addItem(level, level)
        self.log_combo.setFixedWidth(190)
        index = self.log_combo.findData(self.repo.get_setting("log_level", "INFO").upper())
        self.log_combo.setCurrentIndex(max(0, index))
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("深色主题", "dark")
        self.theme_combo.addItem("浅色主题", "light")
        self.theme_combo.setFixedWidth(190)
        theme_index = self.theme_combo.findData(self.repo.get_setting("ui_theme", "dark"))
        self.theme_combo.setCurrentIndex(max(0, theme_index))
        sform.addRow("", self.tray_check)
        sform.addRow("", self.autostart_check)
        sform.addRow("", self.resume_check)
        sform.addRow("", self.phone_check)
        sform.addRow("界面主题", self.theme_combo)
        sform.addRow("日志级别", self.log_combo)
        layout.addWidget(system_box)

        # ---------------- 软件更新 ----------------
        update_box = QGroupBox("软件更新（GitHub Releases）")
        u = QVBoxLayout(update_box)
        u.setSpacing(8)
        owner = self.repo.get_setting("update_owner")
        repo_name = self.repo.get_setting("update_repo")
        self.lbl_update_ver = QLabel(f"当前版本 v{VERSION}　发布源 {owner}/{repo_name}")
        u.addWidget(self.lbl_update_ver)
        self.auto_update_check = QCheckBox("启动时自动检查更新")
        self.auto_update_check.setChecked(self.repo.get_bool("auto_check_update", True))
        u.addWidget(self.auto_update_check)

        uform = QFormLayout()
        uform.setContentsMargins(0, 0, 0, 0)
        self.update_threads_spin = self._spin(1, 8, self.repo.get_int("update_threads", 6), " 线程")
        self.update_threads_spin.setToolTip(
            "GitHub 会限制单条连接的速度，同时开多条连接能明显更快；网络差时调小一点更稳。")
        uform.addRow("下载并发", self.update_threads_spin)
        self.update_mirror_check = QCheckBox("直连时尝试国内加速镜像")
        self.update_mirror_check.setChecked(self.repo.get_bool("update_mirror", True))
        self.update_mirror_check.setToolTip(
            "镜像由第三方中转，时快时慢，程序会在下载前实测每条线路，只用达标的那条。")
        uform.addRow("", self.update_mirror_check)
        self.update_proxy_edit = QLineEdit(self.repo.get_setting("update_proxy"))
        self.update_proxy_edit.setPlaceholderText("可留空；例如 http://127.0.0.1:10808")
        uform.addRow("下载代理（可选）", self.update_proxy_edit)
        u.addLayout(uform)

        urow = QHBoxLayout()
        self.btn_check_update = QPushButton("检查更新")
        self.btn_check_update.clicked.connect(self._check_update)
        urow.addWidget(self.btn_check_update)
        urow.addStretch(1)
        u.addLayout(urow)
        self.lbl_update_state = QLabel("")
        self.lbl_update_state.setObjectName("muted")
        self.lbl_update_state.setWordWrap(True)
        u.addWidget(self.lbl_update_state)
        u_hint = QLabel("发现新版本后会提示下载安装，替换完成后软件自动重启；"
                        "正在运行的下载任务会暂停，重启后可继续。")
        u_hint.setObjectName("muted")
        u_hint.setWordWrap(True)
        u.addWidget(u_hint)
        layout.addWidget(update_box)
        self._refresh_update_label()

        # ---------------- Android / ADB ----------------
        adb_box = QGroupBox("Android 测试（ADB）")
        aform = QFormLayout(adb_box)
        self.adb_path_edit = QLineEdit(self.repo.get_setting("adb_path"))
        self.adb_path_edit.setPlaceholderText("留空则自动搜索 PATH 与 Android SDK 常见路径")
        btn_adb = QPushButton("选择…")
        btn_adb.clicked.connect(self._browse_adb)
        adb_row = QHBoxLayout()
        adb_row.addWidget(self.adb_path_edit, 1)
        adb_row.addWidget(btn_adb)
        self.adb_timeout_spin = self._spin(5, 120, self.repo.get_int("adb_timeout_sec", 30), " 秒")
        aform.addRow("adb.exe 路径", adb_row)
        aform.addRow("ADB 命令超时", self.adb_timeout_spin)
        adb_hint = QLabel("未安装 Android platform-tools 时，Android 设备扫描/安装不可用，本软件不会伪造设备。")
        adb_hint.setObjectName("muted")
        adb_hint.setWordWrap(True)
        aform.addRow("", adb_hint)
        layout.addWidget(adb_box)

        # ---------------- 数据备份 ----------------
        backup_box = QGroupBox("数据备份与恢复")
        b_layout = QVBoxLayout(backup_box)
        b_row = QHBoxLayout()
        self.btn_backup = QPushButton("备份数据库")
        self.btn_backup.clicked.connect(self._backup)
        self.btn_restore = QPushButton("从备份恢复")
        self.btn_restore.setObjectName("danger")
        self.btn_restore.clicked.connect(self._restore)
        b_row.addWidget(self.btn_backup)
        b_row.addWidget(self.btn_restore)
        b_row.addStretch(1)
        b_layout.addLayout(b_row)
        b_hint = QLabel("备份包含节点、任务、历史、设备、安装记录与设置；恢复会覆盖当前数据库，需要重启软件。")
        b_hint.setObjectName("muted")
        b_hint.setWordWrap(True)
        b_layout.addWidget(b_hint)
        layout.addWidget(backup_box)

        # ---------------- 操作日志 ----------------
        log_box = QGroupBox("操作日志（重要操作审计）")
        l_layout = QVBoxLayout(log_box)
        self.op_table = QTableWidget(0, 4)
        self.op_table.setHorizontalHeaderLabels(["时间", "操作", "对象", "详情"])
        self.op_table.verticalHeader().setVisible(False)
        self.op_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.op_table.setAlternatingRowColors(True)
        for i, width in enumerate((140, 160, 220, 420)):
            self.op_table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.op_table.setColumnWidth(i, width)
        self.op_table.setMinimumHeight(180)
        l_layout.addWidget(self.op_table)
        refresh_row = QHBoxLayout()
        btn_refresh_ops = QPushButton("刷新操作日志")
        btn_refresh_ops.clicked.connect(self.refresh_operations)
        refresh_row.addWidget(btn_refresh_ops)
        refresh_row.addStretch(1)
        l_layout.addLayout(refresh_row)
        layout.addWidget(log_box)

        # ---------------- 安全 ----------------
        security_box = QGroupBox("安全（谨慎修改）")
        sec_layout = QVBoxLayout(security_box)
        self.private_check = QCheckBox("允许下载内网 / 本机地址（仅用于本地测试，存在 SSRF 风险）")
        self.private_check.setChecked(self.repo.get_bool("allow_private_targets", False))
        warning = QLabel(
            "默认禁止访问内网地址与自动化跳转；关闭该保护后，下载器不再阻止私网目标，请仅在明确知情时开启。"
        )
        warning.setObjectName("muted")
        warning.setWordWrap(True)
        sec_layout.addWidget(self.private_check)
        sec_layout.addWidget(warning)
        layout.addWidget(security_box)

        info = QLabel(
            f"数据目录：{DATA_DIR}\n日志文件：{LOG_PATH}\n"
            "代理账号密码使用 Windows DPAPI 加密后存入数据库，日志中自动脱敏。"
        )
        info.setObjectName("muted")
        info.setWordWrap(True)
        info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(info)
        layout.addStretch(1)

        outer.addWidget(scroll, 1)

        buttons = QHBoxLayout()
        self.btn_save = QPushButton("保存设置")
        self.btn_save.setObjectName("primary")
        self.btn_defaults = QPushButton("恢复默认")
        self.btn_folder = QPushButton("打开数据目录")
        buttons.addWidget(self.btn_save)
        buttons.addWidget(self.btn_defaults)
        buttons.addWidget(self.btn_folder)
        buttons.addStretch(1)
        outer.addLayout(buttons)
        self.btn_save.clicked.connect(self._save)
        self.btn_defaults.clicked.connect(self._restore_defaults)
        self.btn_folder.clicked.connect(self._open_data_dir)
        self.refresh_operations()

    @staticmethod
    def _spin(minimum: int, maximum: int, value: int, suffix: str = "") -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(minimum, maximum)
        spin.setValue(max(minimum, min(maximum, value)))
        if suffix:
            spin.setSuffix(suffix)
        spin.setFixedWidth(190)
        return spin

    def _refresh_update_label(self) -> None:
        last = self.repo.get_setting("update_last_check") or "尚未检查"
        skipped = self.repo.get_setting("update_skipped_version")
        extra = f"　已忽略 v{skipped}" if skipped else ""
        self.lbl_update_state.setText(f"上次检查：{last}{extra}")

    def _check_update(self) -> None:
        self.lbl_update_state.setText("正在检查更新…")
        window = self.window()
        if hasattr(window, "check_updates"):
            window.check_updates(silent=False)
            QTimer.singleShot(1200, self._refresh_update_label)
        else:
            self.lbl_update_state.setText("无法检查更新：主窗口未就绪")

    def _browse_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择默认下载目录", self.dir_edit.text())
        if directory:
            self.dir_edit.setText(directory)

    def _browse_adb(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择 adb.exe", self.adb_path_edit.text(), "adb (*.exe)")
        if path:
            self.adb_path_edit.setText(path)

    def refresh_operations(self) -> None:
        rows = self.repo.list_operations(limit=200)
        self.op_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.op_table.setItem(index, 0, make_item(row.get("created_at") or "-"))
            self.op_table.setItem(index, 1, make_item(row.get("action") or "-"))
            self.op_table.setItem(index, 2, make_item(row.get("target") or "-"))
            self.op_table.setItem(index, 3, make_item((row.get("detail") or "-")[:300]))

    def _backup(self) -> None:
        default = str(DATA_DIR / "backups" / f"app_backup_{now_iso().replace(':', '').replace(' ', '_')}.db")
        path, _ = QFileDialog.getSaveFileName(self, "备份数据库", default, "SQLite 数据库 (*.db)")
        if not path:
            return
        try:
            backup_database(self.repo.db.path, path)
            validate_backup(path)
        except (BackupError, OSError) as exc:
            QMessageBox.warning(self, "备份失败", str(exc))
            return
        self.repo.log_operation("db_backup", path, "手动备份")
        self.refresh_operations()
        QMessageBox.information(self, "备份完成", f"数据库已备份到：{path}")

    def _restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "选择数据库备份", str(DATA_DIR / "backups"), "SQLite 数据库 (*.db)")
        if not path:
            return
        try:
            validate_backup(path)
        except BackupError as exc:
            QMessageBox.critical(self, "备份无效", str(exc))
            return
        answer = QMessageBox.question(
            self, "确认恢复",
            "恢复会用备份覆盖当前数据库（节点、任务、历史、设备、安装记录与设置都会回到备份时刻）。\n"
            "恢复后软件将退出，需要重新启动。确定继续？",
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.services.shutdown()
            restore_database(path, self.repo.db.path)
        except (BackupError, OSError) as exc:
            QMessageBox.critical(self, "恢复失败", str(exc))
            return
        QMessageBox.information(self, "恢复完成", "数据库已恢复，软件即将退出，请重新启动。")
        window = self.window()
        if hasattr(window, "_allow_close"):
            window._allow_close = True
        from PySide6.QtWidgets import QApplication
        QApplication.instance().quit()

    def _save(self) -> None:
        directory = self.dir_edit.text().strip()
        if not directory:
            QMessageBox.warning(self, "保存失败", "默认下载目录不能为空。")
            return
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "目录不可用", str(exc))
            return

        self.repo.set_settings({
            "download_dir": directory,
            "max_concurrent_tasks": self.concurrent_spin.value(),
            "default_threads": self.threads_spin.value(),
            "default_max_retries": self.retries_spin.value(),
            "max_speed_kbps": self.speed_spin.value(),
            "ip_check_interval_sec": self.interval_spin.value(),
            "proxy_test_timeout_sec": self.timeout_spin.value(),
            "proxy_test_concurrency": self.concurrency_spin.value(),
            "geo_cache_ttl_hours": self.geo_ttl_spin.value(),
            "check_transparent_proxy": "1" if self.transparent_check.isChecked() else "0",
            "auto_collect_enabled": "1" if self.auto_collect_check.isChecked() else "0",
            "proxy_auto_update_minutes": self.auto_minutes_spin.value(),
            "collector_max_candidates": self.max_candidates_spin.value(),
            "collector_test_after_fetch": "1" if self.test_after_check.isChecked() else "0",
            "minimize_to_tray": "1" if self.tray_check.isChecked() else "0",
            "auto_resume_on_start": "1" if self.resume_check.isChecked() else "0",
            "phone_on_start": "1" if self.phone_check.isChecked() else "0",
            "auto_check_update": "1" if self.auto_update_check.isChecked() else "0",
            "update_threads": self.update_threads_spin.value(),
            "update_mirror": "1" if self.update_mirror_check.isChecked() else "0",
            "update_proxy": self.update_proxy_edit.text().strip(),
            "ui_theme": self.theme_combo.currentData(),
            "adb_path": self.adb_path_edit.text().strip(),
            "adb_timeout_sec": self.adb_timeout_spin.value(),
            "log_level": self.log_combo.currentData(),
            "allow_private_targets": "1" if self.private_check.isChecked() else "0",
        })
        self.repo.set_setting("auto_start", "1" if self.autostart_check.isChecked() else "0")
        if self.autostart_check.isChecked() != autostart.is_autostart_enabled():
            autostart.set_autostart(self.autostart_check.isChecked())
        self.services.apply_settings()
        self.services.geo.reload_settings()
        self.bridge.settingsChanged.emit({})
        QMessageBox.information(self, "设置已保存", "设置已保存并立即生效。")

    def _restore_defaults(self) -> None:
        if QMessageBox.question(self, "恢复默认", "确定把所有设置恢复为默认值？") != QMessageBox.Yes:
            return
        self.dir_edit.setText(DEFAULT_SETTINGS["download_dir"])
        self.concurrent_spin.setValue(int(DEFAULT_SETTINGS["max_concurrent_tasks"]))
        self.threads_spin.setValue(int(DEFAULT_SETTINGS["default_threads"]))
        self.retries_spin.setValue(int(DEFAULT_SETTINGS["default_max_retries"]))
        self.speed_spin.setValue(int(DEFAULT_SETTINGS["max_speed_kbps"]))
        self.interval_spin.setValue(int(DEFAULT_SETTINGS["ip_check_interval_sec"]))
        self.timeout_spin.setValue(int(DEFAULT_SETTINGS["proxy_test_timeout_sec"]))
        self.concurrency_spin.setValue(int(DEFAULT_SETTINGS["proxy_test_concurrency"]))
        self.geo_ttl_spin.setValue(int(DEFAULT_SETTINGS["geo_cache_ttl_hours"]))
        self.transparent_check.setChecked(DEFAULT_SETTINGS["check_transparent_proxy"] == "1")
        self.auto_collect_check.setChecked(DEFAULT_SETTINGS["auto_collect_enabled"] == "1")
        self.auto_minutes_spin.setValue(int(DEFAULT_SETTINGS["proxy_auto_update_minutes"]))
        self.max_candidates_spin.setValue(int(DEFAULT_SETTINGS["collector_max_candidates"]))
        self.test_after_check.setChecked(DEFAULT_SETTINGS["collector_test_after_fetch"] == "1")
        self.tray_check.setChecked(DEFAULT_SETTINGS["minimize_to_tray"] == "1")
        self.autostart_check.setChecked(False)
        self.resume_check.setChecked(DEFAULT_SETTINGS["auto_resume_on_start"] == "1")
        self.phone_check.setChecked(DEFAULT_SETTINGS["phone_on_start"] == "1")
        self.auto_update_check.setChecked(DEFAULT_SETTINGS["auto_check_update"] == "1")
        self.update_threads_spin.setValue(int(DEFAULT_SETTINGS["update_threads"]))
        self.update_mirror_check.setChecked(DEFAULT_SETTINGS["update_mirror"] == "1")
        self.update_proxy_edit.clear()
        self.private_check.setChecked(False)
        index = self.log_combo.findData(DEFAULT_SETTINGS["log_level"])
        self.log_combo.setCurrentIndex(max(0, index))
        self.theme_combo.setCurrentIndex(max(0, self.theme_combo.findData(DEFAULT_SETTINGS["ui_theme"])))
        self.adb_path_edit.clear()
        self.adb_timeout_spin.setValue(int(DEFAULT_SETTINGS["adb_timeout_sec"]))

    def _open_data_dir(self) -> None:
        try:
            os.startfile(str(DATA_DIR))  # noqa: S606 - 打开数据目录
        except OSError as exc:
            QMessageBox.information(self, "无法打开", str(exc))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.autostart_check.setChecked(autostart.is_autostart_enabled())
        self.refresh_operations()
