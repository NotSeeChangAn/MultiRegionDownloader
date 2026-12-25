"""内置浏览器页：标签页、地址栏、出口信息，以及真实 Chromium 窗口的跟随嵌入。"""
from __future__ import annotations

import logging

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from app.services import Services
from app.ui.widgets import Card, PageHeader, RegionPicker, bold

logger = logging.getLogger(__name__)


class BrowserPage(QWidget):
    def __init__(self, services: Services, bridge, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.bridge = bridge
        self.manager = services.browser
        self._tabs: dict[int, str] = {}       # tab index → session_id
        self._current: str | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 14, 18, 14)
        layout.setSpacing(8)
        layout.addWidget(PageHeader(
            "桌面浏览器（辅助）",
            "手机端网页操作请在「模拟器操作台」里的 Android 浏览器完成；本页仅用于桌面侧代理链路验证。"
            "每个标签页 = 独立进程 + 独立网关 + 独立代理租约；每打开一个新网址就换一个出口 IP，"
            "同一页面的所有资源共用该出口，代理不可用时直接阻断、绝不直连。",
        ))

        # ---------------- 工具栏 ----------------
        bar = QHBoxLayout()
        bar.setSpacing(6)
        self.btn_back = QPushButton("←")
        self.btn_forward = QPushButton("→")
        self.btn_reload = QPushButton("刷新")
        self.btn_stop = QPushButton("停止")
        for btn in (self.btn_back, self.btn_forward, self.btn_reload, self.btn_stop):
            btn.setFixedHeight(30)
            bar.addWidget(btn)

        self.address = QLineEdit()
        self.address.setPlaceholderText("输入网址后回车（https:// 可省略）")
        self.address.setMinimumHeight(30)
        bar.addWidget(self.address, 1)

        self.region = RegionPicker(with_labels=False)
        self.region.setFixedWidth(300)
        bar.addWidget(self.region)

        self.btn_new = QPushButton("新建标签")
        self.btn_new.setObjectName("primary")
        self.btn_new.setFixedHeight(30)
        bar.addWidget(self.btn_new)
        self.btn_close = QPushButton("关闭标签")
        self.btn_close.setFixedHeight(30)
        bar.addWidget(self.btn_close)
        layout.addLayout(bar)

        self.tabbar = QTabBar()
        self.tabbar.setExpanding(False)
        self.tabbar.setTabsClosable(True)
        self.tabbar.setMovable(True)
        layout.addWidget(self.tabbar)

        # ---------------- 视口 ----------------
        self.viewport = QFrame()
        self.viewport.setObjectName("browserViewport")
        self.viewport.setMinimumHeight(320)
        vp_layout = QVBoxLayout(self.viewport)
        vp_layout.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel(
            "点击「新建标签」开始浏览。\n\n"
            "浏览器进程会以独立窗口渲染真实网页，并自动贴合到这个区域；\n"
            "如果嵌入失败，会自动降级为独立窗口（不影响代理与出口验证）。"
        )
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setObjectName("muted")
        vp_layout.addWidget(self.hint)
        layout.addWidget(self.viewport, 1)

        # ---------------- 状态条 ----------------
        status_box = Card(padding=10)
        row = QHBoxLayout()
        row.setSpacing(14)
        self.lab_state = QLabel("状态：未启动")
        self.lab_exit = QLabel("出口：-")
        self.lab_lease = QLabel("租约：-")
        self.lab_gateway = QLabel("网关：-")
        for lab in (self.lab_state, self.lab_exit, self.lab_lease, self.lab_gateway):
            lab.setTextFormat(Qt.RichText)
            row.addWidget(lab)
        row.addStretch(1)
        self.lab_note = QLabel("")
        self.lab_note.setObjectName("muted")
        row.addWidget(self.lab_note)
        status_box.body.addLayout(row)
        layout.addWidget(status_box)

        # ---------------- 信号 ----------------
        self.btn_new.clicked.connect(lambda: self.new_tab(self.address.text().strip() or "about:blank"))
        self.btn_close.clicked.connect(self.close_current)
        self.address.returnPressed.connect(self.navigate_current)
        self.btn_back.clicked.connect(lambda: self._call("back"))
        self.btn_forward.clicked.connect(lambda: self._call("forward"))
        self.btn_reload.clicked.connect(lambda: self._call("reload"))
        self.btn_stop.clicked.connect(lambda: self._call("stop"))
        self.tabbar.currentChanged.connect(self._on_tab_changed)
        self.tabbar.tabCloseRequested.connect(lambda index: self.close_tab(index))

        self.manager.sessionCreated.connect(self._on_session_created)
        self.manager.sessionClosed.connect(self._on_session_closed)

        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(350)
        self._sync_timer.timeout.connect(self._sync_geometry)
        self._sync_timer.start()

    # ------------------------------------------------------------ 标签
    def new_tab(self, url: str = "about:blank") -> None:
        query = self.region.query()
        if not self.isVisible():
            self.lab_note.setText("正在启动浏览器进程…")
        session = self.manager.create(url, query)
        if session is None:
            return
        index = self.tabbar.addTab("新标签页")
        self._tabs[index] = session.session_id
        self.tabbar.setCurrentIndex(index)
        self._current = session.session_id
        self.hint.hide()

    def _session(self, index: int | None = None):
        if index is None:
            index = self.tabbar.currentIndex()
        session_id = self._tabs.get(index)
        return self.manager.get(session_id) if session_id else None

    def close_current(self) -> None:
        self.close_tab(self.tabbar.currentIndex())

    def close_tab(self, index: int) -> None:
        session_id = self._tabs.get(index)
        if session_id:
            self.manager.close(session_id)
        self.tabbar.removeTab(index)
        self._tabs = {i if i < index else i - 1: sid for i, sid in self._tabs.items() if i != index}
        if self.tabbar.count() == 0:
            self._current = None
            self.hint.show()
            self.lab_state.setText("状态：未启动")
        else:
            self.tabbar.setCurrentIndex(max(0, index - 1))

    def _on_tab_changed(self, index: int) -> None:
        session = self._session(index)
        for sid in set(self._tabs.values()):
            other = self.manager.get(sid)
            if other is None:
                continue
            if session is not None and sid == session.session_id:
                self._show_session(other)
            else:
                other.hide()
        self._current = session.session_id if session else None
        if session:
            self.address.setText(session.url or "")
            self._refresh_status(session)

    # ------------------------------------------------------------ 导航
    def navigate_current(self) -> None:
        url = self.address.text().strip()
        if not url:
            return
        session = self._session()
        if session is None:
            self.new_tab(url)
            return
        session.query = self.region.query()
        session.navigate(url)

    def _call(self, method: str) -> None:
        session = self._session()
        if session:
            getattr(session, method)()

    # ------------------------------------------------------------ 事件
    def _on_session_created(self, session_id: str) -> None:
        session = self.manager.get(session_id)
        if session is None:
            return
        session.titleChanged.connect(self._on_title)
        session.urlChanged.connect(self._on_url)
        session.stateChanged.connect(self._on_state)
        session.exitChanged.connect(self._on_exit)
        session.crashed.connect(self._on_crashed)

    def _on_session_closed(self, session_id: str, reason: str) -> None:
        for index, sid in list(self._tabs.items()):
            if sid == session_id:
                self.close_tab(index)
                break
        self.lab_note.setText(f"会话已关闭：{reason}")

    def _on_title(self, session_id: str, title: str) -> None:
        for index, sid in self._tabs.items():
            if sid == session_id:
                self.tabbar.setTabText(index, (title or "新标签页")[:18])
                break

    def _on_url(self, session_id: str, url: str) -> None:
        if session_id == self._current:
            self.address.setText(url)

    def _on_state(self, session_id: str, state: str, detail: str) -> None:
        if session_id != self._current:
            return
        self.lab_state.setText(f"状态：{_STATE_TEXT.get(state, state)}")
        self.lab_note.setText(detail or "")
        if state in ("blocked", "failed", "crashed"):
            self.lab_state.setText(f"<span style='color:#ff6b6b'>状态：{_STATE_TEXT.get(state, state)}</span>")
        session = self.manager.get(session_id)
        if session:
            self._refresh_status(session)

    def _on_exit(self, session_id: str, detail: str) -> None:
        if session_id != self._current:
            return
        parts = [p.strip() for p in detail.split("·")]
        ip = parts[0] if parts else "-"
        self.lab_exit.setText(f"<b>出口：{ip}</b>")
        session = self.manager.get(session_id)
        if session:
            self._refresh_status(session)

    def _on_crashed(self, session_id: str, reason: str) -> None:
        self.lab_note.setText(f"浏览器异常：{reason}；请关闭该标签后重新打开")

    def _refresh_status(self, session) -> None:
        info = session.info()
        lease = info.get("lease") or {}
        self.lab_lease.setText(f"租约：{lease.get('id') or '-'}")
        self.lab_gateway.setText(f"网关：127.0.0.1:{info.get('port')} · 第 {info.get('generation')} 代")

    # ------------------------------------------------------------ 窗口跟随
    def _show_session(self, session) -> None:
        rect = self.viewport.rect()
        top_left = self.viewport.mapToGlobal(rect.topLeft())
        owner = int(self.window().winId()) if self.window() else 0
        session.place(top_left.x(), top_left.y(), max(320, rect.width()), max(240, rect.height()),
                      owner, show=True)

    def _sync_geometry(self) -> None:
        if not self.isVisible():
            return
        session = self._session()
        if session is None or session.hwnd == 0:
            return
        rect = self.viewport.rect()
        top_left = self.viewport.mapToGlobal(rect.topLeft())
        owner = int(self.window().winId()) if self.window() else 0
        if not self.repo.get_bool("browser_embed", True):
            return
        session.place(top_left.x(), top_left.y(), max(320, rect.width()),
                      max(240, rect.height()), owner, show=True)

    # ------------------------------------------------------------ 页面可见性
    def showEvent(self, event):  # noqa: N802
        super().showEvent(event)
        session = self._session()
        if session:
            QTimer.singleShot(120, lambda: self._show_session(session))

    def hideEvent(self, event):  # noqa: N802
        super().hideEvent(event)
        for sid in set(self._tabs.values()):
            session = self.manager.get(sid)
            if session:
                session.hide()

    def closeEvent(self, event):  # noqa: N802
        try:
            self.manager.close_all()
        except Exception:
            logger.exception("关闭浏览器标签失败")
        super().closeEvent(event)


_STATE_TEXT = {
    "starting": "启动中",
    "connected": "已连接",
    "leasing": "申请租约",
    "verifying": "验证出口",
    "running": "浏览中",
    "blocked": "已阻断",
    "failed": "启动失败",
    "crashed": "已崩溃",
    "stopped": "已停止",
}
