"""代理节点新增 / 编辑对话框。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from app.config import PROTOCOLS, PROTOCOL_LABELS
from app.proxy.model import ProxyNode
from app.ui.widgets import RegionPicker
from app.security.url_guard import SecurityError, check_proxy_endpoint


class NodeDialog(QDialog):
    def __init__(self, node: ProxyNode | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑代理节点" if node else "添加代理节点")
        self.setMinimumWidth(460)
        self.node = node

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.name_edit = QLineEdit(node.name if node else "")
        self.name_edit.setPlaceholderText("例如：阜阳-临泉-01")
        self.protocol_combo = QComboBox()
        for proto in PROTOCOLS:
            self.protocol_combo.addItem(PROTOCOL_LABELS[proto], proto)
        if node:
            self.protocol_combo.setCurrentIndex(max(0, self.protocol_combo.findData(node.protocol)))
        self.host_edit = QLineEdit(node.host if node else "")
        self.host_edit.setPlaceholderText("代理 IP 或域名")
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(node.port if node else 8080)
        self.user_edit = QLineEdit(node.username if node else "")
        self.user_edit.setPlaceholderText("可选，无认证留空")
        self.pass_edit = QLineEdit(node.password if node else "")
        self.pass_edit.setEchoMode(QLineEdit.Password)
        self.pass_edit.setPlaceholderText("可选")

        endpoint_row = QHBoxLayout()
        endpoint_row.setSpacing(8)
        endpoint_row.addWidget(self.host_edit, 1)
        endpoint_row.addWidget(QLabel("端口"))
        endpoint_row.addWidget(self.port_spin)

        auth_row = QHBoxLayout()
        auth_row.addWidget(self.user_edit, 1)
        auth_row.addWidget(QLabel("密码"))
        auth_row.addWidget(self.pass_edit, 1)

        form.addRow("节点名称", self.name_edit)
        form.addRow("代理协议", self.protocol_combo)
        form.addRow("代理地址", endpoint_row)
        form.addRow("账号 / 密码", auth_row)

        self.region_picker = RegionPicker()
        form.addRow("期望地区", self.region_picker)

        hint = QLabel(
            "期望地区仅作为筛选条件记录；节点是否真正属于该地区，以下载前实测出口 IP 的归属地为准。"
        )
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        form.addRow("", hint)

        layout.addLayout(form)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("保存")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if node:
            from app.core.region import RegionQuery

            self.region_picker.set_query(
                RegionQuery(node.country, node.province, node.city, node.district)
            )

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        host = self.host_edit.text().strip()
        protocol = self.protocol_combo.currentData()
        port = self.port_spin.value()
        if not name:
            name = f"{protocol.upper()} {host}:{port}"
        try:
            check_proxy_endpoint(host, port)
        except SecurityError as exc:
            QMessageBox.warning(self, "代理地址不合法", str(exc))
            return
        query = self.region_picker.query()

        node = self.node or ProxyNode()
        endpoint_changed = (node.host, node.port, node.protocol) != (host, port, protocol)
        auth_changed = (node.username, node.password) != (
            self.user_edit.text().strip() or None,
            self.pass_edit.text() or None,
        )
        node.name = name
        node.host = host
        node.port = port
        node.protocol = protocol
        node.username = self.user_edit.text().strip() or None
        node.password = self.pass_edit.text() or None
        node.country = query.country
        node.province = query.province
        node.city = query.city
        node.district = query.district
        node._endpoint_changed = endpoint_changed or auth_changed  # type: ignore[attr-defined]
        self.accept()

    def result_node(self) -> ProxyNode:
        return self.node
