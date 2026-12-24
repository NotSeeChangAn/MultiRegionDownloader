"""数据统计页：下载/安装/启动/地区/设备/出口统计，独立用户口径与授权接口状态。"""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFileDialog,
    QGridLayout,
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

from app.config import EXPORT_DIR
from app.services import Services
from app.ui.async_task import AsyncRunner
from app.ui.widgets import Card, PageHeader, StatCard, make_item
from app.utils.export import export_stats_csv
from app.utils.helpers import format_speed, now_iso

METRIC_NOTE = (
    "口径说明：下载请求 = 下载历史条数；下载文件数 = 按保存路径去重；"
    "安装事件 = 安装记录条数；测试设备 = 实际登记的 Windows/Android 设备；"
    "独立测试环境 = 任务+设备+出口的绑定会话。"
    "不同 IP、不同设备都不等于不同自然人；未接入开发者授权后台接口时，本软件不给出也未验证第三方独立用户数。"
)


class StatsPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.runner = AsyncRunner(self)
        self.runner.succeeded.connect(self._on_sync_done)
        self.runner.failed.connect(self._on_sync_failed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 18, 24, 18)
        layout.setSpacing(12)
        layout.addWidget(PageHeader("数据统计", METRIC_NOTE))

        cards = QGridLayout()
        cards.setSpacing(10)
        self.card_req = StatCard("下载请求", "0")
        self.card_ok = StatCard("下载成功", "0")
        self.card_fail = StatCard("下载失败", "0")
        self.card_speed = StatCard("平均下载速度", "-")
        self.card_install = StatCard("安装成功", "0")
        self.card_launch = StatCard("启动成功", "0")
        self.card_devices = StatCard("测试设备", "0")
        self.card_sessions = StatCard("独立测试环境", "0")
        for i, card in enumerate((self.card_req, self.card_ok, self.card_fail, self.card_speed,
                                  self.card_install, self.card_launch, self.card_devices, self.card_sessions)):
            cards.addWidget(card, i // 4, i % 4)
        layout.addLayout(cards)

        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(self._table_card("地区分布", ["地区", "下载次数"]), 1)
        row.addWidget(self._table_card("出口 IP 分布", ["出口 IP", "下载次数"]), 1)
        row.addWidget(self._table_card("设备安装分布", ["设备", "安装次数"]), 1)
        layout.addLayout(row, 1)

        user_card = Card()
        user_title = QLabel("第三方独立用户（需开发者授权接口）")
        user_title.setObjectName("sectionTitle")
        user_card.body.addWidget(user_title)
        self.user_status = QLabel("")
        self.user_status.setObjectName("muted")
        self.user_status.setWordWrap(True)
        user_card.body.addWidget(self.user_status)

        form = QHBoxLayout()
        form.addWidget(QLabel("接口地址"))
        self.api_url = QLineEdit()
        self.api_url.setPlaceholderText("https://…（开发者后台授权的统计接口，留空表示未接入）")
        form.addWidget(self.api_url, 2)
        form.addWidget(QLabel("令牌"))
        self.api_token = QLineEdit()
        self.api_token.setEchoMode(QLineEdit.Password)
        self.api_token.setPlaceholderText("Bearer Token")
        form.addWidget(self.api_token, 1)
        self.btn_save = QPushButton("保存配置")
        self.btn_save.clicked.connect(self._save_api)
        self.btn_sync = QPushButton("同步")
        self.btn_sync.clicked.connect(self._sync_api)
        form.addWidget(self.btn_save)
        form.addWidget(self.btn_sync)
        user_card.body.addLayout(form)
        self.sync_detail = QLabel("")
        self.sync_detail.setObjectName("muted")
        self.sync_detail.setWordWrap(True)
        user_card.body.addWidget(self.sync_detail)
        layout.addWidget(user_card)

        bottom = QHBoxLayout()
        self.btn_export = QPushButton("导出统计 CSV")
        self.btn_export.clicked.connect(self._export)
        self.btn_refresh = QPushButton("刷新")
        self.btn_refresh.clicked.connect(self.refresh)
        bottom.addWidget(self.btn_export)
        bottom.addWidget(self.btn_refresh)
        bottom.addStretch(1)
        layout.addLayout(bottom)

        self._load_api()
        self.refresh()

    # ------------------------------------------------------------ UI 构造
    def _table_card(self, title: str, headers: list[str]) -> Card:
        card = Card()
        label = QLabel(title)
        label.setObjectName("sectionTitle")
        card.body.addWidget(label)
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().setVisible(False)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setAlternatingRowColors(True)
        for i in range(len(headers)):
            table.horizontalHeader().setSectionResizeMode(i, QHeaderView.Stretch)
        card.body.addWidget(table, 1)
        if not hasattr(self, "_tables"):
            self._tables: dict[str, QTableWidget] = {}
        self._tables[title] = table
        return card

    # ------------------------------------------------------------ 刷新
    def refresh(self) -> None:
        s = self.repo.statistics_summary()
        d, i = s["downloads"], s["installs"]
        self.card_req.set_value(str(d["total"]))
        self.card_req.set_hint(f"下载文件数 {self._distinct_files()}（按保存路径去重）")
        self.card_ok.set_value(str(d["completed"]))
        self.card_fail.set_value(str(d["failed"]))
        self.card_speed.set_value(format_speed(d["avg_speed"]) if d["avg_speed"] else "-")
        self.card_install.set_value(str(i["ok"]))
        self.card_install.set_hint(f"失败 {i['failed']} · 共 {i['total']} 次安装事件")
        self.card_launch.set_value(str(i["launched"]))
        self.card_launch.set_hint(f"启动失败 {i['launch_failed']} · 已卸载 {i['uninstalled']}")
        self.card_devices.set_value(str(s["devices"]["windows"] + s["devices"]["android"]))
        self.card_devices.set_hint(f"Windows {s['devices']['windows']} · Android {s['devices']['android']}")
        self.card_sessions.set_value(str(s["sessions"]["total"]))
        self.card_sessions.set_hint(f"已安装 {s['sessions']['installed']} 个会话")

        self._fill("地区分布", [(x["region"], x["cnt"]) for x in s["by_region"]])
        self._fill("出口 IP 分布", [(x["exit_ip"], x["cnt"]) for x in s["by_exit"]])
        self._fill("设备安装分布", [(x["device"], x["cnt"]) for x in s["by_device"]])

        users = self.repo.get_setting("stats_api_independent_users")
        if users:
            self.user_status.setText(
                f"授权接口返回的独立用户数：{users}（同步时间 "
                f"{self.repo.get_setting('stats_api_last_sync') or '未知'}）。"
                "该数字来自开发者后台，不是本软件推算的。"
            )
        else:
            self.user_status.setText(
                "未接入开发者授权接口，因此没有、也不会给出「第三方独立用户数」。"
                "不同出口 IP 与不同设备只能说明测试环境不同，不能当作不同自然人。"
            )
        self.sync_detail.setText(self.repo.get_setting("stats_api_last_result") or "")

    def _distinct_files(self) -> int:
        return len({h.get("save_path") for h in self.repo.list_history(limit=100000) if h.get("save_path")})

    def _fill(self, title: str, rows: list[tuple]) -> None:
        table = self._tables[title]
        table.setRowCount(len(rows))
        for index, (name, count) in enumerate(rows):
            table.setItem(index, 0, make_item(str(name)))
            table.setItem(index, 1, make_item(str(count)))

    # ------------------------------------------------------------ 授权接口
    def _load_api(self) -> None:
        self.api_url.setText(self.repo.get_setting("stats_api_url"))
        self.api_token.setText(self.repo.get_setting("stats_api_token"))
        note = self.repo.get_setting("stats_api_note")
        if note:
            self.sync_detail.setText(note)

    def _save_api(self) -> None:
        self.repo.set_setting("stats_api_url", self.api_url.text().strip())
        self.repo.set_setting("stats_api_token", self.api_token.text().strip())
        self.repo.log_operation("stats_api_config", self.api_url.text().strip(), "保存授权接口配置")
        QMessageBox.information(self, "已保存", "授权接口配置已保存（令牌保存在本地数据库，不进日志）。")

    def _sync_api(self) -> None:
        url = self.api_url.text().strip()
        if not url:
            QMessageBox.information(
                self, "未接入", "没有配置授权接口，无法验证第三方独立用户数量。\n"
                "本软件不会用下载次数或设备数推算独立用户。"
            )
            return
        if not url.lower().startswith(("http://", "https://")):
            QMessageBox.warning(self, "地址无效", "接口地址必须是 http(s) URL。")
            return
        if self.runner.busy:
            return
        token = self.api_token.text().strip()
        self.btn_sync.setEnabled(False)
        self.sync_detail.setText("正在请求授权接口…")

        def task():
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            with httpx.Client(timeout=15, follow_redirects=False, trust_env=False) as client:
                response = client.get(url, headers=headers)
            response.raise_for_status()
            return response.json()

        self.runner.start(task)

    def _on_sync_done(self, payload) -> None:
        self.btn_sync.setEnabled(True)
        if not isinstance(payload, dict):
            self._on_sync_failed("接口返回不是 JSON 对象")
            return
        users = None
        for key in ("independent_users", "users", "independentUsers", "count"):
            if key in payload:
                users = payload[key]
                break
        if users is None:
            self._on_sync_failed("接口返回中没有 independent_users/users/count 字段")
            return
        ts = now_iso()
        self.repo.set_setting("stats_api_independent_users", str(users))
        self.repo.set_setting("stats_api_last_sync", ts)
        self.repo.set_setting("stats_api_last_result", f"同步成功：{json.dumps(payload, ensure_ascii=False)[:300]}")
        self.repo.log_operation("stats_api_sync", self.api_url.text().strip(), f"独立用户 {users}")
        self.sync_detail.setText(f"同步成功（{ts}），接口返回的独立用户数：{users}")
        self.refresh()

    def _on_sync_failed(self, message: str) -> None:
        self.btn_sync.setEnabled(True)
        self.repo.set_setting("stats_api_last_result", f"同步失败：{message}")
        self.sync_detail.setText(f"同步失败：{message}")
        QMessageBox.warning(self, "同步失败", message)

    # ------------------------------------------------------------ 导出
    def _export(self) -> None:
        EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        default = str(Path(EXPORT_DIR) / f"statistics_{now_iso().replace(':', '').replace(' ', '_')}.csv")
        path, _ = QFileDialog.getSaveFileName(self, "导出统计 CSV", default, "CSV 文件 (*.csv)")
        if not path:
            return
        try:
            count = export_stats_csv(self.repo, path)
        except OSError as exc:
            QMessageBox.warning(self, "导出失败", str(exc))
            return
        self.repo.log_operation("stats_export", path, f"{count} 行")
        QMessageBox.information(self, "导出完成", f"已导出统计数据（{count} 行）到：{path}")

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh()
