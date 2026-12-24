"""测试设备管理：Windows 本机/授权环境 + Android 真机与模拟器（ADB）。"""
from __future__ import annotations

import logging
import platform
import socket
from dataclasses import dataclass
from typing import Any

from app.database.repository import Repository
from app.devices.adb import AdbClient, AdbDevice, AdbError
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


@dataclass
class ScanResult:
    devices: list[dict[str, Any]]
    error: str | None = None
    adb_path: str | None = None


class DeviceManager:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    # ------------------------------------------------------------ ADB
    def adb_client(self) -> AdbClient:
        return AdbClient(
            path=self.repo.get_setting("adb_path") or None,
            timeout=self.repo.get_int("adb_timeout_sec", 30),
        )

    def adb_status(self) -> tuple[bool, str]:
        client = self.adb_client()
        if not client.available:
            return False, "未找到 adb：请安装 Android platform-tools，或在设置中填写 adb.exe 路径"
        return True, client.path or ""

    # ------------------------------------------------------------ Windows
    def ensure_local_device(self) -> dict[str, Any]:
        """把当前这台 Windows 电脑登记为测试设备（本机、已授权）。"""
        serial = socket.gethostname()
        existing = self.repo.find_device("Windows", serial)
        os_version = platform.platform(terse=True)
        if existing:
            self.repo.update_device(
                existing["id"], status="online", authorized=1, connection="local",
                model=platform.machine(), os_version=os_version,
                last_seen_at=now_iso(),
            )
            return self.repo.get_device(existing["id"]) or existing
        device_id = self.repo.add_device({
            "name": f"{serial}（本机）",
            "platform": "Windows",
            "kind": "local",
            "serial": serial,
            "model": platform.machine(),
            "os_version": os_version,
            "connection": "local",
            "status": "online",
            "authorized": 1,
            "notes": "软件启动时自动登记的本机测试设备",
        })
        self.repo.update_device(
            device_id, last_seen_at=now_iso()
        )
        return self.repo.get_device(device_id) or {}

    def add_windows_device(self, name: str, kind: str = "vm", os_version: str = "",
                           notes: str = "", authorized: bool = True) -> int:
        if not name.strip():
            raise ValueError("设备名称不能为空")
        serial = f"win:{name.strip()}:{kind}"
        existing = self.repo.find_device("Windows", serial)
        if existing:
            raise ValueError("同名 Windows 测试设备已存在")
        return self.repo.add_device({
            "name": name.strip(), "platform": "Windows", "kind": kind, "serial": serial,
            "model": "", "os_version": os_version or "", "connection": "manual",
            "status": "unknown", "authorized": 1 if authorized else 0,
            "notes": notes or "用户手工登记的授权测试环境",
        })

    # ------------------------------------------------------------ Android
    def sync_adb_devices(self) -> list[AdbDevice]:
        """扫描并同步 ADB 设备；返回本次扫描到的设备列表（失败抛 AdbError）。"""
        client = self.adb_client()
        found = client.devices()
        for dev in found:
            existing = self.repo.find_device("Android", dev.serial)
            payload = {
                "name": f"{dev.model or dev.serial}（{'模拟器' if dev.kind == 'emulator' else '真机'}）",
                "platform": "Android",
                "kind": dev.kind,
                "serial": dev.serial,
                "model": dev.model,
                "os_version": f"Android {dev.os_version}" if dev.os_version else "",
                "connection": dev.connection,
                "status": dev.status,
                "authorized": 1 if dev.status == "online" else 0,
                "last_seen_at": now_iso(),
            }
            if existing:
                self.repo.update_device(existing["id"], **payload)
            else:
                self.repo.add_device(payload)
        # 本次没出现的 Android 设备标记为离线（保留记录，不删除）
        seen = {d.serial for d in found}
        for row in self.repo.list_devices("Android"):
            if row["serial"] not in seen and row["status"] != "unknown":
                self.repo.update_device(row["id"], status="offline")
        return found

    def scan_android(self) -> ScanResult:
        client = self.adb_client()
        if not client.available:
            return ScanResult([], "未找到 adb：请安装 Android platform-tools，或在设置中填写 adb.exe 路径", None)
        try:
            found = self.sync_adb_devices()
        except AdbError as exc:
            return ScanResult([], str(exc), client.path)
        rows = [r for r in self.repo.list_devices("Android")]
        return ScanResult(rows, None, client.path)

    def connect_wireless(self, host: str, port: int = 5555) -> str:
        client = self.adb_client()
        message = client.connect(host, port)
        self.sync_adb_devices()
        self.repo.log_operation("android_connect", f"{host}:{port}", message)
        return message

    def add_manual_android(self, name: str, kind: str, model: str, os_version: str,
                           notes: str = "") -> int:
        serial = f"manual:{name.strip()}"
        if not name.strip():
            raise ValueError("设备名称不能为空")
        if self.repo.find_device("Android", serial):
            raise ValueError("同名 Android 测试设备已存在")
        return self.repo.add_device({
            "name": name.strip(), "platform": "Android", "kind": kind, "serial": serial,
            "model": model, "os_version": os_version, "connection": "manual",
            "status": "unknown", "authorized": 0,
            "notes": notes or "手工登记，需连接后重新扫描确认状态",
        })

    # ------------------------------------------------------------ 通用
    def delete(self, device_id: int) -> None:
        device = self.repo.get_device(device_id)
        self.repo.delete_device(device_id)
        if device:
            self.repo.log_operation("device_delete", device.get("name"), device.get("serial"))

    def labels(self, platform: str | None = None) -> dict[int, str]:
        return {d["id"]: d["name"] for d in self.repo.list_devices(platform)}
