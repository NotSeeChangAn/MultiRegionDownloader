"""下载记录页：筛选、查看、删除、导出 CSV。"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path

from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QFileDialog,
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
from app.ui.widgets import PageHeader, make_item
from app.utils.helpers import format_bytes, format_speed, now_iso

logger = logging.getLogger(__name__)


class HistoryPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self._rows: list[dict] = []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(PageHeader(
            "历史记录",
            "每次下载结束都会记录代理节点、真实出口 IP、归属地、测试设备、安装状态、平均速度与校验结果，可导出 CSV。",
        ))

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.start_edit = QDateEdit()
        self.start_edit.setCalendarPopup(True)
        self.start_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_edit.setDate(QDate.currentDate().addDays(-30))
        self.end_edit = QDateEdit()
        self.end_edit.setCalendarPopup(True)
        self.end_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_edit.setDate(QDate.currentDate())
        self.geo_edit = QLineEdit()
        self.geo_edit.setPlaceholderText("按地区筛选（如 阜阳 / 临泉）")
        self.ip_edit = QLineEdit()
        self.ip_edit.setPlaceholderText("按出口 IP 筛选")
        self.result_combo = QComboBox()
        self.result_combo.addItem("全部结果", None)
        self.result_combo.addItem("成功", "成功")
        self.result_combo.addItem("失败", "失败")
        self.result_combo.addItem("已取消", "已取消")
        self.btn_query = QPushButton("查询")
        self.btn_query.setObjectName("primary")
        self.btn_query.clicked.connect(self.refresh_table)

        filters.addWidget(QLabel("从"))
        filters.addWidget(self.start_edit)
        filters.addWidget(QLabel("到"))
        filters.addWidget(self.end_edit)
        filters.addWidget(self.geo_edit)
        filters.addWidget(self.ip_edit)
        filters.addWidget(self.result_combo)
        filters.addWidget(self.btn_query)
        filters.addStretch(1)
        layout.addLayout(filters)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_export = QPushButton("导出 CSV")
        self.btn_delete = QPushButton("删除选中")
        self.btn_delete.setObjectName("danger")
        self.btn_refresh = QPushButton("刷新")
        for btn in (self.btn_export, self.btn_delete, self.btn_refresh):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        toolbar.addWidget(self.summary)
        layout.addLayout(toolbar)
        self.btn_export.clicked.connect(self._export)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_refresh.clicked.connect(self.refresh_table)

        self.table = QTableWidget(0, 14)
        self.table.setHorizontalHeaderLabels([
            "结束时间", "文件 / 软件", "大小", "代理节点", "出口 IP", "归属地",
            "测试设备", "安装状态", "平均速度", "结果", "校验", "开始时间", "要求地区", "保存路径",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        for index in range(14):
            self.table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 150)
        self.table.setColumnWidth(1, 180)
        self.table.setColumnWidth(2, 84)
        self.table.setColumnWidth(3, 150)
        self.table.setColumnWidth(4, 112)
        self.table.setColumnWidth(5, 190)
        self.table.setColumnWidth(6, 140)
        self.table.setColumnWidth(7, 80)
        self.table.setColumnWidth(8, 86)
        self.table.setColumnWidth(9, 64)
        self.table.setColumnWidth(10, 128)
        self.table.setColumnWidth(11, 138)
        self.table.setColumnWidth(12, 84)
        self.table.setColumnWidth(13, 180)
        layout.addWidget(self.table, 1)

        self.bridge.historyUpdated.connect(self._mark_dirty)
        self._dirty = False
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._refresh_if_dirty)
        self._timer.start()

        self.refresh_table()

    def _mark_dirty(self) -> None:
        self._dirty = True

    def _refresh_if_dirty(self) -> None:
        if self._dirty and self.isVisible():
            self._dirty = False
            self.refresh_table()

    def refresh_table(self) -> None:
        start = self.start_edit.date().toString("yyyy-MM-dd")
        end = self.end_edit.date().toString("yyyy-MM-dd")
        rows = self.repo.list_history(
            start=start, end=end,
            geo=self.geo_edit.text().strip() or None,
            exit_ip=self.ip_edit.text().strip() or None,
            result=self.result_combo.currentData(),
            limit=2000,
        )
        self._rows = rows
        self.table.setRowCount(len(rows))
        success = 0
        total_size = 0
        for row, record in enumerate(rows):
            if record.get("result") == "成功":
                success += 1
            total_size += int(record.get("file_size") or 0)
            result_color = {"成功": "#4ADE80", "失败": "#F87171"}.get(record.get("result"), "#8892A4")
            self.table.setItem(row, 0, make_item(record.get("end_time") or "-"))
            self.table.setItem(row, 1, make_item(
                record.get("filename") or "-", tooltip=record.get("url")))
            self.table.setItem(row, 2, make_item(format_bytes(record.get("file_size") or 0)))
            self.table.setItem(row, 3, make_item(record.get("proxy_label") or "-"))
            self.table.setItem(row, 4, make_item(record.get("exit_ip") or "-"))
            self.table.setItem(row, 5, make_item(record.get("geo_summary") or "-"))
            self.table.setItem(row, 6, make_item(record.get("device_name") or "未绑定"))
            install_labels = {
                "none": "未安装", "installing": "安装中", "installed": "已安装",
                "failed": "安装失败", "uninstalled": "已卸载",
            }
            self.table.setItem(row, 7, make_item(
                install_labels.get(record.get("install_state") or "none", "未安装")))
            self.table.setItem(row, 8, make_item(format_speed(record.get("avg_speed_bps"))))
            self.table.setItem(row, 9, make_item(record.get("result") or "-", color=result_color))
            self.table.setItem(row, 10, make_item(
                (record.get("verify_result") or "-")[:60],
                tooltip=record.get("verify_result")))
            self.table.setItem(row, 11, make_item(record.get("start_time") or "-"))
            self.table.setItem(row, 12, make_item(record.get("req_region") or "不限"))
            self.table.setItem(row, 13, make_item(
                record.get("save_path") or "-", tooltip=record.get("save_path")))
        self.summary.setText(
            f"共 {len(rows)} 条记录 · 成功 {success} 条 · 合计 {format_bytes(total_size)}"
        )

    def _selected_ids(self) -> list[int]:
        model = self.table.selectionModel()
        if not model:
            return []
        ids = []
        for index in model.selectedRows():
            if index.row() < len(self._rows):
                ids.append(int(self._rows[index.row()]["id"]))
        return ids

    def _delete_selected(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        if QMessageBox.question(self, "删除记录", f"确定删除 {len(ids)} 条历史记录？") != QMessageBox.Yes:
            return
        self.repo.delete_history(ids)
        self.refresh_table()

    def _export(self) -> None:
        if not self._rows:
            QMessageBox.information(self, "没有记录", "当前筛选条件下没有可导出的记录。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出下载记录", f"download_history_{now_iso().replace(':', '').replace(' ', '_')}.csv",
            "CSV 文件 (*.csv)",
        )
        if not path:
            return
        try:
            from app.utils.export import export_history_csv

            count = export_history_csv(self._rows, path)
        except OSError as exc:
            QMessageBox.critical(self, "导出失败", str(exc))
            return
        QMessageBox.information(self, "导出完成", f"已导出 {count} 条记录到：\n{path}")

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_table()

