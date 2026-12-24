"""IP 节点管理页：统一管理手动/自动采集的代理节点。"""
from __future__ import annotations

import csv
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import (
    GEO_PRECISION_LABELS,
    NODE_AVAILABLE,
    NODE_STATE_LABELS,
    NODE_UNAVAILABLE,
)
from app.proxy.model import ProxyNode
from app.proxy.parser import format_export
from app.services import Services
from app.ui.dialogs.node_dialog import NodeDialog
from app.ui.widgets import PageHeader, RegionPicker, make_item
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class _TestBridge(QObject):
    progress = Signal(int, int, str, bool)
    done = Signal(object)


class NodesPage(QWidget):
    gotoImport = Signal()

    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self._rows: dict[int, int] = {}
        self._dirty = False
        self._testing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(PageHeader(
            "IP 节点管理",
            "节点的真实归属地来自实测出口 IP 的地理查询；来源标签不会被采信。精度列会明确区分区县级 / 市级 / 未知。",
        ))

        # ---------------- 筛选 ----------------
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.region_picker = RegionPicker(with_labels=False)
        self.status_combo = QComboBox()
        self.status_combo.addItem("全部状态", None)
        self.status_combo.addItem("可用", NODE_AVAILABLE)
        self.status_combo.addItem("不可用", NODE_UNAVAILABLE)
        self.status_combo.addItem("未检测", "unknown")
        self.protocol_combo = QComboBox()
        self.protocol_combo.addItem("全部协议", None)
        self.protocol_combo.addItem("HTTP", "http")
        self.protocol_combo.addItem("HTTPS", "https")
        self.protocol_combo.addItem("SOCKS5", "socks5")
        self.keyword_edit = QComboBox()
        self.keyword_edit.setEditable(True)
        self.keyword_edit.lineEdit().setPlaceholderText("搜索名称 / IP / 城市")
        self.keyword_edit.addItem("")
        self.sort_combo = QComboBox()
        self.sort_combo.addItem("按延迟排序", "latency")
        self.sort_combo.addItem("按名称排序", "name")
        self.sort_combo.addItem("按检测时间排序", "checked")
        for widget in (self.region_picker, self.status_combo, self.protocol_combo,
                       self.keyword_edit, self.sort_combo):
            filter_row.addWidget(widget)
        btn_filter = QPushButton("应用筛选")
        btn_filter.clicked.connect(self.refresh_table)
        filter_row.addWidget(btn_filter)
        layout.addLayout(filter_row)

        # ---------------- 工具栏 ----------------
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_add = QPushButton("添加节点")
        self.btn_add.setObjectName("primary")
        self.btn_edit = QPushButton("编辑")
        self.btn_delete = QPushButton("删除")
        self.btn_delete.setObjectName("danger")
        self.btn_test = QPushButton("测试选中")
        self.btn_test_all = QPushButton("批量检测")
        self.btn_export = QPushButton("导出")
        self.btn_import = QPushButton("导入节点")
        self.btn_stop = QPushButton("停止检测")
        self.btn_stop.setEnabled(False)
        for btn in (self.btn_add, self.btn_edit, self.btn_delete, self.btn_test,
                    self.btn_test_all, self.btn_export, self.btn_import, self.btn_stop):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.count_label = QLabel("")
        self.count_label.setObjectName("muted")
        toolbar.addWidget(self.count_label)
        layout.addLayout(toolbar)

        self.btn_add.clicked.connect(self._add_node)
        self.btn_edit.clicked.connect(self._edit_node)
        self.btn_delete.clicked.connect(self._delete_nodes)
        self.btn_test.clicked.connect(lambda: self._test(nodes_only_selected=True))
        self.btn_test_all.clicked.connect(lambda: self._test(nodes_only_selected=False))
        self.btn_export.clicked.connect(self._export)
        self.btn_import.clicked.connect(self.gotoImport.emit)
        self.btn_stop.clicked.connect(self._stop_test)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setRange(0, 100)
        layout.addWidget(self.progress)

        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels([
            "ID", "节点名称", "协议", "地址", "出口 IP", "实测归属地", "精度",
            "延迟", "状态", "透明", "最后检测", "来源",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setSortingEnabled(False)
        for index in range(12):
            self.table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 44)
        self.table.setColumnWidth(1, 176)
        self.table.setColumnWidth(2, 62)
        self.table.setColumnWidth(3, 146)
        self.table.setColumnWidth(4, 116)
        self.table.setColumnWidth(5, 196)
        self.table.setColumnWidth(6, 86)
        self.table.setColumnWidth(7, 62)
        self.table.setColumnWidth(8, 64)
        self.table.setColumnWidth(9, 54)
        self.table.setColumnWidth(10, 142)
        self.table.setColumnWidth(11, 70)
        self.table.doubleClicked.connect(lambda _idx: self._edit_node())
        layout.addWidget(self.table, 1)

        self.bridge.nodeUpdated.connect(lambda _payload: self._mark_dirty())

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(1200)
        self._refresh_timer.timeout.connect(self._refresh_if_dirty)
        self._refresh_timer.start()

        self.refresh_table()
        self.refresh_regions()

    # ------------------------------------------------------------ 数据
    def _distinct(self, field: str) -> list[str]:
        rows = self.repo.db.query_all(
            f"SELECT DISTINCT {field} FROM proxy_nodes WHERE {field} IS NOT NULL AND {field} != '' ORDER BY {field}"
        )
        return [row[0] for row in rows]

    def refresh_regions(self) -> None:
        self.region_picker.populate(
            self._distinct("geo_country"), self._distinct("geo_province"),
            self._distinct("geo_city"), self._distinct("geo_district"),
        )

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _refresh_if_dirty(self) -> None:
        if self._dirty:
            self._dirty = False
            self.refresh_table(keep_selection=True)

    def refresh_table(self, keep_selection: bool = False) -> None:
        query = self.region_picker.query()
        keyword = self.keyword_edit.currentText().strip() or None
        nodes = self.repo.list_nodes(
            country=query.country, province=query.province,
            city=query.city, district=query.district,
            status=self.status_combo.currentData(),
            protocol=self.protocol_combo.currentData(),
            keyword=keyword,
            order_by=self.sort_combo.currentData(),
        )
        selected = self._selected_ids() if keep_selection else []
        self.table.setRowCount(len(nodes))
        self._rows = {}
        for row, node in enumerate(nodes):
            self._rows[node.id] = row
            self.table.setItem(row, 0, make_item(str(node.id)))
            self.table.setItem(row, 1, make_item(node.name, tooltip=node.display_url()))
            self.table.setItem(row, 2, make_item(node.protocol.upper()))
            self.table.setItem(row, 3, make_item(f"{node.host}:{node.port}"))
            self.table.setItem(row, 4, make_item(node.exit_ip or "-"))
            self.table.setItem(row, 5, make_item(node.geo_text(), tooltip=node.geo_source or ""))
            self.table.setItem(row, 6, make_item(
                GEO_PRECISION_LABELS.get(node.geo_precision, node.geo_precision),
                tooltip=f"数据源：{node.geo_source or '未知'}"))
            self.table.setItem(row, 7, make_item(
                f"{node.latency_ms}" if node.latency_ms is not None else "-"))
            state_color = {"available": "#4ADE80", "unavailable": "#F87171"}.get(node.status, "#8892A4")
            self.table.setItem(row, 8, make_item(
                NODE_STATE_LABELS.get(node.status, node.status), color=state_color))
            self.table.setItem(row, 9, make_item(
                "疑似" if node.transparent else "正常",
                color="#FBBF24" if node.transparent else "#8892A4"))
            self.table.setItem(row, 10, make_item(node.last_checked_at or "-"))
            self.table.setItem(row, 11, make_item("手动" if node.is_manual else "自动采集"))

        available = sum(1 for n in nodes if n.status == "available" and not n.transparent)
        self.count_label.setText(f"筛选结果 {len(nodes)} 个 · 其中可用 {available} 个")
        if keep_selection:
            for row in range(self.table.rowCount()):
                if self._node_id_at_row(row) in selected:
                    self.table.selectRow(row)

    def _node_id_at_row(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        try:
            return int(item.text())
        except (AttributeError, ValueError):
            return None

    def _selected_ids(self) -> list[int]:
        model = self.table.selectionModel()
        if not model:
            return []
        ids = []
        for index in model.selectedRows():
            node_id = self._node_id_at_row(index.row())
            if node_id:
                ids.append(node_id)
        return ids

    # ------------------------------------------------------------ 操作
    def _add_node(self) -> None:
        dialog = NodeDialog(parent=self)
        if dialog.exec() != dialog.Accepted:
            return
        node = dialog.result_node()
        try:
            self.repo.add_node(node)
        except Exception as exc:
            QMessageBox.warning(self, "添加失败", str(exc))
            return
        self.repo.log_operation("node_add", f"{node.host}:{node.port}", node.protocol)
        self.refresh_table()
        self.refresh_regions()
        QMessageBox.information(
            self, "节点已添加",
            "节点已保存。请点击「测试选中」检测真实出口 IP 与归属地，检测前状态为「未检测」。",
        )

    def _edit_node(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        node = self.repo.get_node(ids[0])
        if not node:
            return
        dialog = NodeDialog(node, self)
        if dialog.exec() != dialog.Accepted:
            return
        changed = getattr(node, "_endpoint_changed", False)
        try:
            self.repo.update_node(node, reset_result=changed)
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", str(exc))
            return
        self.repo.log_operation("node_update", f"{node.host}:{node.port}", "修改节点")
        self.refresh_table(keep_selection=True)
        self.refresh_regions()

    def _delete_nodes(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        if QMessageBox.question(self, "删除节点", f"确定删除 {len(ids)} 个节点？") != QMessageBox.Yes:
            return
        self.repo.delete_nodes(ids)
        self.repo.log_operation("node_delete", f"{len(ids)} 个节点", "批量删除")
        self.refresh_table(keep_selection=True)
        self.refresh_regions()

    def _test(self, nodes_only_selected: bool) -> None:
        if self._testing:
            QMessageBox.information(self, "检测进行中", "已有检测任务在运行，请等待完成或点击停止。")
            return
        if nodes_only_selected:
            ids = self._selected_ids()
            if not ids:
                QMessageBox.information(self, "未选择节点", "请先在表格中选择要检测的节点。")
                return
            nodes = [n for n in (self.repo.get_node(i) for i in ids) if n]
        else:
            query = self.region_picker.query()
            nodes = self.repo.list_nodes(
                country=query.country, province=query.province, city=query.city,
                district=query.district, status=self.status_combo.currentData(),
                protocol=self.protocol_combo.currentData(),
                keyword=self.keyword_edit.currentText().strip() or None,
                order_by=self.sort_combo.currentData(),
            )
        if not nodes:
            QMessageBox.information(self, "没有节点", "当前筛选条件下没有可检测的节点。")
            return
        if len(nodes) > 200:
            if QMessageBox.question(
                self, "节点较多", f"将检测 {len(nodes)} 个节点，可能耗时很久且会消耗大量网络请求。继续？"
            ) != QMessageBox.Yes:
                return
        self._run_batch_test(nodes)

    def _run_batch_test(self, nodes: list[ProxyNode]) -> None:
        self._testing = True
        self.services.tester.reset()
        self.btn_stop.setEnabled(True)
        self.btn_test.setEnabled(False)
        self.btn_test_all.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(nodes))
        self.progress.setValue(0)
        self.progress.setFormat(f"检测中 0/{len(nodes)}")

        bridge = _TestBridge(self)
        bridge.setParent(self)

        def on_progress(done: int, total: int, node: ProxyNode, result) -> None:
            bridge.progress.emit(done, total, node.name, result.ok)

        def on_done(stats) -> None:
            bridge.done.emit(stats)

        def runner() -> None:
            try:
                stats = self.services.tester.test_many(
                    nodes, concurrency=self.repo.get_int("proxy_test_concurrency", 16),
                    progress=on_progress,
                )
                on_done(stats)
            except Exception:
                logger.exception("批量检测失败")
                bridge.done.emit(None)

        bridge.progress.connect(self._on_test_progress)
        bridge.done.connect(self._on_test_done)
        threading.Thread(target=runner, name="ui-batch-test", daemon=True).start()
        self._test_bridge = bridge

    def _on_test_progress(self, done: int, total: int, name: str, ok: bool) -> None:
        self.progress.setValue(done)
        self.progress.setFormat(f"检测中 {done}/{total} · {name} · {'可用' if ok else '失败'}")
        self._dirty = True

    def _on_test_done(self, stats) -> None:
        self._testing = False
        self.btn_stop.setEnabled(False)
        self.btn_test.setEnabled(True)
        self.btn_test_all.setEnabled(True)
        self.progress.setVisible(False)
        if stats:
            available = self.repo.count_nodes("available")
            QMessageBox.information(
                self, "检测完成",
                f"共检测 {stats.total} 个节点，可用 {stats.ok} 个，失败 {stats.failed} 个，"
                f"疑似透明 {stats.transparent} 个，耗时 {stats.elapsed:.1f} 秒。\n"
                f"当前可用节点总数：{available}",
            )
        self.refresh_table(keep_selection=True)
        self.refresh_regions()

    def _stop_test(self) -> None:
        self.services.tester.stop()
        self.btn_stop.setEnabled(False)

    # ------------------------------------------------------------ 导入导出
    def _export(self) -> None:
        ids = self._selected_ids()
        nodes = [n for n in (self.repo.get_node(i) for i in ids) if n] if ids else self.repo.list_nodes()
        if not nodes:
            QMessageBox.information(self, "没有节点", "当前没有可导出的节点。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出节点列表", f"proxy_nodes_{now_iso().replace(':', '').replace(' ', '_')}.csv",
            "CSV 文件 (*.csv);;文本文件 (*.txt)",
        )
        if not path:
            return
        include_auth = False
        if any(n.username for n in nodes):
            answer = QMessageBox.question(
                self, "是否包含账号密码",
                "导出的文件是否包含代理账号与密码？包含密码时请妥善保管该文件。",
            )
            include_auth = answer == QMessageBox.Yes
        try:
            with open(path, "w", encoding="utf-8-sig", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["名称", "协议", "地址", "端口", "代理URL",
                                 "出口IP", "国家", "省份", "城市", "区县", "精度", "延迟ms", "状态", "最后检测"])
                for node in nodes:
                    writer.writerow([
                        node.name, node.protocol, node.host, node.port,
                        format_export(node, include_auth=include_auth),
                        node.exit_ip or "", node.geo_country or "", node.geo_province or "",
                        node.geo_city or "", node.geo_district or "", node.geo_precision,
                        node.latency_ms or "", NODE_STATE_LABELS.get(node.status, node.status),
                        node.last_checked_at or "",
                    ])
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {len(nodes)} 个节点到：\n{path}")

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_table(keep_selection=True)
        self.refresh_regions()
