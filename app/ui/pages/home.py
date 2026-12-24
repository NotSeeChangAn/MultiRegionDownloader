"""首页：出口 IP、代理节点、任务与速度概览，以及最近下载记录。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_NAME, VERSION
from app.core.region import RegionQuery
from app.services import Services
from app.ui.async_task import AsyncRunner
from app.ui.widgets import Card, LogView, PageHeader, RegionPicker, StatCard, make_item
from app.utils.helpers import format_bytes, format_speed, format_eta, now_iso


class HomePage(QWidget):
    def __init__(self, services: Services, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self._direct_ip: str | None = None
        self._geo_text = "点击「检测出口 IP」获取"

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(14)

        header = PageHeader(
            "首页",
            "所有下载任务都经由各自绑定的代理真实出口访问目标服务器，检测结果为实测，不做任何伪造。",
        )
        self.btn_phone = QPushButton("手机屏幕")
        self.btn_phone.setToolTip("打开手机屏幕界面（每次随机一台设备）")
        self.btn_phone.clicked.connect(self._open_phone)
        header.layout().addWidget(self.btn_phone, 0, Qt.AlignTop)
        layout.addWidget(header)

        # ---------------- 统计卡片 ----------------
        grid = QGridLayout()
        grid.setSpacing(12)
        self.card_ip = StatCard("当前公网出口 IP（直连）", "-", "尚未检测")
        self.card_node = StatCard("当前代理节点", "无", "没有正在下载的任务")
        self.card_available = StatCard("可用代理节点", "0", "共 0 个节点")
        self.card_tasks = StatCard("下载任务", "0", "正在下载 0 · 已完成 0")
        self.card_speed = StatCard("下载总速度", "-", "0 个活动连接")
        self.card_devices = StatCard("测试设备", "0", "Windows 0 · Android 0")
        self.card_install = StatCard("安装成功", "0", "安装记录 0 条")
        self.card_history = StatCard("历史下载记录", "0", "可在「历史记录」查看与导出")
        cards = [
            self.card_ip, self.card_node, self.card_available, self.card_tasks,
            self.card_speed, self.card_devices, self.card_install, self.card_history,
        ]
        for index, card in enumerate(cards):
            grid.addWidget(card, index // 4, index % 4)
        layout.addLayout(grid)

        # ---------------- 出口检测 + 地区速查 ----------------
        row = QHBoxLayout()
        row.setSpacing(12)

        ip_card = Card()
        title = QLabel("真实出口检测")
        title.setObjectName("sectionTitle")
        ip_card.body.addWidget(title)
        self.ip_detail = QLabel("直连出口 IP 与归属地均来自公开 IP 回显服务与地理库的实时查询。")
        self.ip_detail.setObjectName("muted")
        self.ip_detail.setWordWrap(True)
        ip_card.body.addWidget(self.ip_detail)
        btn_row = QHBoxLayout()
        self.btn_check = QPushButton("检测出口 IP")
        self.btn_check.setObjectName("primary")
        self.btn_check.clicked.connect(self._check_direct_ip)
        btn_row.addWidget(self.btn_check)
        btn_row.addStretch(1)
        ip_card.body.addLayout(btn_row)
        ip_card.body.addStretch(1)
        row.addWidget(ip_card, 3)

        region_card = Card()
        region_title = QLabel("地区可用性速查")
        region_title.setObjectName("sectionTitle")
        region_card.body.addWidget(region_title)
        self.region_picker = RegionPicker()
        region_card.body.addWidget(self.region_picker)
        check_row = QHBoxLayout()
        self.btn_region = QPushButton("检查该地区可用节点")
        self.btn_region.clicked.connect(self._check_region)
        check_row.addWidget(self.btn_region)
        check_row.addStretch(1)
        region_card.body.addLayout(check_row)
        self.region_result = QLabel("选择国家 / 省 / 市 / 区县后检查（仅统计已实测归属地的可用节点）。")
        self.region_result.setObjectName("muted")
        self.region_result.setWordWrap(True)
        region_card.body.addWidget(self.region_result)
        region_card.body.addStretch(1)
        row.addWidget(region_card, 2)
        layout.addLayout(row)

        # ---------------- 最近下载 / 最近测试 ----------------
        recent_row = QHBoxLayout()
        recent_row.setSpacing(12)

        recent_card = Card()
        recent_title = QLabel("最近下载记录")
        recent_title.setObjectName("sectionTitle")
        recent_card.body.addWidget(recent_title)
        self.history_table = QTableWidget(0, 7)
        self.history_table.setHorizontalHeaderLabels(
            ["结束时间", "文件名", "大小", "代理节点", "出口 IP", "归属地", "结果"]
        )
        self.history_table.verticalHeader().setVisible(False)
        self.history_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.history_table.setAlternatingRowColors(True)
        for index in range(7):
            self.history_table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Interactive)
        self.history_table.setColumnWidth(0, 132)
        self.history_table.setColumnWidth(1, 160)
        self.history_table.setColumnWidth(2, 78)
        self.history_table.setColumnWidth(3, 140)
        self.history_table.setColumnWidth(4, 108)
        self.history_table.setColumnWidth(5, 150)
        self.history_table.setColumnWidth(6, 64)
        self.history_table.setMinimumHeight(160)
        recent_card.body.addWidget(self.history_table)
        recent_row.addWidget(recent_card, 3)

        session_card = Card()
        session_title = QLabel("最近测试记录")
        session_title.setObjectName("sectionTitle")
        session_card.body.addWidget(session_title)
        self.session_table = QTableWidget(0, 6)
        self.session_table.setHorizontalHeaderLabels(
            ["时间", "软件", "测试设备", "出口 IP", "归属地", "安装"]
        )
        self.session_table.verticalHeader().setVisible(False)
        self.session_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.session_table.setAlternatingRowColors(True)
        for index in range(6):
            self.session_table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Interactive)
        self.session_table.setColumnWidth(0, 132)
        self.session_table.setColumnWidth(1, 120)
        self.session_table.setColumnWidth(2, 130)
        self.session_table.setColumnWidth(3, 110)
        self.session_table.setColumnWidth(4, 130)
        self.session_table.setColumnWidth(5, 70)
        self.session_table.setMinimumHeight(160)
        session_card.body.addWidget(self.session_table)
        recent_row.addWidget(session_card, 2)
        layout.addLayout(recent_row, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh_stats)
        self.timer.start()

        self.runner = AsyncRunner(self)
        self.runner.succeeded.connect(self._on_direct_result)
        self.runner.failed.connect(self._on_direct_error)

        self.refresh_stats()
        self.refresh_history()
        QTimer.singleShot(800, self._check_direct_ip)

    # ------------------------------------------------------------ 刷新
    def _open_phone(self) -> None:
        window = self.window()
        if hasattr(window, "show_phone"):
            window.show_phone()

    def refresh_stats(self) -> None:
        stats = self.repo.dashboard_stats()
        self.card_available.set_value(str(stats["available_nodes"]))
        self.card_available.set_hint(
            f"共 {stats['total_nodes']} 个节点 · {len(self.repo.region_summary())} 个地区组合"
        )
        self.card_devices.set_value(str(stats["windows_devices"] + stats["android_devices"]))
        self.card_devices.set_hint(
            f"Windows {stats['windows_devices']} · Android {stats['android_devices']} · 在线 {stats['online_devices']}"
        )
        self.card_install.set_value(str(stats["install_ok"]))
        self.card_install.set_hint(
            f"安装记录 {self.repo.statistics_summary()['installs']['total']} 条"
        )
        self.card_tasks.set_value(str(stats["total_tasks"]))
        self.card_tasks.set_hint(
            f"正在下载 {stats['running_tasks']} · 已完成 {stats['completed_tasks']}"
        )
        self.card_history.set_value(str(stats["history_count"]))

        speed = self.services.downloads.total_speed()
        active = self.services.downloads.active_count()
        self.card_speed.set_value(format_speed(speed) if speed else "-")
        self.card_speed.set_hint(f"{active} 个活动连接 · 队列 {self.services.downloads.queued_count()}")

        active_nodes = self.services.downloads.active_node_names()
        if active_nodes:
            self.card_node.set_value(active_nodes[0])
            self.card_node.set_hint(
                f"共 {len(active_nodes)} 个任务使用独立代理"
                if len(active_nodes) > 1 else "每个任务独立绑定代理"
            )
        else:
            self.card_node.set_value("无")
            self.card_node.set_hint("没有正在下载的任务")

        if self._direct_ip:
            self.card_ip.set_value(self._direct_ip)
            self.card_ip.set_hint(self._geo_text)

        self.refresh_history()
        self.refresh_sessions()

    def refresh_history(self) -> None:
        rows = self.repo.list_history(limit=8)
        self.history_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            result_color = "#4ADE80" if row["result"] == "成功" else (
                "#F87171" if row["result"] == "失败" else "#8892A4"
            )
            self.history_table.setItem(index, 0, make_item(row.get("end_time") or "-"))
            self.history_table.setItem(index, 1, make_item(row.get("filename") or "-"))
            self.history_table.setItem(index, 2, make_item(format_bytes(row.get("file_size") or 0)))
            self.history_table.setItem(index, 3, make_item(row.get("proxy_label") or "-"))
            self.history_table.setItem(index, 4, make_item(row.get("exit_ip") or "-"))
            self.history_table.setItem(index, 5, make_item(row.get("geo_summary") or "-"))
            self.history_table.setItem(index, 6, make_item(row.get("result") or "-", color=result_color))

    def refresh_sessions(self) -> None:
        rows = self.repo.list_sessions(limit=8)
        self.session_table.setRowCount(len(rows))
        labels = {
            "none": "未安装", "installing": "安装中", "installed": "已安装",
            "failed": "失败", "uninstalled": "已卸载",
        }
        for index, row in enumerate(rows):
            self.session_table.setItem(index, 0, make_item((row.get("created_at") or "").replace("T", " ")))
            self.session_table.setItem(index, 1, make_item(row.get("software_name") or "-"))
            self.session_table.setItem(index, 2, make_item(row.get("device_name") or "未绑定"))
            self.session_table.setItem(index, 3, make_item(row.get("exit_ip") or "-"))
            self.session_table.setItem(index, 4, make_item(row.get("geo_summary") or "-"))
            self.session_table.setItem(index, 5, make_item(
                labels.get(row.get("install_state") or "none", "未安装")
            ))

    # ------------------------------------------------------------ 出口检测
    def _check_direct_ip(self) -> None:
        if self.runner.busy:
            return
        self.btn_check.setEnabled(False)
        self.btn_check.setText("检测中…")
        self.ip_detail.setText("正在通过公开 IP 回显服务探测本机直连出口 IP，并查询归属地…")

        def task():
            ip = self.services.verifier.direct_ip(force=True)
            geo = self.services.geo.lookup(ip) if ip else None
            return {"ip": ip, "geo": geo}

        self.runner.start(task)

    def _on_direct_result(self, result) -> None:
        self.btn_check.setEnabled(True)
        self.btn_check.setText("检测出口 IP")
        ip = (result or {}).get("ip")
        geo = (result or {}).get("geo")
        if not ip:
            self.ip_detail.setText("直连出口 IP 探测失败：请检查本机网络，或稍后重试。")
            self.card_ip.set_value("-")
            self.card_ip.set_hint("探测失败")
            return
        self._direct_ip = ip
        self._geo_text = f"{geo.text()}（{geo.precision}，来源 {geo.source}）" if geo else "归属地未知"
        self.ip_detail.setText(
            f"直连出口 IP：{ip}\n归属地：{self._geo_text}\n检测时间：{now_iso()}"
        )
        self.card_ip.set_value(ip)
        self.card_ip.set_hint(self._geo_text)

    def _on_direct_error(self, message: str) -> None:
        self.btn_check.setEnabled(True)
        self.btn_check.setText("检测出口 IP")
        self.ip_detail.setText(f"探测失败：{message}")

    # ------------------------------------------------------------ 地区速查
    def refresh_regions(self) -> None:
        nodes = self.repo.list_nodes()
        self.region_picker.populate(
            sorted({n.geo_country for n in nodes if n.geo_country}),
            sorted({n.geo_province for n in nodes if n.geo_province}),
            sorted({n.geo_city for n in nodes if n.geo_city}),
            sorted({n.geo_district for n in nodes if n.geo_district}),
        )

    def _check_region(self) -> None:
        query: RegionQuery = self.region_picker.query()
        if query.is_empty:
            self.region_result.setText("请先选择国家 / 省 / 市 / 区县。")
            return
        matched = self.services.verifier.matching_nodes(query)
        if matched:
            names = "、".join(n.name for n in matched[:3])
            self.region_result.setText(
                f"找到 {len(matched)} 个可用节点符合「{query.text()}」：{names}"
                + ("…" if len(matched) > 3 else "")
            )
        else:
            self.region_result.setText(
                "当前没有找到符合该地区要求的可用公网出口 IP。"
                "可在「自动获取代理」或「手动导入代理」中补充节点后重新检测。"
            )

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_stats()
        self.refresh_regions()

