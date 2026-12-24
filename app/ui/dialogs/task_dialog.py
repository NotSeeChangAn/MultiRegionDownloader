"""新建下载任务 / 批量下载对话框。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.config import NODE_STATE_LABELS
from app.core.region import RegionQuery, node_matches
from app.database.repository import Repository
from app.security.url_guard import SecurityError, check_target_url
from app.ui.widgets import RegionPicker, make_item
from app.utils.helpers import filename_from_url, format_bytes, safe_filename


class TaskDialog(QDialog):
    def __init__(self, repo: Repository, parent=None, batch: bool = False) -> None:
        super().__init__(parent)
        self.repo = repo
        self.batch = batch
        self.setWindowTitle("批量新建下载任务" if batch else "新建下载任务")
        self.resize(760 if batch else 700, 760 if batch else 700)
        self.task_data: list[dict] = []
        self.start_now = True
        self.nodes = {n.id: n for n in repo.list_nodes(order_by="name")}

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        # ---------------- 基本 ----------------
        basic = QGroupBox("下载地址与保存位置")
        form = QFormLayout(basic)
        form.setSpacing(8)

        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://example.com/app-setup.exe")
        self.url_edit.editingFinished.connect(self._auto_filename)

        self.filename_edit = QLineEdit()
        self.filename_edit.setPlaceholderText("留空则自动从 URL 推断")

        self.dir_edit = QLineEdit(repo.get_setting("download_dir"))
        browse = QPushButton("选择…")
        browse.clicked.connect(self._browse_dir)
        dir_row = QHBoxLayout()
        dir_row.addWidget(self.dir_edit, 1)
        dir_row.addWidget(browse)

        form.addRow("下载地址", self.url_edit)
        form.addRow("保存文件名", self.filename_edit)
        form.addRow("保存目录", dir_row)

        self.device_combo = QComboBox()
        self.device_combo.addItem("不绑定测试设备（仅下载）", None)
        for device in repo.list_devices():
            label = f"{device['name']} · {device['platform']} · {device['status']}"
            self.device_combo.addItem(label, device["id"])
        form.addRow("测试设备", self.device_combo)
        hint_device = QLabel("绑定设备后，可在「安装测试」把下载结果安装到该设备并记录结果。")
        hint_device.setObjectName("muted")
        hint_device.setWordWrap(True)
        form.addRow("", hint_device)
        layout.addWidget(basic)

        # ---------------- 代理与地区 ----------------
        proxy_box = QGroupBox("代理节点与地区要求")
        proxy_layout = QVBoxLayout(proxy_box)
        proxy_layout.setSpacing(8)

        if batch:
            self.region_picker = RegionPicker()
            self.auto_region = QCheckBox("按每个节点实测地区自动绑定（推荐）")
            self.auto_region.setChecked(True)
            proxy_layout.addWidget(self.auto_region)
            proxy_layout.addWidget(self.region_picker)

            self.node_table = QTableWidget(0, 6)
            self.node_table.setHorizontalHeaderLabels(
                ["选择", "节点名称", "出口 IP", "实际地区", "延迟", "状态"]
            )
            self.node_table.verticalHeader().setVisible(False)
            self.node_table.setSelectionMode(QAbstractItemView.NoSelection)
            self.node_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
            self.node_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
            self.node_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
            proxy_layout.addWidget(self.node_table, 1)
            self._fill_node_table()
        else:
            self.node_combo = QComboBox()
            self.node_combo.setMinimumWidth(360)
            self._fill_node_combo()
            self.node_combo.currentIndexChanged.connect(self._on_node_changed)
            proxy_layout.addWidget(self.node_combo)

            self.node_info = QLabel("请选择代理节点")
            self.node_info.setObjectName("muted")
            self.node_info.setWordWrap(True)
            proxy_layout.addWidget(self.node_info)

            req_label = QLabel("地区要求（留空表示不限，非空时下载前会严格校验出口 IP）")
            req_label.setObjectName("muted")
            proxy_layout.addWidget(req_label)
            self.region_picker = RegionPicker()
            fill_btn = QPushButton("按节点实测地区填充")
            fill_btn.clicked.connect(self._fill_region_from_node)
            region_row = QHBoxLayout()
            region_row.addWidget(self.region_picker, 1)
            region_row.addWidget(fill_btn)
            proxy_layout.addLayout(region_row)
        layout.addWidget(proxy_box)

        # ---------------- 高级 ----------------
        advanced = QGroupBox("高级参数")
        adv_form = QFormLayout(advanced)
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(1, 16)
        self.threads_spin.setValue(max(1, repo.get_int("default_threads", 4)))
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)
        self.retries_spin.setValue(max(0, repo.get_int("default_max_retries", 3)))
        self.speed_spin = QSpinBox()
        self.speed_spin.setRange(0, 204800)
        self.speed_spin.setValue(max(0, repo.get_int("max_speed_kbps", 0)))
        self.speed_spin.setSuffix(" KB/s（0 = 不限）")
        self.verify_combo = QComboBox()
        self.verify_combo.addItem("校验文件大小", "size")
        self.verify_combo.addItem("SHA-256 校验", "sha256")
        self.verify_combo.addItem("不校验", "none")
        self.sha_edit = QLineEdit()
        self.sha_edit.setPlaceholderText("可选：预期的 SHA-256（64 位十六进制）")
        self.sha_edit.setEnabled(False)
        self.verify_combo.currentIndexChanged.connect(
            lambda: self.sha_edit.setEnabled(self.verify_combo.currentData() == "sha256")
        )
        adv_form.addRow("下载线程数", self.threads_spin)
        adv_form.addRow("失败重试次数", self.retries_spin)
        adv_form.addRow("限速", self.speed_spin)
        adv_form.addRow("完成校验", self.verify_combo)
        adv_form.addRow("预期 SHA-256", self.sha_edit)
        layout.addWidget(advanced)

        self.start_check = QCheckBox("创建后立即开始下载（每个任务独立使用所选代理）")
        self.start_check.setChecked(True)
        layout.addWidget(self.start_check)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("创建任务")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._on_node_changed()

    # ------------------------------------------------------------ 节点列表
    def _node_text(self, node) -> str:
        return (
            f"{node.name}  |  {node.protocol.upper()} {node.host}:{node.port}  |  "
            f"{node.geo_text()}  |  {NODE_STATE_LABELS.get(node.status, node.status)}"
        )

    def _fill_node_combo(self) -> None:
        self.node_combo.clear()
        self.node_combo.addItem("请选择代理节点…", None)
        for node in self.nodes.values():
            self.node_combo.addItem(self._node_text(node), node.id)

    def _fill_node_table(self) -> None:
        nodes = list(self.nodes.values())
        self.node_table.setRowCount(len(nodes))
        for row, node in enumerate(nodes):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Checked if node.status == "available" else Qt.Unchecked)
            check.setData(Qt.UserRole, node.id)
            self.node_table.setItem(row, 0, check)
            self.node_table.setItem(row, 1, make_item(node.name, tooltip=node.display_url()))
            self.node_table.setItem(row, 2, make_item(node.exit_ip or "-"))
            self.node_table.setItem(row, 3, make_item(node.geo_text()))
            self.node_table.setItem(row, 4, make_item(
                f"{node.latency_ms} ms" if node.latency_ms else "-"))
            color = "#4ADE80" if node.status == "available" else "#8892A4"
            self.node_table.setItem(row, 5, make_item(
                NODE_STATE_LABELS.get(node.status, node.status), color=color))

    def _on_node_changed(self, *_args) -> None:
        node_id = self.node_combo.currentData() if hasattr(self, "node_combo") else None
        node = self.nodes.get(node_id)
        if not node:
            self.node_info.setText("请选择代理节点")
            return
        self.node_info.setText(
            f"出口 IP：{node.exit_ip or '未检测'}　实际地区：{node.geo_text()}"
            f"（{node.geo_precision}）　延迟：{node.latency_ms or '-'} ms　"
            f"状态：{NODE_STATE_LABELS.get(node.status, node.status)}"
            + ("　⚠ 疑似透明代理" if node.transparent else "")
        )

    def _fill_region_from_node(self) -> None:
        node = self.nodes.get(self.node_combo.currentData())
        if not node or not node.exit_ip:
            QMessageBox.information(self, "提示", "该节点还没有实测地区信息，请先在「IP 节点管理」中检测。")
            return
        self.region_picker.set_query(
            RegionQuery(node.geo_country, node.geo_province, node.geo_city, node.geo_district)
        )

    # ------------------------------------------------------------ 其它
    def _browse_dir(self) -> None:
        directory = QFileDialog.getExistingDirectory(self, "选择保存目录", self.dir_edit.text())
        if directory:
            self.dir_edit.setText(directory)

    def _auto_filename(self) -> None:
        if self.filename_edit.text().strip():
            return
        url = self.url_edit.text().strip()
        if url:
            self.filename_edit.setText(filename_from_url(url))

    def _on_accept(self) -> None:
        url = self.url_edit.text().strip()
        try:
            check_target_url(url, self.repo.get_bool("allow_private_targets", False))
        except SecurityError as exc:
            QMessageBox.critical(self, "下载地址不可用", str(exc))
            return
        filename = safe_filename(
            self.filename_edit.text().strip() or filename_from_url(url)
        )
        save_dir = self.dir_edit.text().strip()
        if not save_dir:
            QMessageBox.critical(self, "缺少保存目录", "请选择保存目录")
            return
        Path(save_dir).mkdir(parents=True, exist_ok=True)

        selected: list[tuple[int | None, RegionQuery | None]] = []
        if self.batch:
            for row in range(self.node_table.rowCount()):
                item = self.node_table.item(row, 0)
                if item and item.checkState() == Qt.Checked:
                    node = self.nodes.get(item.data(Qt.UserRole))
                    if node:
                        selected.append((node.id, None))
            if not selected:
                QMessageBox.warning(self, "未选择节点", "请至少勾选一个代理节点。")
                return
        else:
            node_id = self.node_combo.currentData()
            if not node_id:
                QMessageBox.warning(self, "未选择代理节点", "每个下载任务必须绑定一个代理节点。")
                return
            selected.append((node_id, self.region_picker.query()))

        mode = self.verify_combo.currentData()
        sha = self.sha_edit.text().strip().lower()
        if mode == "sha256" and sha and (len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha)):
            QMessageBox.critical(self, "SHA-256 格式错误", "SHA-256 应为 64 位十六进制字符串。")
            return

        for node_id, region in selected:
            node = self.nodes.get(node_id)
            if self.batch and self.auto_region.isChecked() and node and node.exit_ip:
                region = RegionQuery(
                    node.geo_country, node.geo_province, node.geo_city, node.geo_district
                )
            elif self.batch and region is None:
                region = self.region_picker.query()
            self.task_data.append({
                "url": url,
                "filename": filename,
                "save_dir": save_dir,
                "proxy_node_id": node_id,
                "device_id": self.device_combo.currentData(),
                "software_name": Path(filename).stem,
                "req_country": region.country if region else None,
                "req_province": region.province if region else None,
                "req_city": region.city if region else None,
                "req_district": region.district if region else None,
                "threads": self.threads_spin.value(),
                "max_retries": self.retries_spin.value(),
                "max_speed_kbps": self.speed_spin.value(),
                "verify_mode": mode,
                "expected_sha256": sha or None,
            })
        self.start_now = self.start_check.isChecked()
        self.accept()
