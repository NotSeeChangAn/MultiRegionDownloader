"""自动获取代理页：来源配置、立即采集、定时采集、日志。"""
from __future__ import annotations

import logging
import threading

from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import PROTOCOL_LABELS
from app.services import Services
from app.ui.dialogs.source_dialog import SourceDialog
from app.ui.widgets import LogView, PageHeader, make_item

logger = logging.getLogger(__name__)


class CollectorPage(QWidget):
    collectFinished = Signal()

    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self._running = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(PageHeader(
            "自动获取代理",
            "从公开代理列表采集候选节点，逐个实测出口 IP 与真实归属地；来源自带的国家标签不会被采用。",
        ))

        # ---------------- 来源表 ----------------
        src_box = QGroupBox("代理来源")
        src_layout = QVBoxLayout(src_box)
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_add = QPushButton("添加来源")
        self.btn_edit = QPushButton("编辑")
        self.btn_delete = QPushButton("删除")
        self.btn_delete.setObjectName("danger")
        self.btn_toggle = QPushButton("启用 / 停用")
        self.btn_fetch = QPushButton("立即采集")
        self.btn_fetch.setObjectName("primary")
        self.btn_stop = QPushButton("停止")
        self.btn_stop.setEnabled(False)
        for btn in (self.btn_add, self.btn_edit, self.btn_delete, self.btn_toggle,
                    self.btn_fetch, self.btn_stop):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        src_layout.addLayout(toolbar)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["ID", "名称", "列表地址", "协议", "启用", "上次采集", "上次结果"]
        )
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 46)
        self.table.setColumnWidth(1, 180)
        self.table.setColumnWidth(3, 90)
        self.table.setColumnWidth(4, 60)
        self.table.setColumnWidth(5, 150)
        self.table.setColumnWidth(6, 160)
        self.table.setMinimumHeight(180)
        src_layout.addWidget(self.table)
        layout.addWidget(src_box)

        self.btn_add.clicked.connect(self._add_source)
        self.btn_edit.clicked.connect(self._edit_source)
        self.btn_delete.clicked.connect(self._delete_source)
        self.btn_toggle.clicked.connect(self._toggle_source)
        self.btn_fetch.clicked.connect(self._start_collect)
        self.btn_stop.clicked.connect(self._stop_collect)

        # ---------------- 采集参数 ----------------
        opts = QGroupBox("采集参数")
        opts_layout = QHBoxLayout(opts)
        self.max_spin = QSpinBox()
        self.max_spin.setRange(1, 500)
        self.max_spin.setValue(self.repo.get_int("collector_max_candidates", 80))
        self.max_spin.setSuffix(" 个 / 次")
        self.test_check = QCheckBox("采集后自动检测出口 IP")
        self.test_check.setChecked(self.repo.get_bool("collector_test_after_fetch", True))
        self.auto_check = QCheckBox("启用定时采集")
        self.auto_check.setChecked(self.repo.get_bool("auto_collect_enabled", False))
        self.interval_spin = QSpinBox()
        self.interval_spin.setRange(5, 1440)
        self.interval_spin.setValue(self.repo.get_int("proxy_auto_update_minutes", 60))
        self.interval_spin.setSuffix(" 分钟")
        for widget in (QLabel("每次最多新增"), self.max_spin, self.test_check,
                       self.auto_check, self.interval_spin):
            opts_layout.addWidget(widget)
        opts_layout.addStretch(1)
        layout.addWidget(opts)

        for widget in (self.max_spin,):
            widget.valueChanged.connect(self._save_options)
        self.test_check.stateChanged.connect(self._save_options)
        self.auto_check.stateChanged.connect(self._save_options)
        self.interval_spin.valueChanged.connect(self._save_options)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)

        log_box = QGroupBox("采集日志")
        log_layout = QVBoxLayout(log_box)
        self.log_view = LogView()
        log_layout.addWidget(self.log_view)
        layout.addWidget(log_box, 1)

        self.bridge.collectorMessage.connect(self._on_message)
        self.collectFinished.connect(self._on_collect_finished)

        self.auto_timer = QTimer(self)
        self.auto_timer.setInterval(max(1, self.repo.get_int("proxy_auto_update_minutes", 60)) * 60 * 1000)
        self.auto_timer.timeout.connect(self._auto_collect)
        self._reset_auto_timer()

        self.refresh_sources()

    # ------------------------------------------------------------ 来源
    def refresh_sources(self) -> None:
        sources = self.repo.list_sources()
        self.table.setRowCount(len(sources))
        for row, source in enumerate(sources):
            self.table.setItem(row, 0, make_item(str(source["id"])))
            self.table.setItem(row, 1, make_item(source["name"]))
            self.table.setItem(row, 2, make_item(source["url"], tooltip=source["url"]))
            hint = source.get("protocol_hint") or "mixed"
            self.table.setItem(row, 3, make_item(
                "自动识别" if hint == "mixed" else PROTOCOL_LABELS.get(hint, hint)))
            self.table.setItem(row, 4, make_item(
                "是" if source["enabled"] else "否",
                color="#4ADE80" if source["enabled"] else "#8892A4"))
            self.table.setItem(row, 5, make_item(source.get("last_fetch_at") or "-"))
            self.table.setItem(row, 6, make_item(source.get("last_status") or "-"))

    def _selected_source(self) -> dict | None:
        model = self.table.selectionModel()
        indexes = model.selectedRows() if model else []
        if not indexes:
            return None
        row = indexes[0].row()
        source_id = self.table.item(row, 0)
        try:
            return next(s for s in self.repo.list_sources() if s["id"] == int(source_id.text()))
        except (StopIteration, AttributeError, ValueError):
            return None

    def _add_source(self) -> None:
        dialog = SourceDialog(parent=self)
        if dialog.exec() != dialog.Accepted or not dialog.data:
            return
        try:
            self.repo.add_source(
                dialog.data["name"], dialog.data["url"],
                dialog.data["protocol_hint"], bool(dialog.data["enabled"]),
            )
        except Exception as exc:
            QMessageBox.warning(self, "添加失败", str(exc))
            return
        self.refresh_sources()

    def _edit_source(self) -> None:
        source = self._selected_source()
        if not source:
            return
        dialog = SourceDialog(source, self)
        if dialog.exec() != dialog.Accepted or not dialog.data:
            return
        self.repo.update_source(
            source["id"], name=dialog.data["name"], url=dialog.data["url"],
            protocol_hint=dialog.data["protocol_hint"], enabled=dialog.data["enabled"],
        )
        self.refresh_sources()

    def _delete_source(self) -> None:
        source = self._selected_source()
        if not source:
            return
        if QMessageBox.question(self, "删除来源", f"确定删除来源「{source['name']}」？") != QMessageBox.Yes:
            return
        self.repo.delete_source(source["id"])
        self.refresh_sources()

    def _toggle_source(self) -> None:
        source = self._selected_source()
        if not source:
            return
        self.repo.update_source(source["id"], enabled=0 if source["enabled"] else 1)
        self.refresh_sources()

    # ------------------------------------------------------------ 采集
    def _save_options(self) -> None:
        self.repo.set_settings({
            "collector_max_candidates": self.max_spin.value(),
            "collector_test_after_fetch": "1" if self.test_check.isChecked() else "0",
            "auto_collect_enabled": "1" if self.auto_check.isChecked() else "0",
            "proxy_auto_update_minutes": self.interval_spin.value(),
        })
        self._reset_auto_timer()

    def _reset_auto_timer(self) -> None:
        minutes = max(1, self.repo.get_int("proxy_auto_update_minutes", 60))
        self.auto_timer.start(minutes * 60 * 1000)

    def _auto_collect(self) -> None:
        if self.repo.get_bool("auto_collect_enabled", False) and not self._running:
            self.log_view.append_line("定时采集触发", "info")
            self._start_collect()

    def _start_collect(self) -> None:
        if self._running:
            QMessageBox.information(self, "采集中", "当前已有采集任务在运行。")
            return
        if not any(s["enabled"] for s in self.repo.list_sources()):
            QMessageBox.information(self, "没有启用的来源", "请先添加并启用至少一个代理来源。")
            return
        self._running = True
        self.btn_fetch.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.progress.setVisible(True)
        self.log_view.append_line("开始采集公开代理列表……", "info")
        self.services.collector.stop()
        threading.Thread(target=self._collect_worker, name="ui-collect", daemon=True).start()

    def _collect_worker(self) -> None:
        try:
            stats = self.services.collector.collect()
            self._last_stats = stats
        except Exception:
            logger.exception("采集失败")
            self._last_stats = None
        finally:
            self._running = False
            self.collectFinished.emit()

    def _on_collect_finished(self) -> None:
        self.btn_fetch.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.progress.setVisible(False)
        self.refresh_sources()
        stats = getattr(self, "_last_stats", None)
        if stats:
            self.log_view.append_line(
                f"采集完成：新增 {stats['added']}，可用 {stats['ok']}，失败 {stats['failed']}", "success"
            )
            self.repo.log_operation(
                "proxy_collect", "自动采集",
                f"新增 {stats['added']}，可用 {stats['ok']}，失败 {stats['failed']}",
            )
        else:
            self.log_view.append_line("采集失败或已中断，请查看日志", "error")

    def _stop_collect(self) -> None:
        self.services.collector.stop()
        self.services.tester.stop()
        self.btn_stop.setEnabled(False)
        self.log_view.append_line("正在停止采集……", "warning")

    def _on_message(self, payload: dict) -> None:
        level = payload.get("level", "info")
        message = payload.get("message")
        if message:
            self.log_view.append_line(message, level)
        if payload.get("done"):
            self.refresh_sources()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_sources()
