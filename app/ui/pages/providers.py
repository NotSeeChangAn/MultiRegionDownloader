"""代理管理中心页：供应商、租约、网络审计三块合一。"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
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
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.services import Services
from app.ui.widgets import Card, PageHeader, make_item

logger = logging.getLogger(__name__)


class _ProviderDialog(QDialog):
    def __init__(self, parent=None, data: dict | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("代理供应商")
        self.setMinimumWidth(520)
        form = QFormLayout(self)
        data = data or {}
        self.name = QLineEdit(data.get("name", ""))
        self.kind = QComboBox()
        self.kind.addItems(["list", "api"])
        self.kind.setCurrentText(data.get("kind", "list"))
        self.list_url = QLineEdit(data.get("list_url") or "")
        self.list_url.setPlaceholderText("https://example.com/proxies.txt（每行 host:port 或 scheme://user:pass@host:port）")
        self.api_url = QLineEdit(data.get("api_url_template") or "")
        self.api_url.setPlaceholderText("https://api.example.com/get?key={key}&num=10")
        self.api_key = QLineEdit("")
        self.api_key.setPlaceholderText("留空则不修改已保存的 Key")
        self.api_key.setEchoMode(QLineEdit.Password)
        self.api_path = QLineEdit(data.get("api_result_path") or "")
        self.api_path.setPlaceholderText("data.list（点号路径，可留空）")
        self.quota = QSpinBox()
        self.quota.setRange(0, 1_000_000)
        self.quota.setValue(int(data.get("quota_per_day") or 0))
        self.enabled = QCheckBox("启用")
        self.enabled.setChecked(bool(data.get("enabled", 1)))

        form.addRow("名称", self.name)
        form.addRow("类型", self.kind)
        form.addRow("列表地址", self.list_url)
        form.addRow("API 地址", self.api_url)
        form.addRow("API Key", self.api_key)
        form.addRow("结果路径", self.api_path)
        form.addRow("每日额度", self.quota)
        form.addRow("", self.enabled)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._original_key = data.get("api_key_enc")

    def payload(self) -> dict:
        return {
            "name": self.name.text().strip(),
            "kind": self.kind.currentText(),
            "list_url": self.list_url.text().strip() or None,
            "api_url_template": self.api_url.text().strip() or None,
            "api_key": self.api_key.text().strip() or None,
            "api_result_path": self.api_path.text().strip() or None,
            "quota_per_day": self.quota.value(),
            "enabled": 1 if self.enabled.isChecked() else 0,
        }


class ProvidersPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.registry = services.providers
        self.leases = services.leases
        self.bridge = bridge
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(PageHeader(
            "代理管理中心",
            "供应商（列表 / API）→ 节点池 → 租约；租约按「实际出口 IP」独占，"
            "被浏览器、下载任务、虚拟手机分别持有，互不干扰。",
        ))

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_providers(), "供应商")
        self.tabs.addTab(self._build_leases(), "租约")
        self.tabs.addTab(self._build_audit(), "网络审计")

        self._timer = QTimer(self)
        self._timer.setInterval(4000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()
        self.refresh()

    # ------------------------------------------------------------ 供应商
    def _build_providers(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 8, 0, 0)

        bar = QHBoxLayout()
        self.btn_add = QPushButton("添加供应商")
        self.btn_edit = QPushButton("编辑")
        self.btn_del = QPushButton("删除")
        self.btn_del.setObjectName("danger")
        self.btn_fetch = QPushButton("拉取到节点池")
        self.btn_fetch.setObjectName("primary")
        for btn in (self.btn_add, self.btn_edit, self.btn_del, self.btn_fetch):
            bar.addWidget(btn)
        bar.addStretch(1)
        self.lab_provider = QLabel("")
        self.lab_provider.setObjectName("muted")
        bar.addWidget(self.lab_provider)
        box.addLayout(bar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["名称", "类型", "地址", "启用", "最近拉取", "本次数量", "最近错误"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        box.addWidget(self.table, 1)

        self.btn_add.clicked.connect(self._add_provider)
        self.btn_edit.clicked.connect(self._edit_provider)
        self.btn_del.clicked.connect(self._delete_provider)
        self.btn_fetch.clicked.connect(self._fetch_provider)
        self.table.doubleClicked.connect(lambda _i: self._edit_provider())
        return page

    def _selected_provider(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        item = self.table.item(row, 0)
        return getattr(item, "_provider", None) if item else None

    def _add_provider(self) -> None:
        dlg = _ProviderDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            self.registry.save(dlg.payload())
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _edit_provider(self) -> None:
        provider = self._selected_provider()
        if not provider:
            return
        dlg = _ProviderDialog(self, provider)
        if dlg.exec() != QDialog.Accepted:
            return
        payload = dlg.payload()
        payload["id"] = provider["id"]
        try:
            self.registry.save(payload)
            self.refresh()
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))

    def _delete_provider(self) -> None:
        provider = self._selected_provider()
        if not provider:
            return
        if QMessageBox.question(self, "删除供应商", f"确定删除「{provider['name']}」？节点池里的节点不会被删除。") != QMessageBox.Yes:
            return
        self.registry.remove(provider["id"])
        self.refresh()

    def _fetch_provider(self) -> None:
        provider = self._selected_provider()
        if not provider or self._busy:
            return
        self._busy = True
        self.btn_fetch.setEnabled(False)
        self.lab_provider.setText("正在拉取…")

        def work() -> None:
            try:
                from app.proxy.parser import parse_many

                lines = self.registry.fetch(provider["id"])
                parsed, errors = parse_many(lines)
                added, skipped = self.repo.upsert_candidates(
                    [(p.host, p.port, p.protocol) for p in parsed],
                    source_id=None, name_prefix=f"{provider['name']}",
                )
                message = f"拉取 {len(lines)} 行，新增 {added}，跳过 {skipped}，解析失败 {len(errors)}"
            except Exception as exc:
                message = f"拉取失败：{exc}"
            self._fetch_done(message)

        threading.Thread(target=work, name="provider-fetch", daemon=True).start()

    def _fetch_done(self, message: str) -> None:
        self._busy = False
        self.btn_fetch.setEnabled(True)
        self.lab_provider.setText(message)
        self.refresh()
        from app.utils.events import TOPIC_NODE_UPDATED, bus

        bus.emit(TOPIC_NODE_UPDATED, {"source": "provider"})

    # ------------------------------------------------------------ 租约
    def _build_leases(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.btn_release = QPushButton("释放选中租约")
        self.btn_release_all = QPushButton("释放全部")
        self.btn_release_all.setObjectName("danger")
        bar.addWidget(self.btn_release)
        bar.addWidget(self.btn_release_all)
        self.btn_netguard = QPushButton("网络体检")
        self.btn_netguard.setToolTip("对选中租约的节点做真实出口、请求头、DNS、IPv6 检查")
        self.btn_netguard.clicked.connect(self._netguard_selected)
        bar.addWidget(self.btn_netguard)
        bar.addStretch(1)
        self.lab_lease_stats = QLabel("")
        self.lab_lease_stats.setObjectName("muted")
        bar.addWidget(self.lab_lease_stats)
        box.addLayout(bar)

        self.lease_table = QTableWidget(0, 8)
        self.lease_table.setHorizontalHeaderLabels(
            ["租约", "持有者", "节点", "出口 IP", "地区", "状态", "创建时间", "绑定键"]
        )
        self.lease_table.verticalHeader().setVisible(False)
        self.lease_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.lease_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        box.addWidget(self.lease_table, 1)
        self.btn_release.clicked.connect(self._release_selected)
        self.btn_release_all.clicked.connect(self._release_all)
        return page

    def _release_selected(self) -> None:
        row = self.lease_table.currentRow()
        if row < 0:
            return
        item = self.lease_table.item(row, 0)
        lease_id = getattr(item, "_lease_id", None) if item else None
        if lease_id:
            self.leases.release(lease_id)
            self.refresh()

    def _release_all(self) -> None:
        if QMessageBox.question(self, "释放全部租约",
                                "会断开所有浏览器标签页、下载任务和虚拟手机当前使用的出口，确定继续？") != QMessageBox.Yes:
            return
        n = self.leases.release_all()
        self.lab_lease_stats.setText(f"已释放 {n} 条租约（相关会话需要重新验证出口）")
        self.refresh()

    def _netguard_selected(self) -> None:
        row = self.lease_table.currentRow()
        item = self.lease_table.item(row, 0) if row >= 0 else None
        lease_id = getattr(item, "_lease_id", None) if item else None
        if not lease_id:
            QMessageBox.information(self, "网络体检", "请先在租约列表里选择一条租约")
            return
        lease = self.repo.get_lease(lease_id) or {}
        node = self.repo.get_node(lease.get("node_id")) if lease.get("node_id") else None
        if not node:
            QMessageBox.warning(self, "网络体检", "找不到这条租约绑定的节点")
            return
        self.btn_netguard.setEnabled(False)
        self.lab_lease_stats.setText("正在体检（真实发起请求，约 10-30 秒）…")

        def work() -> None:
            try:
                verdict = self.services.netguard.assess_proxy(
                    node.proxy_url(), exit_ip=lease.get("exit_ip") or "",
                    node_id=node.id)
                text = verdict.summary()
            except Exception as exc:  # noqa: BLE001
                text = f"体检失败：{exc}"
            self._netguard_done(text)

        threading.Thread(target=work, name="netguard", daemon=True).start()

    def _netguard_done(self, text: str) -> None:
        self.btn_netguard.setEnabled(True)
        self.lab_lease_stats.setText("体检完成")
        dlg = QMessageBox(self)
        dlg.setWindowTitle("网络体检结果")
        dlg.setText(text)
        dlg.setDetailedText(text)
        dlg.exec()

    # ------------------------------------------------------------ 审计
    def _build_audit(self) -> QWidget:
        page = QWidget()
        box = QVBoxLayout(page)
        box.setContentsMargins(0, 8, 0, 0)
        bar = QHBoxLayout()
        self.filter_owner = QComboBox()
        self.filter_owner.addItems(["全部", "browser", "download", "android", "probe"])
        self.filter_allowed = QComboBox()
        self.filter_allowed.addItems(["全部", "仅允许", "仅拒绝"])
        bar.addWidget(QLabel("来源"))
        bar.addWidget(self.filter_owner)
        bar.addWidget(QLabel("结果"))
        bar.addWidget(self.filter_allowed)
        bar.addStretch(1)
        self.lab_audit = QLabel("")
        self.lab_audit.setObjectName("muted")
        bar.addWidget(self.lab_audit)
        box.addLayout(bar)

        self.audit_table = QTableWidget(0, 8)
        self.audit_table.setHorizontalHeaderLabels(
            ["时间", "来源", "持有者", "目标", "租约", "结果", "原因", "流量"]
        )
        self.audit_table.verticalHeader().setVisible(False)
        self.audit_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        box.addWidget(self.audit_table, 1)
        self.filter_owner.currentIndexChanged.connect(lambda _i: self.refresh())
        self.filter_allowed.currentIndexChanged.connect(lambda _i: self.refresh())
        return page

    # ------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        self._refresh_providers()
        self._refresh_leases()
        if self.tabs.currentIndex() == 2:
            self._refresh_audit()

    def _refresh_providers(self) -> None:
        providers = self.registry.providers()
        self.table.setRowCount(len(providers))
        for row, provider in enumerate(providers):
            name = make_item(provider.get("name"))
            name._provider = provider
            self.table.setItem(row, 0, name)
            self.table.setItem(row, 1, make_item("API" if provider.get("kind") == "api" else "列表"))
            addr = provider.get("api_url_template") if provider.get("kind") == "api" else provider.get("list_url")
            self.table.setItem(row, 2, make_item(addr))
            self.table.setItem(row, 3, make_item("是" if provider.get("enabled") else "否"))
            self.table.setItem(row, 4, make_item(provider.get("last_fetch_at")))
            self.table.setItem(row, 5, make_item(provider.get("last_fetch_count")))
            self.table.setItem(row, 6, make_item(provider.get("last_error")))

    def _refresh_leases(self) -> None:
        rows = self.repo.list_leases(state="active", limit=200)
        self.lease_table.setRowCount(len(rows))
        for index, lease in enumerate(rows):
            id_item = make_item(lease.get("id"))
            id_item._lease_id = lease.get("id")
            self.lease_table.setItem(index, 0, id_item)
            self.lease_table.setItem(index, 1, make_item(f"{lease.get('owner_type')}/{lease.get('owner_id')}"))
            self.lease_table.setItem(index, 2, make_item(lease.get("node_id")))
            self.lease_table.setItem(index, 3, make_item(lease.get("exit_ip")))
            import json

            try:
                geo = json.loads(lease.get("geo_json") or "{}")
            except ValueError:
                geo = {}
            text = " / ".join(str(geo.get(k)) for k in ("country", "province", "city", "district") if geo.get(k))
            self.lease_table.setItem(index, 4, make_item(text or "-"))
            self.lease_table.setItem(index, 5, make_item(lease.get("state")))
            self.lease_table.setItem(index, 6, make_item(lease.get("created_at")))
            self.lease_table.setItem(index, 7, make_item(lease.get("bind_key")))
        stats = self.leases.stats()
        self.lab_lease_stats.setText(
            f"活跃 {len(rows)} · 池 {stats.get('pool')} · 冷却 {len(stats.get('cooldown') or {})}"
        )

    def _refresh_audit(self) -> None:
        owner = self.filter_owner.currentText()
        allowed = self.filter_allowed.currentText()
        rows = self.repo.list_audit(
            owner_type=None if owner == "全部" else owner,
            allowed=None if allowed == "全部" else (1 if allowed == "仅允许" else 0),
            limit=300,
        )
        self.audit_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.audit_table.setItem(index, 0, make_item(row.get("ts")))
            self.audit_table.setItem(index, 1, make_item(row.get("owner_type")))
            self.audit_table.setItem(index, 2, make_item(row.get("owner_id")))
            self.audit_table.setItem(index, 3, make_item(f"{row.get('host')}:{row.get('port')}"))
            self.audit_table.setItem(index, 4, make_item(row.get("lease_id")))
            self.audit_table.setItem(index, 5, make_item("允许" if row.get("allowed") else "拒绝",
                                                         color="#4ADE80" if row.get("allowed") else "#F87171"))
            self.audit_table.setItem(index, 6, make_item(row.get("reason")))
            self.audit_table.setItem(index, 7, make_item(f"{row.get('bytes_up', 0)} / {row.get('bytes_down', 0)}"))
        stats = self.services.audit.stats()
        self.lab_audit.setText(f"审计队列 {stats['queued']} · 已写入 {stats['written']} · 丢弃 {stats['dropped']}")
