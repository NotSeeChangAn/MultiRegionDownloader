"""模拟器操作台：真正在 Android 里操作，Windows 端只做控制与观察。

设计边界（P0）
- 这里不模拟网页、不伪造手机界面：画面来自真实设备 ``adb exec-out screencap``，
  点击/滑动/按键/文字都通过 ``adb shell input`` 注入到模拟器内部。
- 设备联网走 EXE 的租约网关：每台设备一个独立租约、一个独立网关端口，
  设备内 ``iptables`` 白名单锁定非代理流量（见 app/android/netlock.py）。
- 右侧网络面板展示的是"设备内取证"结果（走代理的出口 IP + 不走代理是否被阻断），
  不是"界面上显示了一个代理 IP 就算成功"。
"""
from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap  # noqa: F401
from PySide6.QtWidgets import (
    QComboBox, QFileDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox,
    QPlainTextEdit, QPushButton, QSplitter, QTabWidget, QTextEdit, QVBoxLayout, QWidget,
)

from app.android.manager import DeviceError, VirtualDeviceManager
from app.ui.pages.virtual_phones import DeviceScreen
from app.ui.widgets import Card, PageHeader, bold, small_font

logger = logging.getLogger(__name__)


class _Relay(QObject):
    done = Signal(object)
    text = Signal(str)
    frame = Signal(object)


class EmulatorOpsPage(QWidget):
    """一台设备一个操作窗口：屏幕 + 输入 + 网络状态 + 事件日志。"""

    def __init__(self, services, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.current_id: int | None = None
        self._busy = False
        self._frame_busy = False
        self._relay = _Relay()
        self._relay.done.connect(self._on_done)
        self._relay.text.connect(self._on_text)
        self._relay.frame.connect(self._on_frame)
        self._build()
        self._timer = QTimer(self)
        self._timer.setInterval(900)
        self._timer.timeout.connect(self._refresh_screen)
        self._status_timer = QTimer(self)
        self._status_timer.setInterval(4000)
        self._status_timer.timeout.connect(self.refresh_status)
        self._status_timer.start()
        self.refresh_devices()

    # ------------------------------------------------------------ 构建
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader("模拟器操作台",
                                    "所有手机操作都在 Android 内部完成 · Windows 端只管代理、设备与取证"))

        top = QHBoxLayout()
        top.addWidget(QLabel("设备"))
        self.device_box = QComboBox()
        self.device_box.setMinimumWidth(240)
        self.device_box.currentIndexChanged.connect(self._on_select)
        top.addWidget(self.device_box)
        self.state_label = QLabel("未选择设备")
        self.state_label.setObjectName("brandSub")
        top.addWidget(self.state_label, 1)
        self.start_btn = QPushButton("启动")
        self.start_btn.clicked.connect(lambda: self._device_job("start"))
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(lambda: self._device_job("stop"))
        self.reboot_btn = QPushButton("重启")
        self.reboot_btn.clicked.connect(lambda: self._device_job("reboot"))
        refresh_btn = QPushButton("刷新")
        refresh_btn.clicked.connect(self.refresh_devices)
        for btn in (self.start_btn, self.stop_btn, self.reboot_btn, refresh_btn):
            top.addWidget(btn)
        layout.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.screen = DeviceScreen()
        self.screen.tapped.connect(self._tap)
        self.screen.swiped.connect(self._swipe)
        left_layout.addWidget(self.screen, 1)

        ops1 = QHBoxLayout()
        for text, key in (("Home", "KEYCODE_HOME"), ("返回", "KEYCODE_BACK"),
                          ("任务", "KEYCODE_APP_SWITCH"), ("旋屏", "KEYCODE_ROTATE")):
            btn = QPushButton(text)
            if key == "KEYCODE_ROTATE":
                btn.clicked.connect(self._rotate)
            else:
                btn.clicked.connect(lambda _=False, k=key: self._key(k))
            ops1.addWidget(btn)
        self.text_btn = QPushButton("输入文字…")
        self.text_btn.clicked.connect(self._input_text)
        ops1.addWidget(self.text_btn)
        left_layout.addLayout(ops1)

        ops2 = QHBoxLayout()
        self.apk_btn = QPushButton("安装 APK…")
        self.apk_btn.clicked.connect(self._install_apk)
        self.uninstall_btn = QPushButton("卸载 App…")
        self.uninstall_btn.clicked.connect(self._uninstall)
        self.shot_btn = QPushButton("截图")
        self.shot_btn.clicked.connect(self._screenshot)
        self.push_btn = QPushButton("传文件…")
        self.push_btn.clicked.connect(self._push_file)
        self.pull_btn = QPushButton("取文件…")
        self.pull_btn.clicked.connect(self._pull_file)
        for btn in (self.apk_btn, self.uninstall_btn, self.shot_btn, self.push_btn, self.pull_btn):
            ops2.addWidget(btn)
        left_layout.addLayout(ops2)
        split.addWidget(left)

        # 右侧：网络与日志
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)

        net_card = Card()
        title = QLabel("网络与出口")
        title.setStyleSheet("font-weight:600;")
        net_card.body.addWidget(title)
        self.net_summary = QLabel("设备未运行")
        self.net_summary.setWordWrap(True)
        net_card.body.addWidget(self.net_summary)
        net_btns = QHBoxLayout()
        self.rotate_btn = QPushButton("更换代理出口")
        self.rotate_btn.clicked.connect(self._rotate_proxy)
        self.verify_btn = QPushButton("立即验证")
        self.verify_btn.clicked.connect(self._verify_net)
        self.block_btn = QPushButton("立即断网")
        self.block_btn.setStyleSheet("color:#c0392b;")
        self.block_btn.clicked.connect(self._block)
        self.resume_btn = QPushButton("恢复联网")
        self.resume_btn.clicked.connect(self._resume)
        for btn in (self.rotate_btn, self.verify_btn, self.block_btn, self.resume_btn):
            net_btns.addWidget(btn)
        net_card.body.addLayout(net_btns)
        right_layout.addWidget(net_card)

        tabs = QTabWidget()
        self.events = QPlainTextEdit()
        self.events.setReadOnly(True)
        self.events.setMaximumBlockCount(400)
        tabs.addTab(self.events, "网络事件")
        self.probe = QTextEdit()
        self.probe.setReadOnly(True)
        tabs.addTab(self.probe, "取证明细")
        self.audit = QPlainTextEdit()
        self.audit.setReadOnly(True)
        self.audit.setMaximumBlockCount(400)
        tabs.addTab(self.audit, "网关审计")
        right_layout.addWidget(tabs, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        layout.addWidget(split, 1)

    # ------------------------------------------------------------ 设备列表
    def _manager(self) -> VirtualDeviceManager:
        if self.services.virtual_devices is None:
            raise DeviceError("虚拟设备管理器不可用")
        return self.services.virtual_devices

    def refresh_devices(self) -> None:
        try:
            rows = self._manager().devices()
        except Exception as exc:  # noqa: BLE001
            self.state_label.setText(f"读取设备失败：{exc}")
            return
        selected = self.current_id
        self.device_box.blockSignals(True)
        self.device_box.clear()
        for row in rows:
            self.device_box.addItem(f"#{row['id']} {row['name']} · {row.get('state_text')}", row["id"])
        self.device_box.blockSignals(False)
        if not rows:
            self.current_id = None
            self.state_label.setText("还没有设备，请到「模拟器管理」创建")
            self.screen.clear_frame("没有设备")
            return
        index = 0
        if selected:
            for i in range(self.device_box.count()):
                if self.device_box.itemData(i) == selected:
                    index = i
                    break
        self.device_box.setCurrentIndex(index)
        self._on_select(index)

    def _on_select(self, _index: int) -> None:
        device_id = self.device_box.currentData()
        self.current_id = int(device_id) if device_id else None
        if not self.current_id:
            return
        try:
            row = self._manager().device(self.current_id)
        except Exception:  # noqa: BLE001
            return
        self.state_label.setText(f"状态：{row.get('state')} · 序列号：{row.get('serial') or '-'}"
                                 f" · 网关：{row.get('gateway_port') or '-'}")
        running = row.get("state") == "RUNNING"
        self._timer.start() if running else self._timer.stop()
        if not running:
            self.screen.clear_frame("设备未运行，点击「启动」")
        self.refresh_status()
        self._load_events()

    def _load_events(self) -> None:
        if not self.current_id:
            return
        try:
            events = self.repo.list_net_events(self.current_id, limit=100)
        except Exception:  # noqa: BLE001
            events = []
        lines = [f"{e['ts']}  [{e['event']}] {e['verdict'] or '-'}  {e['detail'] or ''}" for e in events]
        self.events.setPlainText("\n".join(lines) or "暂无网络事件")
        try:
            audit = self.repo.list_audit(owner_type="android", owner_id=str(self.current_id), limit=100)
        except Exception:  # noqa: BLE001
            audit = []
        self.audit.setPlainText("\n".join(
            f"{a['ts']}  {a['host']}:{a['port']}  allowed={a['allowed']}  {a['reason'] or ''}"
            for a in audit) or "暂无网关审计记录（设备有流量后才会出现）")

    # ------------------------------------------------------------ 状态
    def refresh_status(self) -> None:
        if not self.current_id:
            return
        try:
            status = self._manager().network_status(self.current_id)
        except Exception as exc:  # noqa: BLE001
            self.net_summary.setText(f"读取状态失败：{exc}")
            return
        probe = status.get("last_probe") or {}
        mode = status.get("net_mode") or "-"
        locked = "已锁定" if status.get("net_locked") else "未锁定"
        lines = [
            f"**模式**：{mode}（{locked}）  **判定**：{status.get('verdict_text') or '未验证'}",
            f"**租约**：{status.get('lease_id') or '-'}  **网关端口**：{status.get('gateway_port') or '-'}"
            f"  **系统代理**：{status.get('http_proxy_url') or '-'}",
        ]
        if probe:
            lines.append(
                f"**设备内代理出口**：{probe.get('proxy_ip') or '未取到'}  "
                f"**直连阻断**：{'是' if probe.get('direct_blocked') else ('否（有直连风险）' if probe.get('direct_blocked') is False else '未验证')}  "
                f"**DNS**：{'已阻断' if probe.get('dns_blocked') else '未确认'}"
            )
            if probe.get("direct_detail"):
                lines.append(f"直连探测：{probe['direct_detail']}")
        gw = status.get("gateway") or {}
        if gw:
            lines.append(f"网关连接：活动 {gw.get('active')} · 拒绝 {gw.get('denied')} · 失败 {gw.get('failed')}"
                         f" · 上行 {gw.get('bytes_up')} B · 下行 {gw.get('bytes_down')} B"
                         + (f" · **已阻断：{gw.get('suspended')}**" if gw.get("suspended") else ""))
        self.net_summary.setText("\n".join(lines))
        if probe:
            self.probe.setPlainText(str(probe))

    # ------------------------------------------------------------ 后台任务
    def _run_bg(self, func, done=None, text_cb=None) -> None:
        if self._busy:
            QMessageBox.information(self, "请稍候", "上一个操作还在进行中")
            return
        self._busy = True
        self._done = done
        self._text = text_cb

        def wrapper() -> None:
            try:
                result = func(lambda msg: self._relay.text.emit(str(msg)))
                self._relay.done.emit({"ok": True, "result": result})
            except Exception as exc:  # noqa: BLE001
                logger.exception("操作台任务失败")
                self._relay.done.emit({"ok": False, "error": str(exc)})

        threading.Thread(target=wrapper, daemon=True).start()

    def _on_text(self, msg: str) -> None:
        self.events.appendPlainText(msg)

    def _on_done(self, payload: dict) -> None:
        self._busy = False
        if not payload.get("ok"):
            QMessageBox.warning(self, "操作失败", payload.get("error", "未知错误"))
        elif self._done:
            try:
                self._done(payload.get("result"))
            except Exception:  # noqa: BLE001
                logger.exception("回调失败")
        self.refresh_devices()

    def _device_job(self, action: str) -> None:
        if not self.current_id:
            return
        device_id = self.current_id
        mgr = self._manager()
        if action == "start":
            self._run_bg(lambda report: mgr.start(device_id, progress=report),
                         done=lambda _r: self._on_select(self.device_box.currentIndex()))
        elif action == "stop":
            self._run_bg(lambda _report: mgr.stop(device_id))
        elif action == "reboot":
            self._run_bg(lambda report: mgr.reboot(device_id, progress=report))

    # ------------------------------------------------------------ 屏幕与输入
    def _refresh_screen(self) -> None:
        if not self.current_id or self._frame_busy:
            return
        try:
            row = self._manager().device(self.current_id)
        except Exception:  # noqa: BLE001
            return
        if row.get("state") != "RUNNING":
            self._timer.stop()
            return
        device_id = self.current_id
        self._frame_busy = True

        def grab() -> None:
            try:
                data = self._manager().screenshot(device_id)
                serial = self._manager().serial_of(device_id)
                w, h = self._manager().adb.screen_size(serial)
                self._relay.frame.emit((data, w, h))
            except Exception as exc:  # noqa: BLE001
                logger.debug("截图失败：%s", exc)
            finally:
                self._frame_busy = False

        threading.Thread(target=grab, daemon=True).start()

    def _on_frame(self, payload) -> None:
        data, w, h = payload
        self.screen.set_frame(data, w, h)

    def _tap(self, x: int, y: int) -> None:
        if not self.current_id:
            return
        try:
            self._manager().tap(self.current_id, x, y)
        except Exception as exc:  # noqa: BLE001
            self.events.appendPlainText(f"点击失败：{exc}")

    def _swipe(self, x1, y1, x2, y2) -> None:
        if not self.current_id:
            return
        try:
            self._manager().swipe(self.current_id, x1, y1, x2, y2)
        except Exception as exc:  # noqa: BLE001
            self.events.appendPlainText(f"滑动失败：{exc}")

    def _key(self, key: str) -> None:
        if not self.current_id:
            return
        try:
            self._manager().keyevent(self.current_id, key)
        except Exception as exc:  # noqa: BLE001
            self.events.appendPlainText(f"按键失败：{exc}")

    def _rotate(self) -> None:
        if not self.current_id:
            return
        try:
            serial = self._manager().serial_of(self.current_id)
            self._manager().adb.shell(serial, "settings", "put", "system", "accelerometer_rotation", "0")
            self._manager().adb.shell(serial, "settings", "put", "system", "user_rotation",
                                      str(int(time.time()) % 2), timeout=15)
        except Exception as exc:  # noqa: BLE001
            self.events.appendPlainText(f"旋转失败：{exc}")

    def _input_text(self) -> None:
        if not self.current_id:
            return
        text, ok = QInputDialog.getText(self, "输入文字", "发送到设备的文字：")
        if ok and text:
            try:
                self._manager().text(self.current_id, text)
            except Exception as exc:  # noqa: BLE001
                self.events.appendPlainText(f"输入失败：{exc}")

    # ------------------------------------------------------------ APK / 文件
    def _install_apk(self) -> None:
        if not self.current_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择 APK", "", "Android 安装包 (*.apk)")
        if not path:
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().install_apk(device_id, path),
                     done=lambda res: QMessageBox.information(
                         self, "安装结果", "成功" if res[0] else "失败", ))

    def _uninstall(self) -> None:
        if not self.current_id:
            return
        pkg, ok = QInputDialog.getText(self, "卸载应用", "包名（如 com.example.app）：")
        if not ok or not pkg.strip():
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().uninstall(device_id, pkg.strip()),
                     done=lambda res: QMessageBox.information(self, "卸载结果", "成功" if res[0] else res[1]))

    def _screenshot(self) -> None:
        if not self.current_id:
            return
        path, _ = QFileDialog.getSaveFileName(self, "保存截图", f"device_{self.current_id}.png", "PNG (*.png)")
        if not path:
            return
        try:
            data = self._manager().screenshot(self.current_id)
            with open(path, "wb") as handle:
                handle.write(data)
            self.events.appendPlainText(f"截图已保存：{path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "截图失败", str(exc))

    def _push_file(self) -> None:
        if not self.current_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要传入设备的文件")
        if not path:
            return
        remote, ok = QInputDialog.getText(self, "目标路径", "设备内路径：", text="/sdcard/Download/")
        if not ok or not remote:
            return
        target = remote.rstrip("/") + "/" + path.replace("\\", "/").rsplit("/", 1)[-1]
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().push(device_id, path, target),
                     done=lambda res: QMessageBox.information(self, "传文件", "成功" if res[0] else res[1]))

    def _pull_file(self) -> None:
        if not self.current_id:
            return
        remote, ok = QInputDialog.getText(self, "从设备取文件", "设备内路径（如 /sdcard/Download/a.apk）：")
        if not ok or not remote:
            return
        local, _ = QFileDialog.getSaveFileName(self, "保存到", remote.rsplit("/", 1)[-1])
        if not local:
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().pull(device_id, remote, local),
                     done=lambda res: QMessageBox.information(self, "取文件", "成功" if res[0] else res[1]))

    # ------------------------------------------------------------ 网络操作
    def _rotate_proxy(self) -> None:
        if not self.current_id:
            return
        if QMessageBox.question(self, "更换代理出口",
                                "将释放当前租约并为这台设备申请新的出口 IP。\n"
                                "验证不通过会自动阻断该设备联网（不影响其他设备）。继续？") != QMessageBox.Yes:
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().rotate_proxy(device_id),
                     done=lambda res: self._after_net(res))

    def _verify_net(self) -> None:
        if not self.current_id:
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().verify_network(device_id, record=True),
                     done=lambda res: self._after_net(res))

    def _block(self) -> None:
        if not self.current_id:
            return
        try:
            self._manager().block_device(self.current_id)
            self.events.appendPlainText("已手动阻断该设备（网关 suspend）")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "阻断失败", str(exc))
        self.refresh_status()

    def _resume(self) -> None:
        if not self.current_id:
            return
        device_id = self.current_id
        self._run_bg(lambda _r: self._manager().resume_device(device_id),
                     done=lambda res: self._after_net(res))

    def _after_net(self, result) -> None:
        self.refresh_status()
        self._load_events()
        if isinstance(result, dict):
            probe = result.get("probe") or {}
            text = result.get("verdict_text") or result.get("verdict") or "-"
            detail = probe.get("verdict_text") or ""
            QMessageBox.information(self, "网络验证结果", f"{text}\n{detail}")

    # ------------------------------------------------------------ 生命周期
    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self.refresh_devices()

    def shutdown(self) -> None:
        self._timer.stop()
        self._status_timer.stop()
