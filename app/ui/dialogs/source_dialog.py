"""代理来源新增 / 编辑对话框。"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from app.security.url_guard import SecurityError, check_target_url


class SourceDialog(QDialog):
    def __init__(self, source: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("编辑代理来源" if source else "添加代理来源")
        self.setMinimumWidth(560)
        self.data: dict | None = None

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)
        self.name_edit = QLineEdit((source or {}).get("name") or "")
        self.name_edit.setPlaceholderText("例如：某公开代理列表")
        self.url_edit = QLineEdit((source or {}).get("url") or "")
        self.url_edit.setPlaceholderText("https://…/socks5.txt")
        self.protocol_combo = QComboBox()
        for label, value in (("自动识别 / 混合", "mixed"), ("HTTP", "http"),
                             ("HTTPS", "https"), ("SOCKS5", "socks5")):
            self.protocol_combo.addItem(label, value)
        if source:
            index = self.protocol_combo.findData(source.get("protocol_hint") or "mixed")
            self.protocol_combo.setCurrentIndex(max(0, index))
        self.enabled_check = QCheckBox("启用（参与定时采集）")
        self.enabled_check.setChecked(bool((source or {}).get("enabled", True)))
        form.addRow("来源名称", self.name_edit)
        form.addRow("列表地址", self.url_edit)
        form.addRow("协议类型", self.protocol_combo)
        form.addRow("", self.enabled_check)
        hint = QLabel("仅支持公开、允许访问的代理列表地址；来源标签不会被当作真实地理位置。")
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

    def _on_accept(self) -> None:
        name = self.name_edit.text().strip()
        url = self.url_edit.text().strip()
        if not name:
            QMessageBox.warning(self, "缺少名称", "请填写来源名称。")
            return
        try:
            check_target_url(url)
        except SecurityError as exc:
            QMessageBox.warning(self, "列表地址不可用", str(exc))
            return
        self.data = {
            "name": name,
            "url": url,
            "protocol_hint": self.protocol_combo.currentData(),
            "enabled": 1 if self.enabled_check.isChecked() else 0,
        }
        self.accept()
