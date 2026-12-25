"""网络验证页：把每台模拟器的出口证据汇总到一张表。

原则：表格里的"通过"只代表**设备内实测**证据成立：
- 设备内走代理能取到出口 IP，且与租约记录一致；
- 设备内不走代理无法连通（netlock 锁定生效）；
- IPv6 规则与 DNS 阻断状态一并展示，未知就写未知。
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (
    QFileDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app.ui.widgets import PageHeader, make_item

logger = logging.getLogger(__name__)


class _Relay(QObject):
    done = Signal(object)
    text = Signal(str)


class NetVerifyPage(QWidget):
    def __init__(self, services, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self._busy = False
        self._relay = _Relay()
        self._relay.done.connect(self._on_done)
        self._relay.text.connect(self._append)
        self._build()
        self.refresh()

    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader(
            "网络验证",
            "设备内实测取证：代理出口是否等于租约、直连是否被阻断、DNS/IPv6 是否有绕过"))

        bar = QHBoxLayout()
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        self.verify_btn = QPushButton("验证全部运行中设备")
        self.verify_btn.clicked.connect(self.verify_all)
        self.export_btn = QPushButton("导出报告…")
        self.export_btn.clicked.connect(self.export)
        for btn in (self.refresh_btn, self.verify_btn, self.export_btn):
            bar.addWidget(btn)
        bar.addStretch(1)
        self.hint = QLabel("")
        self.hint.setObjectName("brandSub")
        bar.addWidget(self.hint)
        layout.addLayout(bar)

        self.table = QTableWidget(0, 10)
        self.table.setHorizontalHeaderLabels([
            "设备", "状态", "网络模式", "锁定", "租约出口", "设备内出口",
            "直连阻断", "DNS", "判定", "最近验证",
        ])
        self.table.verticalHeader().setVisible(False)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.table, 3)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        layout.addWidget(self.log, 2)

    # ------------------------------------------------------------ 数据
    def _manager(self):
        return self.services.virtual_devices

    def refresh(self) -> None:
        mgr = self._manager()
        if mgr is None:
            self.hint.setText("虚拟设备管理器不可用")
            return
        try:
            rows = mgr.devices()
        except Exception as exc:  # noqa: BLE001
            self.hint.setText(f"读取设备失败：{exc}")
            return
        self.table.setRowCount(0)
        for row in rows:
            try:
                status = mgr.network_status(row["id"])
            except Exception:  # noqa: BLE001
                status = {}
            probe = status.get("last_probe") or {}
            index = self.table.rowCount()
            self.table.insertRow(index)
            values = [
                f"#{row['id']} {row['name']}",
                row.get("state_text") or row.get("state") or "-",
                status.get("net_mode") or "-",
                "已锁定" if status.get("net_locked") else "未锁定",
                (self.repo.get_lease(status["lease_id"]) or {}).get("exit_ip", "-")
                if status.get("lease_id") else "-",
                probe.get("proxy_ip") or "未取到",
                _tri(probe.get("direct_blocked")),
                "已阻断" if probe.get("dns_blocked") else ("未确认" if probe.get("dns_blocked") is None else "未阻断"),
                status.get("verdict_text") or "-",
                status.get("checked_at") or "-",
            ]
            for col, value in enumerate(values):
                self.table.setItem(index, col, make_item(str(value)))
        running = sum(1 for r in rows if r.get("state") == "RUNNING")
        self.hint.setText(f"设备 {len(rows)} 台 · 运行中 {running} 台")

    def verify_all(self) -> None:
        if self._busy:
            QMessageBox.information(self, "请稍候", "验证还在进行中")
            return
        mgr = self._manager()
        if mgr is None:
            return
        devices = [r for r in mgr.devices() if r.get("state") == "RUNNING"]
        if not devices:
            QMessageBox.information(self, "没有运行中的设备", "请先在「模拟器管理」启动设备")
            return
        self._busy = True

        def job() -> None:
            results = []
            for row in devices:
                self._relay.text.emit(f"验证 #{row['id']} {row['name']} …")
                try:
                    status = mgr.verify_network(row["id"], record=True)
                    results.append({"device": row["name"], "status": status})
                    self._relay.text.emit(f"  → {status.get('verdict_text')}")
                except Exception as exc:  # noqa: BLE001
                    results.append({"device": row["name"], "error": str(exc)})
                    self._relay.text.emit(f"  → 失败：{exc}")
            self._relay.done.emit(results)

        threading.Thread(target=job, daemon=True).start()

    def _on_done(self, results) -> None:
        self._busy = False
        self.refresh()
        ok = sum(1 for r in results if (r.get("status") or {}).get("probe", {}).get("verdict") == "ok")
        self._append(f"验证完成：{len(results)} 台，其中 {ok} 台通过（代理出口=租约且直连被阻断）")

    def _append(self, text: str) -> None:
        self.log.appendPlainText(str(text))

    # ------------------------------------------------------------ 导出
    def export(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "导出网络验证报告",
                                              str(Path.home() / "network_verify.json"),
                                              "JSON (*.json);;Markdown (*.md)")
        if not path:
            return
        mgr = self._manager()
        data = []
        for row in mgr.devices() if mgr else []:
            try:
                data.append({"device": row, "network": mgr.network_status(row["id"])})
            except Exception as exc:  # noqa: BLE001
                data.append({"device": row, "error": str(exc)})
        try:
            if path.lower().endswith(".md"):
                lines = ["# 网络验证报告", ""]
                for item in data:
                    dev = item["device"]
                    net = item.get("network") or {}
                    probe = net.get("last_probe") or {}
                    lines += [
                        f"## #{dev['id']} {dev['name']}",
                        f"- 状态：{dev.get('state')}",
                        f"- 网络模式：{net.get('net_mode')} / 锁定：{'是' if net.get('net_locked') else '否'}",
                        f"- 租约：{net.get('lease_id') or '-'}",
                        f"- 设备内代理出口：{probe.get('proxy_ip') or '未取到'}",
                        f"- 直连阻断：{_tri(probe.get('direct_blocked'))}",
                        f"- 判定：{net.get('verdict_text') or '-'}",
                        "",
                    ]
                Path(path).write_text("\n".join(lines), encoding="utf-8")
            else:
                Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            QMessageBox.information(self, "已导出", path)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))


def _tri(value) -> str:
    if value is True:
        return "是"
    if value is False:
        return "否（有直连风险）"
    return "未验证"
