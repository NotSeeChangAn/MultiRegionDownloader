"""虚拟手机页：真正的 Android Emulator 设备墙。

界面分左右两块：
- 左：设备列表 + 资源状态 + 操作按钮（新建/启动/停止/重启/保留/删除）
- 右：设备屏幕（adb screencap 拉帧，鼠标事件映射成 input tap/swipe）、
      设备档案、APK 安装、文件传输、截图/录屏、出口取证结果
没有安装 Android SDK 时，顶部给出安装引导（展示包列表、大小与许可说明），
不会用任何绘制的假手机界面冒充 Android 设备。
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSizePolicy, QSpinBox, QSplitter, QTabWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

from app.android import sdk as sdk_mod
from app.android.manager import STATE_TEXT, DeviceError, VirtualDeviceManager
from app.resources.center import ResourceCenter
from app.ui.widgets import Card, PageHeader, bold, small_font

logger = logging.getLogger(__name__)


class _Relay(QObject):
    done = Signal(object)
    text = Signal(str)
    frame = Signal(object)


class SdkInstallDialog(QDialog):
    """SDK 安装引导：先展示要下载什么、多大、需要接受许可，用户确认后才开始。"""

    def __init__(self, info: sdk_mod.SdkInfo, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("安装 Android SDK 组件")
        self.resize(680, 520)
        self.info = info
        self._thread: threading.Thread | None = None
        self._stop = False
        layout = QVBoxLayout(self)
        layout.addWidget(bold("将下载并安装以下官方组件（来自 dl.google.com）"))
        plan = sdk_mod.install_plan(include_optional=True)
        self._list = QListWidget()
        for item in plan:
            self._list.addItem(QListWidgetItem(f"{item['package']}    {item['size']}    {item['desc']}"))
        self._list.setMaximumHeight(150)
        layout.addWidget(self._list)
        note = QLabel(
            "• 总下载量约 1.9 GB，解压后约 4 GB；需要稳定的网络连接。\n"
            "• 安装过程中 sdkmanager 会要求接受 Google 的 Android SDK License，"
            "本程序会代为输入 y，等同于你本人接受该许可（可随时在弹出的输出里看到原文）。\n"
            f"• 安装目录：{info.root or '（未检测到 SDK，请先在设置里填写 Android SDK 路径）'}\n"
            "• 如果更愿意手动安装，可安装 Android Studio 后在「软件设置」里指定 SDK 路径。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("color:#666;")
        layout.addWidget(note)
        self._log = QPlainTextEdit()
        self._log.setReadOnly(True)
        self._log.setMaximumBlockCount(800)
        self._log.setPlaceholderText("安装输出会显示在这里…")
        layout.addWidget(self._log, 1)
        box = QDialogButtonBox()
        self._start_btn = box.addButton("开始安装", QDialogButtonBox.AcceptRole)
        self._close_btn = box.addButton("关闭", QDialogButtonBox.RejectRole)
        self._start_btn.setEnabled(bool(info.root and info.sdkmanager))
        if not info.sdkmanager:
            self._start_btn.setToolTip("未找到 sdkmanager，需要先安装 cmdline-tools 或 Android Studio")
        self._start_btn.clicked.connect(self._start)
        self._close_btn.clicked.connect(self._close)
        layout.addWidget(box)
        self._relay = _Relay()
        self._relay.text.connect(self._append)
        self._relay.done.connect(self._finished)

    def _append(self, line: str) -> None:
        self._log.appendPlainText(line)

    def _start(self) -> None:
        self._start_btn.setEnabled(False)
        packages = [p for p, _s, _d in sdk_mod.REQUIRED_PACKAGES]
        self._stop = False

        def run() -> None:
            try:
                code, _tail = sdk_mod.run_install(
                    self.info.root, packages,
                    on_line=lambda ln: self._relay.text.emit(ln),
                    should_stop=lambda: self._stop)
                self._relay.done.emit({"code": code})
            except Exception as exc:  # noqa: BLE001
                self._relay.done.emit({"code": -1, "error": str(exc)})

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()

    def _finished(self, payload: dict) -> None:
        code = payload.get("code")
        if payload.get("error"):
            self._append("安装失败：" + payload["error"])
        else:
            self._append(f"安装结束，返回码 {code}")
        self._close_btn.setText("完成")
        self._start_btn.setEnabled(True)

    def _close(self) -> None:
        self._stop = True
        self.accept()


class DeviceScreen(QLabel):
    """把 screencap 帧按比例显示，并把鼠标操作换算成设备坐标。"""

    tapped = Signal(int, int)
    swiped = Signal(int, int, int, int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumSize(260, 420)
        self.setAlignment(Qt.AlignCenter)
        self.setStyleSheet("background:#111; color:#888; border-radius:8px;")
        self.setText("设备未运行")
        self._pix: QPixmap | None = None
        self._dev_w = 0
        self._dev_h = 0
        self._press: tuple[int, int] | None = None

    def set_frame(self, data: bytes, dev_w: int, dev_h: int) -> None:
        pix = QPixmap()
        if not data or not pix.loadFromData(data):
            return
        self._pix = pix
        self._dev_w = dev_w or pix.width()
        self._dev_h = dev_h or pix.height()
        self._render()

    def clear_frame(self, text: str = "设备未运行") -> None:
        self._pix = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._render()

    def _render(self) -> None:
        if not self._pix:
            return
        target = self.size()
        scaled = self._pix.scaled(target, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.setPixmap(scaled)

    def _to_device(self, pos) -> tuple[int, int] | None:
        if not self._pix or not self._dev_w:
            return None
        shown = self.pixmap()
        if shown is None or shown.isNull():
            return None
        ox = (self.width() - shown.width()) // 2
        oy = (self.height() - shown.height()) // 2
        x = pos.x() - ox
        y = pos.y() - oy
        if x < 0 or y < 0 or x > shown.width() or y > shown.height():
            return None
        return (int(x * self._dev_w / shown.width()), int(y * self._dev_h / shown.height()))

    def mousePressEvent(self, event) -> None:  # noqa: N802
        mapped = self._to_device(event.position().toPoint())
        if mapped:
            self._press = mapped
            self.tapped.emit(*mapped)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if not self._press:
            return
        mapped = self._to_device(event.position().toPoint())
        if mapped:
            dx = abs(mapped[0] - self._press[0])
            dy = abs(mapped[1] - self._press[1])
            if dx > 24 or dy > 24:
                self.swiped.emit(self._press[0], self._press[1], mapped[0], mapped[1])
        self._press = None


class EndTestDialog(QDialog):
    """测试结束后的三选一：保留 / 关闭保留数据 / 永久删除。默认保留，绝不自动删除。"""

    KEEP, CLOSE, DELETE = "keep", "close", "delete"

    def __init__(self, device_name: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("测试结束 · 设备处理")
        self.resize(520, 330)
        self.choice = self.KEEP
        layout = QVBoxLayout(self)
        layout.addWidget(bold(f"设备 {device_name} 的测试已结束，请选择如何处理："))
        from PySide6.QtWidgets import QRadioButton

        self.r_keep = QRadioButton("保留设备并保留全部数据（推荐）")
        self.r_keep.setChecked(True)
        self.r_close = QRadioButton("关闭设备，但保留全部数据（下次可恢复）")
        self.r_delete = QRadioButton("永久删除设备及其测试数据（不可恢复）")
        for radio in (self.r_keep, self.r_close, self.r_delete):
            layout.addWidget(radio)
        tip = QLabel("默认保留。只有选择「永久删除」并再次确认后才会删除虚拟磁盘与应用数据。")
        tip.setStyleSheet("color:#c0392b;")
        layout.addWidget(tip)
        layout.addStretch(1)
        box = QDialogButtonBox()
        box.addButton("确定", QDialogButtonBox.AcceptRole)
        box.addButton("取消", QDialogButtonBox.RejectRole)
        box.accepted.connect(self._accept)
        box.rejected.connect(self.reject)
        layout.addWidget(box)

    def _accept(self) -> None:
        if self.r_delete.isChecked():
            self.choice = self.DELETE
        elif self.r_close.isChecked():
            self.choice = self.CLOSE
        else:
            self.choice = self.KEEP
        self.accept()


class VirtualPhonesPage(QWidget):
    def __init__(self, services, parent=None) -> None:
        super().__init__(parent)
        self.services = services
        self.repo = services.repo
        self.manager: VirtualDeviceManager | None = None
        self.resources = ResourceCenter(self.repo, str(services.project_root))
        self.current_id: int | None = None
        self._busy = False
        self._relay = _Relay()
        self._relay.done.connect(self._on_bg_done)
        self._relay.text.connect(self._on_bg_text)
        self._relay.frame.connect(self._on_frame)
        self._build()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_screen)
        self.refresh_devices()
        self.refresh_env()

    # ------------------------------------------------------------ 构建
    def _build(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(PageHeader("虚拟手机", "真正的 Android Emulator · 每台设备独立数据与代理出口"))

        env_card = Card()
        env_row = QHBoxLayout()
        self.env_label = QLabel("正在检测 Android 环境…")
        self.env_label.setWordWrap(True)
        env_row.addWidget(self.env_label, 1)
        for text, slot in (("重新检测", self.refresh_env),
                           ("安装 / 补全 SDK", self.open_sdk_dialog),
                           ("加速检查", self.check_accel)):
            btn = QPushButton(text)
            btn.clicked.connect(slot)
            env_row.addWidget(btn)
        env_card.body.addLayout(env_row)
        layout.addWidget(env_card)

        split = QSplitter(Qt.Horizontal)
        # 左：设备墙
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        bar = QHBoxLayout()
        self.new_btn = QPushButton("新建设备")
        self.new_btn.clicked.connect(self.create_device)
        self.start_btn = QPushButton("启动")
        self.start_btn.clicked.connect(self.start_device)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.clicked.connect(self.stop_device)
        self.reboot_btn = QPushButton("重启")
        self.reboot_btn.clicked.connect(self.reboot_device)
        self.keep_btn = QPushButton("保留")
        self.keep_btn.clicked.connect(self.keep_device)
        self.delete_btn = QPushButton("删除…")
        self.delete_btn.clicked.connect(self.delete_device)
        self.delete_btn.setStyleSheet("color:#c0392b;")
        self.end_btn = QPushButton("结束测试…")
        self.end_btn.clicked.connect(self.end_test)
        self.batch_btn = QPushButton("分批启动")
        self.batch_btn.setToolTip("按资源闸门逐台启动（默认间隔 3 秒），不会超过允许并发数")
        self.batch_btn.clicked.connect(self.batch_start)
        for btn in (self.new_btn, self.start_btn, self.stop_btn, self.reboot_btn,
                    self.keep_btn, self.end_btn, self.delete_btn, self.batch_btn):
            bar.addWidget(btn)
        left_layout.addLayout(bar)
        self.device_list = QListWidget()
        self.device_list.currentItemChanged.connect(self._on_select)
        left_layout.addWidget(self.device_list, 1)
        self.res_label = QLabel("")
        self.res_label.setWordWrap(True)
        left_layout.addWidget(self.res_label)
        split.addWidget(left)

        # 右：屏幕 + 详情
        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.screen = DeviceScreen()
        self.screen.tapped.connect(self._tap)
        self.screen.swiped.connect(self._swipe)
        right_layout.addWidget(self.screen, 1)
        ops = QHBoxLayout()
        self.home_btn = QPushButton("Home")
        self.home_btn.clicked.connect(lambda: self._key("KEYCODE_HOME"))
        self.back_btn = QPushButton("返回")
        self.back_btn.clicked.connect(lambda: self._key("KEYCODE_BACK"))
        self.recent_btn = QPushButton("任务")
        self.recent_btn.clicked.connect(lambda: self._key("KEYCODE_APP_SWITCH"))
        self.text_btn = QPushButton("输入文字…")
        self.text_btn.clicked.connect(self._input_text)
        self.apk_btn = QPushButton("安装 APK…")
        self.apk_btn.clicked.connect(self._install_apk)
        self.shot_btn = QPushButton("截图")
        self.shot_btn.clicked.connect(self._screenshot)
        self.push_btn = QPushButton("传文件…")
        self.push_btn.clicked.connect(self._push_file)
        for btn in (self.home_btn, self.back_btn, self.recent_btn, self.text_btn,
                    self.apk_btn, self.shot_btn, self.push_btn):
            ops.addWidget(btn)
        right_layout.addLayout(ops)

        tabs = QTabWidget()
        self.detail = QTextEdit()
        self.detail.setReadOnly(True)
        tabs.addTab(self.detail, "设备档案")
        self.probe_view = QTextEdit()
        self.probe_view.setReadOnly(True)
        tabs.addTab(self.probe_view, "出口取证")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(600)
        tabs.addTab(self.log_view, "操作日志")
        tabs.setMaximumHeight(220)
        right_layout.addWidget(tabs)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        layout.addWidget(split, 1)

    # ------------------------------------------------------------ 环境
    def _manager(self) -> VirtualDeviceManager:
        if self.manager is None:
            self.manager = VirtualDeviceManager(
                self.repo, self.services.leases, str(self.services.project_root),
                audit=getattr(self.services, "audit", None))
        return self.manager

    def refresh_env(self) -> None:
        try:
            info = self._manager().sdk(refresh=True)
        except Exception as exc:  # noqa: BLE001
            self.env_label.setText(f"Android 环境检测失败：{exc}")
            return
        if info.ready:
            images = "、".join(info.system_images) or "无"
            self.env_label.setText(
                f"SDK：{info.root}\n组件齐全 · 系统镜像：{images}\n{info.emulator_version}")
        else:
            self.env_label.setText(
                "Android 环境未就绪：" + info.summary() +
                "\n需要官方 Android SDK（platform-tools / emulator / cmdline-tools + 系统镜像）。"
                "点击右侧「安装 / 补全 SDK」查看下载内容与许可。")
        self._refresh_resources()

    def open_sdk_dialog(self) -> None:
        info = self._manager().sdk(refresh=True)
        if not info.root:
            from PySide6.QtWidgets import QFileDialog as _FD

            root = _FD.getExistingDirectory(self, "选择 Android SDK 目录（含 platform-tools）")
            if not root:
                return
            self.repo.set_setting("android_sdk_root", root)
            info = self._manager().sdk(refresh=True)
        dlg = SdkInstallDialog(info, self)
        dlg.exec()
        self.refresh_env()

    def check_accel(self) -> None:
        res = self._manager().acceleration()
        detail = res.get("detail", "")
        if res.get("ok"):
            QMessageBox.information(self, "硬件加速", "硬件加速可用：\n" + detail)
        else:
            QMessageBox.warning(self, "硬件加速不可用",
                                "当前电脑未启用 WHPX/AEHD 硬件加速，模拟器将极慢甚至无法启动。\n\n"
                                "需要在 BIOS 开启虚拟化（VT-x/SVM），并在 Windows「启用或关闭 Windows 功能」"
                                "中勾选 Windows Hypervisor Platform，然后重启电脑。\n\n检测输出：\n" + detail)

    def _refresh_resources(self) -> None:
        snap = self.resources.sample(self._manager().running_count() if self.manager else 0)
        gate = self.resources.gate(snap)
        self.res_label.setText(snap.summary() + "\n" + gate.describe())

    # ------------------------------------------------------------ 设备列表
    def refresh_devices(self) -> None:
        rows = self._manager().devices()
        current = self.current_id
        self.device_list.blockSignals(True)
        self.device_list.clear()
        for row in rows:
            item = QListWidgetItem(
                f"{row['name']}   ·   {STATE_TEXT.get(row['state'], row['state'])}"
                + (f"   ·   {row.get('serial')}" if row.get("serial") else ""))
            item.setData(Qt.UserRole, row["id"])
            if row.get("last_error"):
                item.setToolTip(row["last_error"])
            self.device_list.addItem(item)
            if row["id"] == current:
                self.device_list.setCurrentItem(item)
        self.device_list.blockSignals(False)
        if rows and self.current_id is None:
            self.device_list.setCurrentRow(0)
        self._refresh_resources()

    def _on_select(self, current, _previous=None) -> None:
        if not current:
            return
        self.current_id = int(current.data(Qt.UserRole))
        self._load_detail()
        running = (self._manager().device(self.current_id).get("state") == "RUNNING")
        if running:
            self.screen.clear_frame("正在拉取画面…")
            self._timer.start(800)
        else:
            self._timer.stop()
            self.screen.clear_frame("设备未运行")
        self._refresh_screen(force=True)

    def _load_detail(self) -> None:
        if not self.current_id:
            return
        row = self._manager().device(self.current_id)
        profile = self.repo.get_device_profile(row.get("profile_id") or 0) or {}
        lines = [
            f"设备名：{row['name']}",
            f"AVD：{row.get('avd_name') or '-'}",
            f"状态：{STATE_TEXT.get(row['state'], row['state'])}",
            f"串号：{row.get('serial') or '-'}    端口：{row.get('port') or '-'}",
            f"数据目录：{row.get('data_dir') or '-'}",
            f"代理网关：127.0.0.1:{row.get('gateway_port') or '-'}   设备内代理：{row.get('http_proxy_url') or '-'}",
            f"租约：{row.get('lease_id') or '-'}",
            f"网络模式：{row.get('net_mode') or '-'}（{'已锁定' if row.get('net_locked') else '未锁定'}）",
            f"最近网络验证：{row.get('net_checked_at') or '-'}",
            f"创建：{row.get('created_at') or '-'}    最近启动：{row.get('last_started_at') or '-'}",
            f"最近停止：{row.get('last_stopped_at') or '-'}",
        ]
        if row.get("keep_reason"):
            lines.append(f"保留原因：{row['keep_reason']}")
        if row.get("last_error"):
            lines.append(f"最近错误：{row['last_error']}")
        lines.append("")
        lines.append("身份说明（重要）：")
        lines.append("  · 本设备是独立、可重复创建的 Android 虚拟环境，应用数据与虚拟磁盘各自独立。")
        lines.append("  · IMEI、MEID、基带版本、硬件序列号由模拟器自身生成，本软件不修改、不伪造。")
        lines.append("  · 模拟器报告的机型/分辨率/DPI/语言/时区可配置，但不等于真实物理设备身份。")
        lines.append("")
        lines.append("模板参数：")
        for key, label in (("image_ref", "系统镜像"), ("device_def", "设备型号"), ("ram_mb", "内存 MB"),
                           ("cores", "CPU 核"), ("width", "宽"), ("height", "高"), ("dpi", "DPI"),
                           ("locale", "语言"), ("timezone", "时区")):
            if profile.get(key) not in (None, ""):
                lines.append(f"  {label}：{profile[key]}")
        self.detail.setPlainText("\n".join(lines))
        probe = row.get("last_probe_json") or ""
        if probe:
            import json

            try:
                data = json.loads(probe)
                self.probe_view.setPlainText(
                    "【设备内实测】\n"
                    f"代理路径出口：{data.get('proxy_ip') or data.get('ip') or '未取到'}\n"
                    f"直连阻断：{data.get('direct_blocked')}\n"
                    f"DNS 阻断：{data.get('dns_blocked')}\n"
                    f"结论：{data.get('verdict_text', '')}\n"
                    f"时间：{data.get('checked_at') or data.get('at', '')}\n"
                    f"错误/说明：{data.get('proxy_error') or data.get('direct_detail') or '无'}")
            except Exception:  # noqa: BLE001
                self.probe_view.setPlainText(probe)

    # ------------------------------------------------------------ 后台执行
    def _run_bg(self, func, done=None, text=None) -> None:
        if self._busy:
            QMessageBox.information(self, "请稍候", "上一个操作还在进行中")
            return
        self._busy = True
        self._done_cb = done
        self._text_cb = text

        def wrapper() -> None:
            try:
                result = func(lambda msg: self._relay.text.emit(msg))
                self._relay.done.emit({"ok": True, "result": result})
            except Exception as exc:  # noqa: BLE001
                logger.exception("虚拟手机操作失败")
                self._relay.done.emit({"ok": False, "error": str(exc)})

        threading.Thread(target=wrapper, daemon=True).start()

    def _on_bg_text(self, msg: str) -> None:
        self.log_view.appendPlainText(msg)

    def _on_bg_done(self, payload: dict) -> None:
        self._busy = False
        if not payload.get("ok"):
            self.log_view.appendPlainText("失败：" + payload.get("error", ""))
            QMessageBox.warning(self, "操作失败", payload.get("error", "未知错误"))
        elif self._done_cb:
            try:
                self._done_cb(payload.get("result"))
            except Exception:  # noqa: BLE001
                logger.exception("回调失败")
        self.refresh_devices()
        if self.current_id:
            self._load_detail()

    # ------------------------------------------------------------ 创建/启动/停止
    def create_device(self) -> None:
        profiles = self._manager().profiles()
        if not profiles:
            QMessageBox.warning(self, "没有设备模板", "数据库里没有设备模板")
            return
        names = [f"{p['name']}（{p.get('ram_mb')}MB / {p.get('cores')}核）" for p in profiles]
        choice, ok = QInputDialog.getItem(self, "选择设备模板", "模板：", names, 0, False)
        if not ok:
            return
        profile = profiles[names.index(choice)]
        count, ok = QInputDialog.getInt(self, "创建数量", "创建几台？", 1, 1, 10, 1)
        if not ok:
            return
        prefix, ok = QInputDialog.getText(self, "设备名前缀", "前缀（英文/数字）：", text="dev")
        if not ok:
            return
        self._run_bg(lambda report: self.manager.create(profile["id"], count, prefix, start=False))

    def _selected_device(self) -> dict | None:
        if not self.current_id:
            QMessageBox.information(self, "未选择设备", "请先在左侧选择一台设备")
            return None
        return self._manager().device(self.current_id)

    def start_device(self) -> None:
        row = self._selected_device()
        if not row:
            return
        device_id = row["id"]
        self._run_bg(lambda report: self.manager.start(device_id, progress=report))

    def stop_device(self) -> None:
        row = self._selected_device()
        if not row:
            return
        device_id = row["id"]
        self._run_bg(lambda report: self.manager.stop(device_id))

    def reboot_device(self) -> None:
        row = self._selected_device()
        if not row:
            return
        device_id = row["id"]
        self._run_bg(lambda report: self.manager.reboot(device_id, progress=report))

    def keep_device(self) -> None:
        row = self._selected_device()
        if not row:
            return
        device_id = row["id"]
        self._run_bg(lambda report: self.manager.keep(device_id))

    def delete_device(self) -> None:
        row = self._selected_device()
        if not row:
            return
        box = QMessageBox(self)
        box.setWindowTitle("删除虚拟设备")
        box.setIcon(QMessageBox.Warning)
        box.setText(f"将永久删除设备 {row['name']} 及其虚拟磁盘、应用数据。\n此操作不可恢复。")
        box.setInformativeText("如果只是想结束本次测试，请选择「保留」或「停止」。")
        yes = box.addButton("永久删除", QMessageBox.DestructiveRole)
        keep_btn = box.addButton("保留数据并停止", QMessageBox.AcceptRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if clicked is keep_btn:
            self.keep_device()
            return
        if clicked is not yes:
            return
        device_id = row["id"]
        self._run_bg(lambda report: self.manager.delete(device_id, confirmed=True))

    def end_test(self) -> None:
        row = self._selected_device()
        if not row:
            return
        dlg = EndTestDialog(row["name"], self)
        if dlg.exec() != QDialog.Accepted:
            return
        device_id = row["id"]
        if dlg.choice == EndTestDialog.KEEP:
            self._run_bg(lambda report: self.manager.keep(device_id, "测试结束：保留设备与全部数据"))
        elif dlg.choice == EndTestDialog.CLOSE:
            self._run_bg(lambda report: self.manager.stop(device_id))
        else:
            box = QMessageBox.question(
                self, "再次确认删除",
                f"确定永久删除 {row['name']}？虚拟磁盘与应用数据将一并删除，无法恢复。",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if box == QMessageBox.Yes:
                self._run_bg(lambda report: self.manager.delete(device_id, confirmed=True))

    def batch_start(self) -> None:
        candidates = [d for d in self._manager().devices()
                      if d.get("state") in ("CREATED", "STOPPED", "ERROR")]
        if not candidates:
            QMessageBox.information(self, "分批启动", "没有可启动的设备")
            return
        gate = self.resources.gate(self.resources.sample(self._manager().running_count()))
        if gate.allowed <= 0:
            QMessageBox.warning(self, "资源不足", gate.describe())
            return
        stagger = int(self.repo.get_setting("device_start_stagger_ms", 3000) or 3000) / 1000.0

        def job(report):
            started = 0
            for row in candidates:
                ok, why, _snap = self.resources.can_start(self._manager().running_count())
                if not ok:
                    report(f"停止继续启动：{why}")
                    break
                report(f"启动 {row['name']} …")
                try:
                    self.manager.start(row["id"], progress=report)
                    started += 1
                except Exception as exc:  # noqa: BLE001
                    report(f"{row['name']} 启动失败：{exc}")
                time.sleep(max(0.5, stagger))
            report(f"分批启动结束：成功 {started} 台")
            return started

        self._run_bg(job)

    # ------------------------------------------------------------ 屏幕
    def _refresh_screen(self, force: bool = False) -> None:
        if not self.current_id:
            return
        row = self._manager().device(self.current_id)
        if row.get("state") != "RUNNING":
            self._timer.stop()
            return
        device_id = self.current_id
        if self._frame_busy:
            return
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

    _frame_busy = False

    def _on_frame(self, payload) -> None:
        data, w, h = payload
        self.screen.set_frame(data, w, h)

    def _tap(self, x: int, y: int) -> None:
        if not self.current_id:
            return
        try:
            self._manager().tap(self.current_id, x, y)
        except Exception as exc:  # noqa: BLE001
            self.log_view.appendPlainText(f"点击失败：{exc}")

    def _swipe(self, x1: int, y1: int, x2: int, y2: int) -> None:
        if not self.current_id:
            return
        try:
            self._manager().swipe(self.current_id, x1, y1, x2, y2)
        except Exception as exc:  # noqa: BLE001
            self.log_view.appendPlainText(f"滑动失败：{exc}")

    def _key(self, key: str) -> None:
        if not self.current_id:
            return
        try:
            self._manager().keyevent(self.current_id, key)
        except Exception as exc:  # noqa: BLE001
            self.log_view.appendPlainText(f"按键失败：{exc}")

    def _input_text(self) -> None:
        if not self.current_id:
            return
        text, ok = QInputDialog.getText(self, "输入文字", "要发送到设备的文字：")
        if ok and text:
            try:
                self._manager().text(self.current_id, text)
            except Exception as exc:  # noqa: BLE001
                self.log_view.appendPlainText(f"输入失败：{exc}")

    def _install_apk(self) -> None:
        if not self.current_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择 APK", "", "Android 安装包 (*.apk)")
        if not path:
            return
        device_id = self.current_id

        def job(report):
            ok, text = self._manager().install_apk(device_id, path)
            report(("安装成功：" if ok else "安装失败：") + text[-400:])
            return ok

        self._run_bg(job)

    def _screenshot(self) -> None:
        if not self.current_id:
            return
        out_dir = Path(self.services.project_root) / "runtime" / "android" / "screenshots"
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{self._manager().device(self.current_id)['name']}_{int(time.time())}.png"

        def job(report):
            data = self._manager().screenshot(self.current_id)
            target.write_bytes(data)
            report(f"截图已保存：{target}")
            return str(target)

        self._run_bg(job)

    def _push_file(self) -> None:
        if not self.current_id:
            return
        path, _ = QFileDialog.getOpenFileName(self, "选择要推送到设备的文件")
        if not path:
            return
        device_id = self.current_id

        def job(report):
            ok, text = self._manager().push(device_id, path, "/sdcard/Download/")
            report(("推送成功：" if ok else "推送失败：") + text[-300:])
            return ok

        self._run_bg(job)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._timer.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._timer.stop()
        if self.manager:
            self.manager.shutdown()
