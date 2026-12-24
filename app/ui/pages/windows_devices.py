"""Windows 测试设备页：本机登记 + 授权测试环境（虚拟机/远程电脑）管理。"""
from __future__ import annotations

import platform
from datetime import datetime

from PySide6.QtWidgets import (
    QCheckBox,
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
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.services import Services
from app.ui.widgets import Card, PageHeader, make_item
from app.utils.helpers import now_iso

KIND_LABELS = {"local": "本机", "vm": "虚拟机", "remote": "远程电脑", "physical": "其它电脑"}
STATUS_LABELS = {"online": "在线", "offline": "离线", "unknown": "未知", "unauthorized": "未授权"}


class WindowsDeviceDialog(QDialog):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("登记 Windows 测试环境")
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如：测试机 A · Win11 虚拟机")
        self.kind = QComboBox()
        for key, label in KIND_LABELS.items():
            if key != "local":
                self.kind.addItem(label, key)
        self.os_version = QLineEdit(platform.platform(terse=True))
        self.notes = QLineEdit()
        self.notes.setPlaceholderText("授权说明 / 用途（可选）")
        self.authorized = QCheckBox("我确认已获得该测试环境的授权，仅用于本人软件的测试")
        self.authorized.setChecked(True)
        form.addRow("设备名称", self.name)
        form.addRow("类型", self.kind)
        form.addRow("系统版本", self.os_version)
        form.addRow("备注", self.notes)
        form.addRow("", self.authorized)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self) -> dict:
        return {
            "name": self.name.text().strip(),
            "kind": self.kind.currentData() or "vm",
            "os_version": self.os_version.text().strip(),
            "notes": self.notes.text().strip(),
            "authorized": self.authorized.isChecked(),
        }


class WindowsDevicesPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.devices = services.devices

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader(
            "Windows 测试设备",
            "本机在启动时自动登记；虚拟机或另一台电脑需手工登记，并确认已获得授权。"
            "下载任务可绑定到这里列出的设备。",
        ))

        card = Card()
        title = QLabel("设备列表")
        title.setObjectName("sectionTitle")
        card.body.addWidget(title)
        toolbar = QHBoxLayout()
        self.btn_register = QPushButton("重新登记本机")
        self.btn_register.clicked.connect(self._register_local)
        self.btn_add = QPushButton("登记授权测试环境")
        self.btn_add.setObjectName("primary")
        self.btn_add.clicked.connect(self._add_device)
        self.btn_delete = QPushButton("删除选中")
        self.btn_delete.clicked.connect(self._delete_selected)
        for b in (self.btn_register, self.btn_add, self.btn_delete):
            toolbar.addWidget(b)
        toolbar.addStretch(1)
        card.body.addLayout(toolbar)

        self.label = QLabel("")
        self.label.setObjectName("muted")
        self.label.setWordWrap(True)
        card.body.addWidget(self.label)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["设备名称", "类型", "系统版本", "连接方式", "状态", "授权", "最后在线", "备注"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        for i, width in enumerate((190, 80, 180, 86, 70, 62, 140, 220)):
            self.table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.table.setColumnWidth(i, width)
        card.body.addWidget(self.table, 1)
        layout.addWidget(card, 1)

        self.refresh()

    # ------------------------------------------------------------ 数据
    def refresh(self) -> None:
        rows = self.repo.list_devices("Windows")
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.table.setItem(index, 0, make_item(row["name"], tooltip=row["serial"]))
            self.table.setItem(index, 1, make_item(KIND_LABELS.get(row["kind"], row["kind"])))
            self.table.setItem(index, 2, make_item(row["os_version"] or "-"))
            self.table.setItem(index, 3, make_item(row["connection"] or "-"))
            status = STATUS_LABELS.get(row["status"], row["status"])
            self.table.setItem(index, 4, make_item(
                status, color="#4ADE80" if row["status"] == "online" else None,
            ))
            self.table.setItem(index, 5, make_item("已授权" if row["authorized"] else "未授权"))
            self.table.setItem(index, 6, make_item(row["last_seen_at"] or "-"))
            self.table.setItem(index, 7, make_item(row["notes"] or "-"))
            self.table.item(index, 0).setData(256, row["id"])
        self.label.setText(
            f"共 {len(rows)} 台 Windows 测试设备，其中在线 "
            f"{sum(1 for r in rows if r['status'] == 'online')} 台。"
        )

    def _selected_id(self) -> int | None:
        items = self.table.selectedItems()
        if not items:
            return None
        return self.table.item(items[0].row(), 0).data(256)

    # ------------------------------------------------------------ 操作
    def _register_local(self) -> None:
        device = self.devices.ensure_local_device()
        self.repo.log_operation("device_register_local", device.get("name"), device.get("serial"))
        self.refresh()
        QMessageBox.information(self, "已登记", f"本机已登记为测试设备：{device.get('name')}")

    def _add_device(self) -> None:
        dialog = WindowsDeviceDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        values = dialog.values()
        if not values["name"]:
            QMessageBox.warning(self, "缺少名称", "请填写设备名称。")
            return
        if not values["authorized"]:
            QMessageBox.warning(self, "未授权", "必须确认已获得该测试环境的授权后才能登记。")
            return
        try:
            device_id = self.devices.add_windows_device(
                values["name"], values["kind"], values["os_version"],
                values["notes"] or f"登记时间 {now_iso()}",
            )
        except ValueError as exc:
            QMessageBox.warning(self, "登记失败", str(exc))
            return
        self.repo.log_operation("device_add_windows", values["name"], values["kind"])
        self.refresh()
        self.label.setText(f"已登记 Windows 测试环境（ID {device_id}）：{values['name']}")

    def _delete_selected(self) -> None:
        device_id = self._selected_id()
        if not device_id:
            QMessageBox.information(self, "提示", "请先选中一台设备。")
            return
        device = self.repo.get_device(device_id) or {}
        if device.get("kind") == "local":
            QMessageBox.information(self, "不能删除", "本机测试设备由软件自动维护，不能删除。")
            return
        if QMessageBox.question(self, "删除设备", f"确定删除「{device.get('name')}」？") != QMessageBox.Yes:
            return
        self.devices.delete(device_id)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
