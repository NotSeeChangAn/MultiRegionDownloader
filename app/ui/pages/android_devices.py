"""Android 测试设备页：ADB 扫描、无线连接、手工登记模拟器。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.services import Services
from app.ui.async_task import AsyncRunner
from app.ui.widgets import Card, LogView, PageHeader, make_item

KIND_LABELS = {"physical": "真机", "emulator": "模拟器"}
CONN_LABELS = {"usb": "USB", "tcp": "无线 ADB", "emulator": "模拟器", "manual": "手工登记"}
STATUS_LABELS = {"online": "在线", "offline": "离线", "unknown": "未知", "unauthorized": "未授权"}


class WirelessDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("连接无线 ADB 设备")
        self.setMinimumWidth(380)
        form = QFormLayout(self)
        self.host = QLineEdit()
        self.host.setPlaceholderText("手机 IP，例如 192.168.1.20")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(5555)
        hint = QLabel("手机需与电脑同一局域网，并已在开发者选项中开启「无线调试」。")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        form.addRow("IP 地址", self.host)
        form.addRow("端口", self.port)
        form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class ManualAndroidDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("登记 Android 模拟器")
        self.setMinimumWidth(400)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如：MuMu 模拟器 A")
        self.kind = QComboBox()
        self.kind.addItem("模拟器", "emulator")
        self.kind.addItem("真机（暂未连接）", "physical")
        self.model = QLineEdit()
        self.model.setPlaceholderText("例如：MuMu Player / Pixel 7")
        self.os_version = QLineEdit("Android 13")
        form.addRow("名称", self.name)
        form.addRow("类型", self.kind)
        form.addRow("型号", self.model)
        form.addRow("系统版本", self.os_version)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)


class AndroidDevicesPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.devices = services.devices
        self.runner = AsyncRunner(self)
        self.runner.succeeded.connect(self._on_scan_done)
        self.runner.failed.connect(self._on_scan_failed)
        self.wireless_runner = AsyncRunner(self)
        self.wireless_runner.succeeded.connect(self._on_wireless_done)
        self.wireless_runner.failed.connect(self._on_wireless_failed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader(
            "Android 测试设备",
            "通过本机 adb 管理真实手机与模拟器。未检测到 adb 或设备时，软件会如实提示，"
            "不会生成虚假设备。",
        ))

        card = Card()
        title = QLabel("设备列表")
        title.setObjectName("sectionTitle")
        card.body.addWidget(title)

        toolbar = QHBoxLayout()
        self.btn_scan = QPushButton("扫描 ADB 设备")
        self.btn_scan.setObjectName("primary")
        self.btn_scan.clicked.connect(self._scan)
        self.btn_wireless = QPushButton("连接无线 ADB")
        self.btn_wireless.clicked.connect(self._wireless)
        self.btn_manual = QPushButton("登记模拟器")
        self.btn_manual.clicked.connect(self._manual)
        self.btn_delete = QPushButton("删除选中")
        self.btn_delete.clicked.connect(self._delete_selected)
        for b in (self.btn_scan, self.btn_wireless, self.btn_manual, self.btn_delete):
            toolbar.addWidget(b)
        toolbar.addStretch(1)
        card.body.addLayout(toolbar)

        self.adb_label = QLabel("")
        self.adb_label.setObjectName("muted")
        self.adb_label.setWordWrap(True)
        card.body.addWidget(self.adb_label)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["设备名称", "类型", "型号", "系统版本", "连接", "序列号", "状态", "最后在线"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        for i, width in enumerate((190, 70, 170, 120, 92, 150, 76, 140)):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, width)
        card.body.addWidget(self.table, 1)

        log_title = QLabel("设备扫描输出")
        log_title.setObjectName("sectionTitle")
        card.body.addWidget(log_title)
        self.log = LogView()
        self.log.setMaximumHeight(140)
        card.body.addWidget(self.log)
        layout.addWidget(card, 1)

        available, path = self.devices.adb_status()
        if available:
            self.adb_label.setText(f"adb 已就绪：{path}。点击「扫描 ADB 设备」读取当前连接。")
        else:
            self.adb_label.setText("未找到 adb（Android platform-tools），Android 设备功能不可用；"
                                   "可在「软件设置」填写 adb.exe 路径。仍可手工登记模拟器记录。")
        self.refresh()

    # ------------------------------------------------------------ 数据
    def refresh(self) -> None:
        rows = self.repo.list_devices("Android")
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.table.setItem(index, 0, make_item(row["name"]))
            self.table.setItem(index, 1, make_item(KIND_LABELS.get(row["kind"], row["kind"])))
            self.table.setItem(index, 2, make_item(row["model"] or "-"))
            self.table.setItem(index, 3, make_item(row["os_version"] or "-"))
            self.table.setItem(index, 4, make_item(CONN_LABELS.get(row["connection"], row["connection"])))
            self.table.setItem(index, 5, make_item(row["serial"] or "-"))
            status = STATUS_LABELS.get(row["status"], row["status"])
            color = {"online": "#4ADE80", "unauthorized": "#FBBF24", "offline": "#F87171"}.get(row["status"])
            self.table.setItem(index, 6, make_item(status, color=color))
            self.table.setItem(index, 7, make_item(row["last_seen_at"] or "-"))
            self.table.item(index, 0).setData(256, row["id"])
        if rows and all(r["status"] == "unauthorized" for r in rows):
            self.adb_label.setText("设备处于未授权状态：请在手机上确认 USB 调试授权弹窗后重新扫描。")

    def _selected_id(self) -> int | None:
        items = self.table.selectedItems()
        return self.table.item(items[0].row(), 0).data(256) if items else None

    # ------------------------------------------------------------ 扫描
    def _scan(self) -> None:
        if self.runner.busy:
            return
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("扫描中…")
        self.log.append_line("开始执行 adb devices -l …")
        self.runner.start(self.devices.scan_android)

    def _on_scan_done(self, result) -> None:
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText("扫描 ADB 设备")
        if result.error:
            self.log.append_line(result.error, "warning")
            self.adb_label.setText(result.error)
            self.refresh()
            return
        self.log.append_line(f"扫描完成，发现 {len(result.devices)} 台 Android 设备", "success")
        for device in result.devices:
            self.log.append_line(
                f"{device.serial} · {device.model or '型号未知'} · Android {device.os_version or '?'} · {device.status}"
            )
        self.adb_label.setText(
            f"adb：{result.adb_path or '未知'}；本次扫描到 {len(result.devices)} 台设备。"
        )
        self.repo.log_operation("android_scan", None, f"{len(result.devices)} 台")
        self.refresh()

    def _on_scan_failed(self, message: str) -> None:
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText("扫描 ADB 设备")
        self.log.append_line(f"扫描失败：{message}", "error")
        self.adb_label.setText(f"扫描失败：{message}")

    # ------------------------------------------------------------ 操作
    def _wireless(self) -> None:
        dialog = WirelessDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        host = dialog.host.text().strip()
        if not host:
            QMessageBox.warning(self, "缺少 IP", "请填写手机 IP 地址。")
            return
        self.btn_wireless.setEnabled(False)
        self.btn_wireless.setText("连接中…")
        self.log.append_line(f"正在连接 {host}:{dialog.port.value()} …")

        def task():
            return self.devices.connect_wireless(host, dialog.port.value())

        self.wireless_runner.start(task)

    def _on_wireless_done(self, message) -> None:
        self.btn_wireless.setEnabled(True)
        self.btn_wireless.setText("连接无线 ADB")
        self.log.append_line(f"连接结果：{message}", "success")
        self.refresh()

    def _on_wireless_failed(self, message: str) -> None:
        self.btn_wireless.setEnabled(True)
        self.btn_wireless.setText("连接无线 ADB")
        self.log.append_line(f"连接失败：{message}", "error")

    def _manual(self) -> None:
        dialog = ManualAndroidDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            device_id = self.devices.add_manual_android(
                dialog.name.text().strip(), dialog.kind.currentData(),
                dialog.model.text().strip(), dialog.os_version.text().strip(),
            )
        except ValueError as exc:
            QMessageBox.warning(self, "登记失败", str(exc))
            return
        self.repo.log_operation("device_add_android", dialog.name.text().strip(), "手工登记")
        self.refresh()
        self.adb_label.setText(f"已手工登记 Android 设备（ID {device_id}），连接后请重新扫描确认在线状态。")

    def _delete_selected(self) -> None:
        device_id = self._selected_id()
        if not device_id:
            QMessageBox.information(self, "提示", "请先选中一台设备。")
            return
        device = self.repo.get_device(device_id) or {}
        if QMessageBox.question(self, "删除设备", f"确定删除「{device.get('name')}」？") != QMessageBox.Yes:
            return
        self.devices.delete(device_id)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
