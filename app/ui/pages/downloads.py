"""下载管理页：任务列表、进度、暂停/继续/取消/重下、任务日志。"""
from __future__ import annotations

import logging
import os
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.config import STATE_LABELS, TASK_COMPLETED, TASK_FAILED, TASK_PAUSED, TASK_PENDING, TASK_RUNNING
from app.services import Services
from app.ui.dialogs.task_dialog import TaskDialog
from app.ui.widgets import PageHeader, make_item
from app.utils.helpers import format_bytes, format_eta, format_percent, format_speed

logger = logging.getLogger(__name__)


class DownloadsPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.downloads = services.downloads
        self.bridge = bridge
        self._rows: dict[int, int] = {}
        self._logs: dict[int, list[tuple[str, str]]] = {}
        self._current_task_id: int | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader(
            "下载管理",
            "每个任务独立绑定代理节点；下载前验证真实出口 IP，验证不通过会暂停而不是直连。",
        ))

        # ---------------- 工具栏 ----------------
        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.btn_new = QPushButton("新建任务")
        self.btn_new.setObjectName("primary")
        self.btn_batch = QPushButton("批量下载")
        self.btn_start = QPushButton("开始 / 继续")
        self.btn_pause = QPushButton("暂停")
        self.btn_cancel = QPushButton("取消")
        self.btn_retry = QPushButton("重新下载")
        self.btn_delete = QPushButton("删除")
        self.btn_delete.setObjectName("danger")
        self.btn_open = QPushButton("打开文件位置")
        for btn in (self.btn_new, self.btn_batch, self.btn_start, self.btn_pause,
                    self.btn_cancel, self.btn_retry, self.btn_delete, self.btn_open):
            toolbar.addWidget(btn)
        toolbar.addStretch(1)
        self.summary = QLabel("")
        self.summary.setObjectName("muted")
        toolbar.addWidget(self.summary)
        layout.addLayout(toolbar)

        self.btn_new.clicked.connect(self.new_task)
        self.btn_batch.clicked.connect(self.batch_task)
        self.btn_start.clicked.connect(self._start_selected)
        self.btn_pause.clicked.connect(self._pause_selected)
        self.btn_cancel.clicked.connect(self._cancel_selected)
        self.btn_retry.clicked.connect(self._retry_selected)
        self.btn_delete.clicked.connect(self._delete_selected)
        self.btn_open.clicked.connect(self._open_location)

        # ---------------- 任务表 ----------------
        self.table = QTableWidget(0, 13)
        self.table.setHorizontalHeaderLabels([
            "ID", "文件名", "大小", "进度", "速度", "剩余时间", "状态",
            "代理节点", "出口 IP / 归属地", "测试设备", "安装状态", "保存目录", "说明",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        for index in range(13):
            self.table.horizontalHeader().setSectionResizeMode(index, QHeaderView.Interactive)
        self.table.setColumnWidth(0, 50)
        self.table.setColumnWidth(1, 180)
        self.table.setColumnWidth(2, 88)
        self.table.setColumnWidth(3, 140)
        self.table.setColumnWidth(4, 82)
        self.table.setColumnWidth(5, 76)
        self.table.setColumnWidth(6, 82)
        self.table.setColumnWidth(7, 140)
        self.table.setColumnWidth(8, 160)
        self.table.setColumnWidth(9, 150)
        self.table.setColumnWidth(10, 82)
        self.table.setColumnWidth(11, 170)
        self.table.setColumnWidth(12, 170)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.table)

        detail = QWidget()
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(0, 6, 0, 0)
        detail_layout.setSpacing(4)
        self.detail_label = QLabel("选中任务后显示详细状态与运行日志")
        self.detail_label.setObjectName("muted")
        self.detail_label.setWordWrap(True)
        detail_layout.addWidget(self.detail_label)
        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(1000)
        self.log_view.setPlaceholderText("任务运行日志（代理验证、分段、重试、校验等）会显示在这里…")
        detail_layout.addWidget(self.log_view, 1)
        splitter.addWidget(detail)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(1200)
        self.timer.timeout.connect(lambda: self.refresh_table())
        self.timer.start()

        self.bridge.taskProgress.connect(self._on_progress)
        self.bridge.taskState.connect(self._on_state)
        self.bridge.taskLog.connect(self._on_log)
        self.bridge.taskUpdated.connect(lambda _payload: self.refresh_table())

        self.refresh_table()

    # ------------------------------------------------------------ 刷新
    def refresh_table(self) -> None:
        tasks = self.repo.list_tasks()
        ids = [t["id"] for t in tasks]
        if set(ids) != set(self._rows.keys()):
            self._rebuild(tasks)
        else:
            for task in tasks:
                self._update_row(task)
        speed = self.downloads.total_speed()
        self.summary.setText(
            f"共 {len(tasks)} 个任务 · 活动 {self.downloads.active_count()} · "
            f"队列 {self.downloads.queued_count()} · 总速度 {format_speed(speed) if speed else '-'}"
        )

    def _rebuild(self, tasks: list[dict]) -> None:
        selected = self._selected_task_ids()
        self.table.setRowCount(len(tasks))
        self._rows = {}
        for row, task in enumerate(tasks):
            self._rows[task["id"]] = row
            self.table.setItem(row, 0, make_item(str(task["id"])))
            self.table.setItem(row, 1, make_item(task["filename"], tooltip=task["url"]))
            self.table.setItem(row, 2, make_item("-"))
            self.table.setItem(row, 3, make_item(""))
            progress = QProgressBar()
            progress.setRange(0, 100)
            progress.setValue(0)
            progress.setTextVisible(True)
            progress.setFormat("0.0%")
            self.table.setCellWidget(row, 3, progress)
            self.table.setItem(row, 4, make_item("-"))
            self.table.setItem(row, 5, make_item("-"))
            self.table.setItem(row, 6, make_item(STATE_LABELS.get(task["state"], task["state"])))
            self.table.setItem(row, 7, make_item("-"))
            self.table.setItem(row, 8, make_item("-"))
            self.table.setItem(row, 9, make_item("-"))
            self.table.setItem(row, 10, make_item("-"))
            self.table.setItem(row, 11, make_item(task.get("save_dir") or "-", tooltip=task.get("save_dir")))
            self.table.setItem(row, 12, make_item(""))
            self._update_row(task)
        for row in range(self.table.rowCount()):
            task_id = self._task_id_at_row(row)
            if task_id in selected:
                self.table.selectRow(row)
                break

    def _update_row(self, task: dict) -> None:
        row = self._rows.get(task["id"])
        if row is None:
            return
        total = int(task.get("total_bytes") or 0)
        done = int(task.get("downloaded_bytes") or 0)
        state = task.get("state")
        speed = float(task.get("speed_bps") or 0)

        size_text = format_bytes(total) if total else "-"
        if total and done:
            size_text = f"{format_bytes(done)} / {format_bytes(total)}"
        self.table.item(row, 2).setText(size_text)

        progress: QProgressBar = self.table.cellWidget(row, 3)
        if progress:
            if total > 0:
                progress.setRange(0, 1000)
                progress.setValue(int(min(1000, done * 1000 / total)))
                progress.setFormat(format_percent(done, total))
            else:
                progress.setRange(0, 0 if state == TASK_RUNNING else 100)
                progress.setValue(0)
                progress.setFormat("等待信息" if state == TASK_RUNNING else "0%")
        self.table.item(row, 4).setText(format_speed(speed) if speed else "-")
        self.table.item(row, 5).setText(format_eta(total - done if total else None, speed) if speed else "-")

        label = STATE_LABELS.get(state, state)
        color = {
            TASK_COMPLETED: "#4ADE80",
            TASK_RUNNING: "#60A5FA",
            TASK_FAILED: "#F87171",
            TASK_PAUSED: "#FBBF24",
            TASK_PENDING: "#A78BFA",
        }.get(state, "#8892A4")
        self.table.item(row, 6).setText(label)
        self.table.item(row, 6).setForeground(self._color(color))

        node_label = "-"
        node_id = task.get("proxy_node_id")
        if node_id:
            node = self.repo.get_node(node_id)
            node_label = node.name if node else f"节点 #{node_id}（已删除）"
        self.table.item(row, 7).setText(node_label)

        exit_text = "-"
        if task.get("exit_ip"):
            exit_text = f"{task['exit_ip']} · {task.get('geo_summary') or '未知'}"
        self.table.item(row, 8).setText(exit_text)

        device = self.repo.get_device(task.get("device_id")) if task.get("device_id") else None
        self.table.item(row, 9).setText(device["name"] if device else "未绑定")

        install_labels = {
            "none": "未安装", "installing": "安装中", "installed": "已安装",
            "failed": "安装失败", "uninstalled": "已卸载",
        }
        self.table.item(row, 10).setText(install_labels.get(task.get("install_state") or "none", "未安装"))

        error = task.get("error") or ""
        self.table.item(row, 12).setText(error)
        self.table.item(row, 12).setToolTip(error)

        if task["id"] == self._current_task_id:
            self._refresh_detail(task)

    @staticmethod
    def _color(name: str):
        from PySide6.QtGui import QColor

        return QColor(name)

    def _refresh_detail(self, task: dict) -> None:
        node = self.repo.get_node(task.get("proxy_node_id")) if task.get("proxy_node_id") else None
        device = self.repo.get_device(task.get("device_id")) if task.get("device_id") else None
        parts = [
            f"任务 #{task['id']} · {task['filename']}",
            f"代理：{node.display_url() if node else '未绑定'}",
            f"出口 IP：{task.get('exit_ip') or '未检测'}",
            f"地区：{task.get('geo_summary') or '未知'}",
            f"要求：{self._req_region(task)}",
            f"测试设备：{device['name'] if device else '未绑定'}",
            f"安装：{task.get('install_state') or 'none'}",
            f"状态：{STATE_LABELS.get(task['state'], task['state'])}",
        ]
        if task.get("error"):
            parts.append(f"说明：{task['error']}")
        self.detail_label.setText("　|　".join(parts))

    @staticmethod
    def _req_region(task: dict) -> str:
        parts = [p for p in (task.get("req_country"), task.get("req_province"),
                             task.get("req_city"), task.get("req_district")) if p]
        return " / ".join(parts) if parts else "不限"

    # ------------------------------------------------------------ 事件
    def _on_progress(self, payload: dict) -> None:
        task_id = payload.get("task_id")
        row = self._rows.get(task_id)
        if row is None:
            return
        total = int(payload.get("total_bytes") or 0)
        done = int(payload.get("downloaded_bytes") or 0)
        speed = float(payload.get("speed_bps") or 0)
        if total > 0:
            self.table.item(row, 2).setText(f"{format_bytes(done)} / {format_bytes(total)}")
        progress: QProgressBar = self.table.cellWidget(row, 3)
        if progress and total > 0:
            progress.setRange(0, 1000)
            progress.setValue(int(min(1000, done * 1000 / total)))
            progress.setFormat(format_percent(done, total))
        self.table.item(row, 4).setText(format_speed(speed) if speed else "-")
        if total and speed > 0:
            self.table.item(row, 5).setText(format_eta(total - done, speed))

    def _on_state(self, payload: dict) -> None:
        task_id = payload.get("task_id")
        state = payload.get("state")
        if state == TASK_FAILED and task_id in self._selected_task_ids():
            QMessageBox.warning(
                self, "任务失败",
                f"任务 #{task_id} 失败：{payload.get('error') or '请查看任务日志'}"
            )
        self.refresh_table()

    def _on_log(self, payload: dict) -> None:
        task_id = payload.get("task_id")
        level = payload.get("level", "info")
        message = payload.get("message", "")
        buffer = self._logs.setdefault(task_id, [])
        buffer.append((level, message))
        if len(buffer) > 300:
            del buffer[:100]
        if task_id == self._current_task_id:
            self._append_log(level, message)

    def _append_log(self, level: str, message: str) -> None:
        color = {"error": "#F87171", "warning": "#FBBF24", "success": "#4ADE80"}.get(level, "#9FB0C6")
        self.log_view.appendHtml(f'<span style="color:{color}">{message}</span>')

    def _on_selection_changed(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            self._current_task_id = None
            self.detail_label.setText("选中任务后显示详细状态与运行日志")
            self.log_view.clear()
            return
        self._current_task_id = ids[0]
        task = self.repo.get_task(self._current_task_id)
        if task:
            self._refresh_detail(task)
        self.log_view.clear()
        for level, message in self._logs.get(self._current_task_id, []):
            self._append_log(level, message)

    # ------------------------------------------------------------ 操作
    def _task_id_at_row(self, row: int) -> int | None:
        item = self.table.item(row, 0)
        try:
            return int(item.text())
        except (AttributeError, ValueError):
            return None

    def _selected_task_ids(self) -> list[int]:
        ids: list[int] = []
        for index in self.table.selectionModel().selectedRows() if self.table.selectionModel() else []:
            task_id = self._task_id_at_row(index.row())
            if task_id is not None:
                ids.append(task_id)
        return ids

    def new_task(self) -> None:
        dialog = TaskDialog(self.repo, self)
        if dialog.exec() != dialog.Accepted:
            return
        self._create_tasks(dialog.task_data, dialog.start_now)

    def batch_task(self) -> None:
        dialog = TaskDialog(self.repo, self, batch=True)
        if dialog.exec() != dialog.Accepted:
            return
        self._create_tasks(dialog.task_data, dialog.start_now)

    def _create_tasks(self, data_list: list[dict], start_now: bool) -> None:
        if not data_list:
            return
        created: list[int] = []
        for data in data_list:
            try:
                task_id = self.repo.create_task(data)
                if data.get("device_id"):
                    self.services.installs.ensure_session(task_id, data["device_id"])
                created.append(task_id)
            except Exception as exc:
                logger.exception("创建任务失败")
                QMessageBox.critical(self, "创建任务失败", str(exc))
        if start_now:
            for task_id in created:
                self.services.downloads.start_task(task_id)
        if len(created) > 1:
            QMessageBox.information(self, "已创建任务", f"已创建 {len(created)} 个下载任务，各自绑定独立代理。")
        self.refresh_table()

    def _start_selected(self) -> None:
        for task_id in self._selected_task_ids():
            self.services.downloads.start_task(task_id)
        self.refresh_table()

    def _pause_selected(self) -> None:
        for task_id in self._selected_task_ids():
            self.services.downloads.pause_task(task_id)
        self.refresh_table()

    def _cancel_selected(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            return
        if QMessageBox.question(self, "取消下载", f"确定取消 {len(ids)} 个任务？临时文件会被删除。") \
                != QMessageBox.Yes:
            return
        for task_id in ids:
            self.services.downloads.cancel_task(task_id)
        self.refresh_table()

    def _retry_selected(self) -> None:
        for task_id in self._selected_task_ids():
            self.services.downloads.retry_task(task_id)
        self.refresh_table()

    def _delete_selected(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            return
        if QMessageBox.question(self, "删除任务", f"确定删除 {len(ids)} 个任务记录？已下载完成的文件不会被删除。") \
                != QMessageBox.Yes:
            return
        for task_id in ids:
            self.services.downloads.delete_task(task_id)
        self.refresh_table()

    def _open_location(self) -> None:
        ids = self._selected_task_ids()
        if not ids:
            return
        task = self.repo.get_task(ids[0])
        if not task:
            return
        history = self.repo.history_for_task(task["id"])
        path = history.get("save_path") if history else None
        target = Path(path) if path and Path(path).exists() else Path(task["save_dir"])
        if not target.exists():
            QMessageBox.information(self, "路径不存在", f"路径不存在：{target}")
            return
        os.startfile(str(target))  # noqa: S606 - 仅打开资源管理器/文件，不执行下载内容

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_table()
