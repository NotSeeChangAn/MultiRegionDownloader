"""ADB（Android 调试桥）封装。

只调用本机已安装的 adb 可执行文件，不捆绑、不自动下载；
所有命令使用参数列表（shell=False），避免命令注入。
未找到 adb 或没有设备时，调用方必须如实提示，不能伪造设备。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

_COMMON_ADB_PATHS = (
    r"%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe",
    r"%USERPROFILE%\AppData\Local\Android\Sdk\platform-tools\adb.exe",
    r"C:\platform-tools\adb.exe",
    r"C:\Android\platform-tools\adb.exe",
)


class AdbError(RuntimeError):
    pass


@dataclass
class AdbDevice:
    serial: str
    state: str
    model: str = ""
    os_version: str = ""
    product: str = ""
    transport_id: str = ""
    raw: str = ""

    @property
    def kind(self) -> str:
        if self.serial.startswith("emulator-") or "sdk_gphone" in self.model.lower() or "emulator" in self.product.lower():
            return "emulator"
        return "physical"

    @property
    def status(self) -> str:
        if self.state == "device":
            return "online"
        if self.state == "unauthorized":
            return "unauthorized"
        return "offline"

    @property
    def connection(self) -> str:
        if self.kind == "emulator":
            return "emulator"
        if re.fullmatch(r"[\w.\-]+:\d+", self.serial):
            return "tcp"
        return "usb"


class AdbClient:
    """极简 adb 客户端：设备枚举、属性、安装、启动、卸载。"""

    def __init__(self, path: str | None = None, timeout: int = 30) -> None:
        self.timeout = max(5, int(timeout or 30))
        self.path = self.resolve_path(path)

    # ------------------------------------------------------------ 路径
    @staticmethod
    def resolve_path(explicit: str | None = None) -> str | None:
        if explicit and Path(explicit).expanduser().exists():
            return str(Path(explicit).expanduser())
        found = shutil.which("adb")
        if found:
            return found
        for candidate in _COMMON_ADB_PATHS:
            expanded = os.path.expandvars(candidate)
            if Path(expanded).exists():
                return expanded
        return None

    @property
    def available(self) -> bool:
        return bool(self.path)

    def _run(self, args: list[str], timeout: int | None = None, serial: str | None = None) -> subprocess.CompletedProcess:
        if not self.path:
            raise AdbError("未找到 adb 可执行文件，请在「软件设置」中填写 adb 路径")
        cmd = [self.path]
        if serial:
            cmd += ["-s", serial]
        cmd += args
        logger.debug("adb: %s", " ".join(cmd))
        try:
            return subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout or self.timeout,
                encoding="utf-8", errors="replace", shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AdbError(f"adb 命令超时：{' '.join(args)}") from exc
        except OSError as exc:
            raise AdbError(f"adb 无法执行：{exc}") from exc

    # ------------------------------------------------------------ 设备
    def devices(self) -> list[AdbDevice]:
        proc = self._run(["devices", "-l"], timeout=max(10, self.timeout // 2))
        if proc.returncode != 0 and not proc.stdout.strip():
            raise AdbError((proc.stderr or proc.stdout or "adb devices 失败").strip())
        result: list[AdbDevice] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("List of devices"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            serial, state = parts[0], parts[1]
            attrs: dict[str, str] = {}
            for token in parts[2:]:
                if ":" in token:
                    key, value = token.split(":", 1)
                    attrs[key] = value
            device = AdbDevice(
                serial=serial, state=state,
                model=attrs.get("model", "").replace("_", " "),
                product=attrs.get("product", ""),
                transport_id=attrs.get("transport_id", ""),
                raw=line,
            )
            if device.state == "device":
                device.os_version = self._getprop(serial, "ro.build.version.release")
                if not device.model:
                    device.model = self._getprop(serial, "ro.product.model")
            result.append(device)
        return result

    def _getprop(self, serial: str, key: str) -> str:
        try:
            proc = self._run(["shell", "getprop", key], serial=serial, timeout=10)
            return proc.stdout.strip()
        except AdbError:
            return ""

    def connect(self, host: str, port: int = 5555) -> str:
        proc = self._run(["connect", f"{host}:{int(port)}"], timeout=20)
        text = (proc.stdout + proc.stderr).strip()
        if "connected to" not in text.lower() and proc.returncode != 0:
            raise AdbError(text or "adb connect 失败")
        return text

    def disconnect(self, host: str, port: int = 5555) -> str:
        proc = self._run(["disconnect", f"{host}:{int(port)}"], timeout=15)
        return (proc.stdout + proc.stderr).strip()

    # ------------------------------------------------------------ 安装/启动/卸载
    def install(self, serial: str, apk_path: str) -> tuple[bool, str]:
        if not Path(apk_path).exists():
            raise AdbError(f"APK 不存在：{apk_path}")
        proc = self._run(["install", "-r", str(apk_path)], serial=serial, timeout=max(120, self.timeout * 4))
        text = (proc.stdout + "\n" + proc.stderr).strip()
        ok = "Success" in text and "Failure" not in text
        return ok, text

    def uninstall(self, serial: str, package: str) -> tuple[bool, str]:
        proc = self._run(["uninstall", package], serial=serial, timeout=max(60, self.timeout * 2))
        text = (proc.stdout + "\n" + proc.stderr).strip()
        return ("Success" in text), text

    def third_party_packages(self, serial: str) -> set[str]:
        proc = self._run(["shell", "pm", "list", "packages", "-3"], serial=serial, timeout=30)
        pkgs: set[str] = set()
        for line in proc.stdout.splitlines():
            line = line.strip()
            if line.startswith("package:"):
                pkgs.add(line.split(":", 1)[1].strip())
        return pkgs

    def launch(self, serial: str, package: str) -> tuple[bool, str, int | None]:
        proc = self._run(
            ["shell", "monkey", "-p", package, "-c", "android.intent.category.LAUNCHER", "1"],
            serial=serial, timeout=30,
        )
        text = (proc.stdout + "\n" + proc.stderr).strip()
        ok = proc.returncode == 0 and "Events injected" in text
        pid = self.pidof(serial, package)
        return ok, text, pid

    def pidof(self, serial: str, package: str) -> int | None:
        try:
            proc = self._run(["shell", "pidof", package], serial=serial, timeout=15)
            text = proc.stdout.strip().split()
            return int(text[0]) if text and text[0].isdigit() else None
        except (AdbError, ValueError):
            return None

    def package_path(self, serial: str, package: str) -> str:
        try:
            proc = self._run(["shell", "pm", "path", package], serial=serial, timeout=15)
            return proc.stdout.strip()
        except AdbError:
            return ""
