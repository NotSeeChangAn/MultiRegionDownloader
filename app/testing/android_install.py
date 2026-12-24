"""Android APK 安装测试：ADB 安装、包名识别、启动、进程检查、卸载。"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.devices.adb import AdbClient, AdbError

logger = logging.getLogger(__name__)


@dataclass
class AndroidOutcome:
    ok: bool
    message: str
    package: str | None = None
    pid: int | None = None


class AndroidInstaller:
    def __init__(self, adb: AdbClient) -> None:
        self.adb = adb

    def install(self, serial: str, apk_path: str, package_hint: str = "") -> AndroidOutcome:
        if self.adb.path is None:
            return AndroidOutcome(False, "未找到 adb，无法安装 APK")
        if not Path(apk_path).exists():
            return AndroidOutcome(False, f"APK 不存在：{apk_path}")
        before = self.adb.third_party_packages(serial)
        ok, text = self.adb.install(serial, apk_path)
        after = self.adb.third_party_packages(serial)
        added = after - before
        package = package_hint.strip() or (next(iter(added)) if len(added) == 1 else "")
        if ok and not package:
            message = text + "\n安装成功，但无法自动识别包名，请在界面上填写包名后再启动/卸载。"
            return AndroidOutcome(True, message, package=None)
        return AndroidOutcome(ok, text, package=package or None)

    def launch(self, serial: str, package: str) -> AndroidOutcome:
        if not package:
            return AndroidOutcome(False, "缺少包名，无法启动应用")
        ok, text, pid = self.adb.launch(serial, package)
        if not ok:
            return AndroidOutcome(False, text, package=package, pid=pid)
        path = self.adb.package_path(serial, package)
        return AndroidOutcome(True, f"{text}\n包路径：{path or '未知'}", package=package, pid=pid)

    def is_running(self, serial: str, package: str) -> bool:
        return self.adb.pidof(serial, package) is not None

    def uninstall(self, serial: str, package: str) -> AndroidOutcome:
        if not package:
            return AndroidOutcome(False, "缺少包名，无法卸载")
        try:
            ok, text = self.adb.uninstall(serial, package)
        except AdbError as exc:
            return AndroidOutcome(False, str(exc), package=package)
        return AndroidOutcome(ok, text, package=package)
