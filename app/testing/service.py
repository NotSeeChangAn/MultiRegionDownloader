"""安装测试编排：会话绑定、安装记录、Windows/Android 两条链路。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.database.repository import Repository
from app.devices.manager import DeviceManager
from app.testing.android_install import AndroidInstaller, AndroidOutcome
from app.testing.windows_install import (
    InstallOutcome, WindowsInstaller, detect_file_type, file_sha256,
)
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class InstallTestService:
    def __init__(self, repo: Repository, devices: DeviceManager) -> None:
        self.repo = repo
        self.devices = devices
        self.windows = WindowsInstaller()

    # ------------------------------------------------------------ 会话
    def ensure_session(self, task_id: int, device_id: int | None) -> dict[str, Any]:
        task = self.repo.get_task(task_id)
        if not task:
            raise ValueError(f"任务不存在：{task_id}")
        device = self.repo.get_device(device_id) if device_id else None
        session = self.repo.session_for_task(task_id)
        if session is None:
            session_id = self.repo.create_session({
                "task_id": task_id,
                "device_id": device_id,
                "software_name": task.get("software_name") or Path(task["filename"]).stem,
                "url": task.get("url"),
                "filename": task.get("filename"),
                "exit_ip": task.get("exit_ip"),
                "geo_summary": task.get("geo_summary"),
                "req_region": " / ".join(str(task.get(k)) for k in
                                        ("req_country", "req_province", "req_city", "req_district") if task.get(k)),
                "os": (device or {}).get("platform"),
                "download_state": task.get("state"),
            })
            session = self.repo.get_session(session_id)
        else:
            patch: dict[str, Any] = {"download_state": task.get("state")}
            if device_id and session.get("device_id") != device_id:
                patch["device_id"] = device_id
                patch["os"] = (device or {}).get("platform")
            self.repo.update_session(session["id"], **patch)
            session = self.repo.get_session(session["id"])
        self.repo.update_task(task_id, session_id=session["id"], device_id=device_id)
        return session or {}

    # ------------------------------------------------------------ Windows
    def install_windows(self, task_id: int, device_id: int, file_path: str,
                        extra_args: str = "", timeout: int = 900) -> dict[str, Any]:
        device = self.repo.get_device(device_id)
        if not device or device["platform"] != "Windows":
            raise ValueError("请选择一台 Windows 测试设备")
        path = Path(file_path)
        if not path.exists():
            raise ValueError(f"安装文件不存在：{file_path}")
        ftype = detect_file_type(path)
        if ftype not in ("exe", "msi"):
            raise ValueError("Windows 安装测试只支持 EXE / MSI")
        session = self.ensure_session(task_id, device_id)
        sha = file_sha256(path)
        record_id = self.repo.add_install({
            "session_id": session["id"], "device_id": device_id,
            "software_name": session.get("software_name") or path.stem,
            "file_path": str(path), "file_type": ftype, "file_sha256": sha,
            "install_ok": 0, "install_message": "安装中…", "install_started_at": now_iso(),
        })
        self.repo.update_session(session["id"], install_state="installing")
        outcome: InstallOutcome = self.windows.install(str(path), extra_args, timeout)
        self.repo.update_install(
            record_id,
            install_ok=1 if outcome.ok else 0,
            install_message=outcome.message,
            install_finished_at=outcome.finished_at or now_iso(),
        )
        state = "installed" if outcome.ok else "failed"
        self.repo.update_session(session["id"], install_state=state)
        self.repo.update_task(task_id, install_state=state)
        self.repo.update_history_install(task_id, state, device.get("name"))
        self.repo.log_operation(
            "windows_install", session.get("software_name"),
            f"{'成功' if outcome.ok else '失败'} · {outcome.message}",
        )
        return {"record_id": record_id, "outcome": outcome, "session": session}

    def launch_windows(self, record_id: int, program_path: str) -> dict[str, Any]:
        record = self._get_install(record_id)
        outcome = self.windows.launch(program_path)
        self.repo.update_install(
            record_id, launch_ok=1 if outcome.ok else 0, launch_message=outcome.message,
            launch_pid=outcome.pid,
        )
        if record.get("session_id"):
            self.repo.update_session(record["session_id"], note=f"启动检测：{outcome.message}")
        self.repo.log_operation("windows_launch", record.get("software_name"), outcome.message)
        return {"record_id": record_id, "outcome": outcome}

    def uninstall_windows(self, record_id: int, uninstaller_path: str, extra_args: str = "") -> dict[str, Any]:
        record = self._get_install(record_id)
        outcome = self.windows.uninstall(uninstaller_path, extra_args)
        self.repo.update_install(
            record_id, uninstall_ok=1 if outcome.ok else 0,
            uninstall_message=outcome.message, uninstalled_at=outcome.finished_at or now_iso(),
        )
        if record.get("session_id"):
            self.repo.update_session(record["session_id"], install_state="uninstalled")
        if record.get("device_id"):
            self.repo.log_operation("windows_uninstall", record.get("software_name"), outcome.message)
        return {"record_id": record_id, "outcome": outcome}

    # ------------------------------------------------------------ Android
    def install_apk(self, task_id: int, device_id: int, apk_path: str,
                    package_hint: str = "") -> dict[str, Any]:
        device = self.repo.get_device(device_id)
        if not device or device["platform"] != "Android":
            raise ValueError("请选择一台 Android 测试设备")
        if device.get("status") != "online":
            raise ValueError("该 Android 设备当前不在线，请先扫描/连接并授权")
        if detect_file_type(apk_path) != "apk":
            raise ValueError("Android 安装测试只支持 APK")
        session = self.ensure_session(task_id, device_id)
        client = self.devices.adb_client()
        installer = AndroidInstaller(client)
        sha = file_sha256(apk_path)
        record_id = self.repo.add_install({
            "session_id": session["id"], "device_id": device_id,
            "software_name": session.get("software_name") or Path(apk_path).stem,
            "file_path": apk_path, "file_type": "apk", "file_sha256": sha,
            "install_ok": 0, "install_message": "安装中…", "install_started_at": now_iso(),
        })
        self.repo.update_session(session["id"], install_state="installing")
        outcome: AndroidOutcome = installer.install(device["serial"], apk_path, package_hint)
        self.repo.update_install(
            record_id, install_ok=1 if outcome.ok else 0, install_message=outcome.message,
            install_finished_at=now_iso(), package_name=outcome.package,
        )
        state = "installed" if outcome.ok else "failed"
        session_note = f"包名：{outcome.package}" if outcome.package else "包名未自动识别，需手工填写"
        self.repo.update_session(session["id"], install_state=state, note=session_note)
        self.repo.update_task(task_id, install_state=state)
        self.repo.update_history_install(task_id, state, device.get("name"))
        self.repo.log_operation("apk_install", session.get("software_name"),
                                f"{'成功' if outcome.ok else '失败'} · {outcome.package or '包名未识别'}")
        return {"record_id": record_id, "outcome": outcome, "session": session}

    def launch_apk(self, record_id: int, package: str) -> dict[str, Any]:
        record = self._get_install(record_id)
        device = self.repo.get_device(record.get("device_id") or -1) or {}
        client = self.devices.adb_client()
        outcome = AndroidInstaller(client).launch(device.get("serial") or "", package)
        self.repo.update_install(
            record_id, launch_ok=1 if outcome.ok else 0, launch_message=outcome.message,
            launch_pid=outcome.pid,
        )
        if record.get("session_id"):
            self.repo.update_session(record["session_id"], note=f"启动检测：{outcome.message}")
        self.repo.log_operation("apk_launch", record.get("software_name"), outcome.message)
        return {"record_id": record_id, "outcome": outcome}

    def uninstall_apk(self, record_id: int, package: str) -> dict[str, Any]:
        record = self._get_install(record_id)
        device = self.repo.get_device(record.get("device_id") or -1) or {}
        client = self.devices.adb_client()
        outcome = AndroidInstaller(client).uninstall(device.get("serial") or "", package)
        self.repo.update_install(
            record_id, uninstall_ok=1 if outcome.ok else 0,
            uninstall_message=outcome.message, uninstalled_at=now_iso(),
        )
        if record.get("session_id"):
            self.repo.update_session(record["session_id"], install_state="uninstalled")
        self.repo.log_operation("apk_uninstall", record.get("software_name"), outcome.message)
        return {"record_id": record_id, "outcome": outcome}

    # ------------------------------------------------------------ 内部
    def _get_install(self, record_id: int) -> dict[str, Any]:
        row = self.repo.db.query_one("SELECT * FROM install_records WHERE id=?", (record_id,))
        if not row:
            raise ValueError(f"安装记录不存在：{record_id}")
        return dict(row)
