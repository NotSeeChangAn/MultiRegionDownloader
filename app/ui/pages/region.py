"""地区管理页：国家→省→市→区县统计、按地区筛选节点、地区精度与可信度。"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import GEO_PRECISION_LABELS, GEO_PRECISION_RANK
from app.core.region import RegionQuery
from app.services import Services
from app.ui.async_task import AsyncRunner
from app.ui.widgets import Card, PageHeader, RegionPicker, make_item
from app.utils.helpers import now_iso

NO_REGION_MESSAGE = "当前没有找到符合该地区要求的可用公网出口 IP。"


class RegionPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self.runner = AsyncRunner(self)
        self.runner.succeeded.connect(self._on_retest_done)
        self.runner.failed.connect(lambda msg: QMessageBox.warning(self, "重新检测失败", msg))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)

        layout.addWidget(PageHeader(
            "地区管理",
            "地区统计只使用节点的实测归属地；市级定位不会被当作区县级，未知地区不计入任何区县。",
        ))

        card = Card()
        title = QLabel("按地区查询")
        title.setObjectName("sectionTitle")
        card.body.addWidget(title)
        filter_row = QHBoxLayout()
        self.picker = RegionPicker()
        filter_row.addWidget(self.picker, 1)
        self.btn_query = QPushButton("查询该地区节点")
        self.btn_query.setObjectName("primary")
        self.btn_query.clicked.connect(self._query_region)
        self.btn_refresh = QPushButton("刷新地区统计")
        self.btn_refresh.clicked.connect(self.refresh_regions)
        self.btn_retest = QPushButton("重新检测该地区节点")
        self.btn_retest.clicked.connect(self._retest_region)
        filter_row.addWidget(self.btn_query)
        filter_row.addWidget(self.btn_refresh)
        filter_row.addWidget(self.btn_retest)
        card.body.addLayout(filter_row)
        self.result_label = QLabel("选择地区后查询；只有状态可用且归属地实测匹配的节点才会被计入。")
        self.result_label.setObjectName("muted")
        self.result_label.setWordWrap(True)
        card.body.addWidget(self.result_label)
        layout.addWidget(card)

        tables = QHBoxLayout()
        tables.setSpacing(12)

        region_card = Card()
        region_title = QLabel("地区分布（可用节点）")
        region_title.setObjectName("sectionTitle")
        region_card.body.addWidget(region_title)
        self.region_table = QTableWidget(0, 7)
        self.region_table.setHorizontalHeaderLabels(
            ["国家", "省份", "城市", "区县", "可用节点", "定位精度", "最后检测"]
        )
        self.region_table.verticalHeader().setVisible(False)
        self.region_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.region_table.setAlternatingRowColors(True)
        self.region_table.setSelectionBehavior(QTableWidget.SelectRows)
        for i, width in enumerate((80, 90, 100, 100, 74, 86, 138)):
            self.region_table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.region_table.setColumnWidth(i, width)
        self.region_table.itemSelectionChanged.connect(self._on_region_selected)
        region_card.body.addWidget(self.region_table)
        tables.addWidget(region_card, 3)

        node_card = Card()
        node_title = QLabel("该地区可用节点")
        node_title.setObjectName("sectionTitle")
        node_card.body.addWidget(node_title)
        self.node_table = QTableWidget(0, 6)
        self.node_table.setHorizontalHeaderLabels(
            ["节点", "地址", "实测出口 IP", "实测归属地", "精度", "延迟"]
        )
        self.node_table.verticalHeader().setVisible(False)
        self.node_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.node_table.setAlternatingRowColors(True)
        for i, width in enumerate((120, 132, 116, 150, 70, 70)):
            self.node_table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Interactive)
            self.node_table.setColumnWidth(i, width)
        node_card.body.addWidget(self.node_table)
        tables.addWidget(node_card, 2)
        layout.addLayout(tables, 1)

        self.refresh_regions()

    # ------------------------------------------------------------ 数据
    def refresh_regions(self) -> None:
        rows = self.repo.region_summary(available_only=True)
        rows.sort(key=lambda r: (-int(r["node_count"]), GEO_PRECISION_RANK.get(r["geo_precision"] or "", 0) * -1))
        self.region_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            self.region_table.setItem(index, 0, make_item(row["geo_country"] or "未知"))
            self.region_table.setItem(index, 1, make_item(row["geo_province"] or "-"))
            self.region_table.setItem(index, 2, make_item(row["geo_city"] or "-"))
            district = row["geo_district"] or ("待补充" if row["geo_precision"] != "district" else "-")
            self.region_table.setItem(index, 3, make_item(district, tooltip=(
                "区县未知：该节点只能定位到城市/省级" if row["geo_precision"] != "district" else "已确认到区县"
            )))
            self.region_table.setItem(index, 4, make_item(str(row["node_count"])))
            precision = GEO_PRECISION_LABELS.get(row["geo_precision"] or "unknown", "未知")
            self.region_table.setItem(index, 5, make_item(precision, tooltip=f"数据源精度：{row['geo_precision']}"))
            self.region_table.setItem(index, 6, make_item(row["last_checked"] or "-"))
            self.region_table.item(index, 0).setData(Qt.UserRole, {
                "country": row["geo_country"], "province": row["geo_province"],
                "city": row["geo_city"], "district": row["geo_district"],
                "precision": row["geo_precision"],
            })
        self.result_label.setText(
            f"共 {len(rows)} 个地区组合、"
            f"{sum(int(r['node_count']) for r in rows)} 个可用节点。区县级只在定位精度为 district 时成立。"
        )

    def _on_region_selected(self) -> None:
        items = self.region_table.selectedItems()
        if not items:
            return
        data = self.region_table.item(items[0].row(), 0).data(Qt.UserRole) or {}
        query = RegionQuery(data.get("country"), data.get("province"), data.get("city"), data.get("district"))
        self.picker.set_query(query)
        self._load_nodes(query)

    def _load_nodes(self, query: RegionQuery) -> None:
        nodes = [
            n for n in self.repo.list_nodes(
                country=query.country, province=query.province, city=query.city,
                district=query.district, available_only=True,
            )
            if not n.transparent
        ]
        self.node_table.setRowCount(len(nodes))
        for index, node in enumerate(nodes):
            self.node_table.setItem(index, 0, make_item(node.name, tooltip=node.name))
            self.node_table.setItem(index, 1, make_item(f"{node.host}:{node.port}"))
            self.node_table.setItem(index, 2, make_item(node.exit_ip or "-"))
            self.node_table.setItem(index, 3, make_item(node.geo_text))
            self.node_table.setItem(index, 4, make_item(
                GEO_PRECISION_LABELS.get(node.geo_precision, "未知"),
                tooltip=f"来源：{node.geo_source or '未知'}",
            ))
            self.node_table.setItem(index, 5, make_item(
                f"{node.latency_ms} ms" if node.latency_ms is not None else "-"
            ))

    # ------------------------------------------------------------ 操作
    def _query_region(self) -> None:
        query = self.picker.query()
        if query.is_empty:
            self.result_label.setText("请先选择国家 / 省 / 市 / 区县。")
            return
        matched = self.services.verifier.matching_nodes(query)
        if matched:
            self.result_label.setText(f"找到 {len(matched)} 个可用节点符合「{query.text()}」。")
        else:
            self.result_label.setText(
                f"{NO_REGION_MESSAGE}（要求地区：{query.text()}）"
                "可到「自动获取代理」补充节点，或手工导入已知地区的代理后重新检测。"
            )
        self._load_nodes(query)

    def _retest_region(self) -> None:
        if self.runner.busy:
            return
        query = self.picker.query()
        if query.is_empty:
            QMessageBox.information(self, "提示", "请先选择要重新检测的地区。")
            return
        nodes = self.repo.list_nodes(
            country=query.country, province=query.province, city=query.city, district=query.district,
        )
        if not nodes:
            QMessageBox.information(self, "没有节点", "数据库中还没有该地区的节点。")
            return
        answer = QMessageBox.question(
            self, "重新检测",
            f"将对「{query.text()}」的 {len(nodes)} 个节点重新检测出口 IP 与归属地，可能需要几分钟。继续？",
        )
        if answer != QMessageBox.Yes:
            return
        self.btn_retest.setEnabled(False)
        self.btn_retest.setText("检测中…")
        self.result_label.setText(f"正在重新检测 {len(nodes)} 个节点…")
        ids = [n.id for n in nodes]

        def task():
            stats = self.services.tester.test_many(
                nodes, concurrency=self.repo.get_int("proxy_test_concurrency", 16)
            )
            self.repo.log_operation("region_retest", query.text(), f"{len(ids)} 个节点，可用 {stats.ok}")
            return stats

        self.runner.start(task)

    def _on_retest_done(self, stats) -> None:
        self.btn_retest.setEnabled(True)
        self.btn_retest.setText("重新检测该地区节点")
        self.result_label.setText(
            f"检测完成：{stats.ok}/{stats.total} 个节点可用，耗时 {stats.elapsed:.1f} 秒。"
            f"检测时间 {now_iso()}。"
        )
        self.refresh_regions()
        if self.bridge:
            self.bridge.nodeUpdated.emit({"count": stats.ok})

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_regions()
