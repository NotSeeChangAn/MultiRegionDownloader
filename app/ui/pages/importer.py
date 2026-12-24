"""手动导入代理页：支持多种文本格式，预览校验后写入数据库。"""
from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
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
from PySide6.QtCore import Qt

from app.config import PROTOCOLS, PROTOCOL_LABELS
from app.proxy.model import ProxyNode
from app.proxy.parser import ProxyParseError, parse_line, parse_many
from app.services import Services
from app.ui.widgets import PageHeader, make_item
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class _ImportTestBridge(QObject):
    progress = Signal(int, int)
    done = Signal(object)


class ImportPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self._parsed = []
        self._testing = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(10)
        layout.addWidget(PageHeader(
            "手动导入代理",
            "支持 IP:端口、IP:端口:用户名:密码、user:pass@IP:端口、http(s)/socks5:// 标准代理 URL。"
            "导入后必须实测出口 IP 才能知道真实归属地。",
        ))

        top = QHBoxLayout()
        top.setSpacing(8)
        self.protocol_combo = QComboBox()
        self.protocol_combo.addItem("无协议前缀时按 HTTP 解析", "http")
        self.protocol_combo.addItem("无协议前缀时按 HTTPS 解析", "https")
        self.protocol_combo.addItem("无协议前缀时按 SOCKS5 解析", "socks5")
        self.test_check = QCheckBox("导入后立即检测（实测出口 IP 与归属地）")
        self.test_check.setChecked(True)
        self.btn_file = QPushButton("从文件导入…")
        self.btn_preview = QPushButton("解析预览")
        self.btn_import = QPushButton("开始导入")
        self.btn_import.setObjectName("primary")
        self.btn_clear = QPushButton("清空")
        top.addWidget(self.protocol_combo)
        top.addWidget(self.test_check)
        top.addStretch(1)
        for btn in (self.btn_file, self.btn_preview, self.btn_import, self.btn_clear):
            top.addWidget(btn)
        layout.addLayout(top)

        splitter = QSplitter(Qt.Horizontal)

        editor_box = QWidget()
        editor_layout = QVBoxLayout(editor_box)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.addWidget(QLabel("粘贴代理列表（每行一条）"))
        self.editor = QPlainTextEdit()
        self.editor.setObjectName("logView")
        self.editor.setPlaceholderText(
            "1.2.3.4:8080\n1.2.3.5:1080:用户名:密码\nsocks5://用户名:密码@1.2.3.6:1080\n"
            "1.2.3.7:8080|CN"
        )
        editor_layout.addWidget(self.editor, 1)
        splitter.addWidget(editor_box)

        preview_box = QWidget()
        preview_layout = QVBoxLayout(preview_box)
        preview_layout.setContentsMargins(0, 0, 0, 0)
        self.preview_label = QLabel("解析结果预览")
        preview_layout.addWidget(self.preview_label)
        self.preview_table = QTableWidget(0, 3)
        self.preview_table.setHorizontalHeaderLabels(["行号", "内容", "解析结果"])
        self.preview_table.verticalHeader().setVisible(False)
        self.preview_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.preview_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.preview_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        preview_layout.addWidget(self.preview_table, 1)
        splitter.addWidget(preview_box)
        splitter.setSizes([520, 520])
        layout.addWidget(splitter, 1)

        self.progress = QProgressBar()
        self.progress.setVisible(False)
        self.progress.setRange(0, 0)
        self.progress.setFormat("正在检测导入节点…")
        layout.addWidget(self.progress)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)

        self.btn_file.clicked.connect(self._load_file)
        self.btn_preview.clicked.connect(self._preview)
        self.btn_import.clicked.connect(self._do_import)
        self.btn_clear.clicked.connect(self._clear)

    # ------------------------------------------------------------ 解析
    def _preview(self) -> None:
        lines = self.editor.toPlainText().splitlines()
        default_protocol = self.protocol_combo.currentData()
        valid, errors = parse_many(lines, default_protocol)
        self._parsed = valid

        rows: list[tuple[str, str, str, bool]] = []
        seen: set[tuple[str, int, str]] = set()
        for index, line in enumerate(lines, start=1):
            raw = line.strip()
            if not raw or raw.startswith("#"):
                continue
            try:
                parsed = parse_line(raw, default_protocol)
            except ProxyParseError as exc:
                rows.append((str(index), raw[:110], f"无效：{exc}", False))
                continue
            if parsed.key() in seen:
                rows.append((str(index), raw[:110], "重复，已自动去重", False))
                continue
            seen.add(parsed.key())
            rows.append((
                str(index), raw[:110],
                f"有效：{parsed.protocol}://{parsed.host}:{parsed.port}", True,
            ))

        self.preview_table.setRowCount(len(rows))
        for row, (index, content, result, ok) in enumerate(rows):
            self.preview_table.setItem(row, 0, make_item(index))
            self.preview_table.setItem(row, 1, make_item(content, tooltip=content))
            self.preview_table.setItem(row, 2, make_item(
                result, color="#4ADE80" if ok else "#F87171"))
        self.preview_label.setText(
            f"解析结果：有效 {len(valid)} 条，格式错误 {len(errors)} 条，重复已自动去重"
        )
        self.status_label.setText("")

    def _do_import(self) -> None:
        if self._testing:
            QMessageBox.information(self, "检测中", "正在检测上一批节点，请稍候。")
            return
        if not self._parsed:
            self._preview()
        if not self._parsed:
            QMessageBox.information(self, "没有可导入的代理", "请先粘贴代理列表并确认解析结果。")
            return

        added: list[ProxyNode] = []
        skipped = 0
        ts = now_iso()
        for item in self._parsed:
            if self.repo.find_node_by_endpoint(item.host, item.port, item.protocol):
                skipped += 1
                continue
            node = ProxyNode(
                name=f"手动 {item.host}:{item.port}",
                host=item.host, port=item.port, protocol=item.protocol,
                username=item.username, password=item.password,
                is_manual=1, created_at=ts, updated_at=ts,
            )
            try:
                node.id = self.repo.add_node(node)
            except Exception:
                skipped += 1
                continue
            added.append(node)

        self.status_label.setText(
            f"导入完成：新增 {len(added)} 个，重复跳过 {skipped} 个"
            + ("，正在检测出口 IP…" if self.test_check.isChecked() and added else "")
        )
        self.repo.log_operation("proxy_import", f"{len(added)} 个节点", f"重复跳过 {skipped}")
        self.editor.clear()
        self._parsed = []
        self.preview_table.setRowCount(0)
        self.preview_label.setText("解析结果预览")

        if self.test_check.isChecked() and added:
            self._start_test(added)
        else:
            QMessageBox.information(
                self, "导入完成",
                f"已导入 {len(added)} 个节点，重复跳过 {skipped} 个。\n"
                "节点状态为「未检测」，可到「IP 节点管理」批量检测。",
            )

    def _start_test(self, nodes: list[ProxyNode]) -> None:
        self._testing = True
        self.btn_import.setEnabled(False)
        self.progress.setVisible(True)
        self.progress.setRange(0, len(nodes))
        self.progress.setValue(0)

        bridge = _ImportTestBridge(self)
        bridge.progress.connect(self._on_test_progress)
        bridge.done.connect(self._on_test_done)
        self._test_bridge = bridge

        def on_progress(done: int, total: int, node, result) -> None:
            bridge.progress.emit(done, total)

        def runner() -> None:
            try:
                stats = self.services.tester.test_many(
                    nodes, concurrency=self.repo.get_int("proxy_test_concurrency", 16),
                    progress=on_progress,
                )
            except Exception:
                logger.exception("导入节点检测失败")
                stats = None
            bridge.done.emit(stats)

        threading.Thread(target=runner, name="import-test", daemon=True).start()

    def _on_test_progress(self, done: int, total: int) -> None:
        self.progress.setMaximum(total)
        self.progress.setValue(done)
        self.progress.setFormat(f"检测中 {done}/{total}")

    def _on_test_done(self, stats) -> None:
        self._testing = False
        self.btn_import.setEnabled(True)
        self.progress.setVisible(False)
        if stats:
            self.status_label.setText(
                f"检测完成：可用 {stats.ok} 个，失败 {stats.failed} 个，"
                f"其中疑似透明代理 {stats.transparent} 个。"
            )
        else:
            self.status_label.setText("检测未完成，请到「IP 节点管理」重新检测。")

    # ------------------------------------------------------------ 文件
    def _load_file(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择代理列表文件", "", "文本文件 (*.txt *.csv *.list);;所有文件 (*)"
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding="utf-8-sig", errors="replace")
        except OSError as exc:
            QMessageBox.critical(self, "读取失败", str(exc))
            return
        self.editor.setPlainText(content)
        self._preview()

    def _clear(self) -> None:
        self.editor.clear()
        self.preview_table.setRowCount(0)
        self.preview_label.setText("解析结果预览")
        self.status_label.setText("")
        self._parsed = []

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
