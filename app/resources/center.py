"""资源中心：采样本机 CPU / 内存 / 磁盘，并计算当前允许启动的虚拟设备数量。

公式（规格书锁定，任何界面展示都必须来自同一处计算）：
    reserve  = max(4096, 0.25 * 总内存)
    per_dev  = profile.ram_mb + 500
    ram_cap  = floor((可用内存 - reserve) / per_dev)
    cpu_cap  = floor(0.75 * 逻辑核数 / profile.cores)
    disk_cap = floor((剩余磁盘GB - 20) / 2.5)
    allowed  = clamp(min(ram_cap, cpu_cap, disk_cap), 0, 设备管理上限)
"""
from __future__ import annotations

import logging
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

MANAGE_LIMIT_DEFAULT = 10


def _psutil():
    try:
        import psutil  # noqa: PLC0415

        return psutil
    except Exception as exc:  # noqa: BLE001
        logger.warning("psutil 不可用：%s", exc)
        return None


@dataclass
class ResourceSnapshot:
    ts: float = field(default_factory=time.time)
    ram_total_mb: int = 0
    ram_avail_mb: int = 0
    cpu_logical: int = 0
    cpu_load_pct: float = 0.0
    disk_free_gb: dict[str, float] = field(default_factory=dict)
    running_devices: int = 0
    running_sessions: int = 0
    allowed_running: int = 0
    blocker: str = ""

    def as_row(self) -> dict[str, Any]:
        import json

        return {
            "ram_total_mb": self.ram_total_mb,
            "ram_avail_mb": self.ram_avail_mb,
            "cpu_logical": self.cpu_logical,
            "cpu_load_pct": round(self.cpu_load_pct, 1),
            "disk_free_gb_json": json.dumps(self.disk_free_gb, ensure_ascii=False),
            "running_devices": self.running_devices,
            "running_sessions": self.running_sessions,
            "allowed_running": self.allowed_running,
            "blocker": self.blocker or None,
        }

    def summary(self) -> str:
        avail = f"{self.ram_avail_mb / 1024:.1f} GB" if self.ram_avail_mb else "?"
        total = f"{self.ram_total_mb / 1024:.1f} GB" if self.ram_total_mb else "?"
        disk = "、".join(f"{k}:{v:.0f}G" for k, v in self.disk_free_gb.items()) or "?"
        return (f"内存 {avail}/{total} · CPU {self.cpu_load_pct:.0f}%/{self.cpu_logical} 核 · "
                f"磁盘 {disk} · 设备 {self.running_devices} 台 / 允许 {self.allowed_running} 台")


@dataclass
class GateResult:
    allowed: int
    ram_cap: int
    cpu_cap: int
    disk_cap: int
    reserve_mb: int
    per_device_mb: int
    reason: str = ""

    @property
    def ok(self) -> bool:
        return self.allowed > 0

    def describe(self) -> str:
        return (f"允许 {self.allowed} 台（内存上限 {self.ram_cap} / CPU 上限 {self.cpu_cap} / "
                f"磁盘上限 {self.disk_cap}；预留 {self.reserve_mb} MB，单台 {self.per_device_mb} MB）"
                + (f"；{self.reason}" if self.reason else ""))


class ResourceCenter:
    def __init__(self, repo, project_root: str, manage_limit: int | None = None,
                 disk_path: str | None = None) -> None:
        self.repo = repo
        self.project_root = str(project_root)
        self._manage_limit = int(manage_limit or 0) or None
        self.disk_path = disk_path or str(Path(project_root).anchor or "C:\\")
        self._lock = threading.Lock()
        self.last: ResourceSnapshot = ResourceSnapshot()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------ 配置
    @property
    def manage_limit(self) -> int:
        if self._manage_limit:
            return self._manage_limit
        try:
            return int(self.repo.get_setting("device_manage_limit", MANAGE_LIMIT_DEFAULT) or MANAGE_LIMIT_DEFAULT)
        except Exception:  # noqa: BLE001
            return MANAGE_LIMIT_DEFAULT

    def reserve_mb(self, ram_total_mb: int) -> int:
        extra = 0
        try:
            extra = int(self.repo.get_setting("resource_reserve_mb", 0) or 0)
        except Exception:  # noqa: BLE001
            extra = 0
        return max(4096, int(ram_total_mb * 0.25)) + extra

    # ------------------------------------------------------------ 采样
    def sample(self, running_devices: int = 0, running_sessions: int = 0,
               profile_ram_mb: int | None = None, profile_cores: int | None = None) -> ResourceSnapshot:
        psutil = _psutil()
        snap = ResourceSnapshot()
        if psutil is not None:
            mem = psutil.virtual_memory()
            snap.ram_total_mb = int(mem.total / 1048576)
            snap.ram_avail_mb = int(mem.available / 1048576)
            snap.cpu_logical = psutil.cpu_count(logical=True) or 0
            try:
                snap.cpu_load_pct = float(psutil.cpu_percent(interval=0.3))
            except Exception:  # noqa: BLE001
                snap.cpu_load_pct = 0.0
        else:
            snap.ram_total_mb, snap.ram_avail_mb, snap.cpu_logical = _fallback_mem()
        for drive in self._drives():
            try:
                usage = shutil.disk_usage(drive)
                snap.disk_free_gb[drive] = round(usage.free / 1073741824, 1)
            except OSError:
                continue
        snap.running_devices = int(running_devices)
        snap.running_sessions = int(running_sessions)
        gate = self.gate(snap, profile_ram_mb, profile_cores)
        snap.allowed_running = gate.allowed
        snap.blocker = gate.reason
        with self._lock:
            self.last = snap
        return snap

    def _drives(self) -> list[str]:
        drive = Path(self.disk_path)
        root = drive.anchor or "C:\\"
        drives = [root]
        if Path(self.project_root).anchor and Path(self.project_root).anchor != root:
            drives.append(Path(self.project_root).anchor)
        return drives

    # ------------------------------------------------------------ 闸门
    def gate(self, snap: ResourceSnapshot, profile_ram_mb: int | None = None,
             profile_cores: int | None = None) -> GateResult:
        ram_mb = int(profile_ram_mb or self._setting_int("device_ram_mb_default", 2048))
        cores = max(1, int(profile_cores or self._setting_int("device_cores_default", 2)))
        reserve = self.reserve_mb(snap.ram_total_mb)
        per_dev = ram_mb + 500
        ram_cap = max(0, (snap.ram_avail_mb - reserve) // per_dev)
        cpu_cap = max(0, int(0.75 * max(1, snap.cpu_logical) / cores))
        free_gb = min(snap.disk_free_gb.values()) if snap.disk_free_gb else 0.0
        disk_cap = max(0, int((free_gb - 20) / 2.5))
        allowed = min(ram_cap, cpu_cap, disk_cap, self.manage_limit)
        reason = ""
        if disk_cap == 0 and free_gb:
            reason = f"磁盘剩余 {free_gb:.0f} GB 不足（需 > 20 GB）"
        elif ram_cap == 0:
            reason = f"可用内存 {snap.ram_avail_mb} MB 不足（预留 {reserve} MB + 单台 {per_dev} MB）"
        elif cpu_cap == 0:
            reason = "CPU 逻辑核数不足"
        return GateResult(max(0, allowed), ram_cap, cpu_cap, disk_cap, reserve, per_dev, reason)

    def _setting_int(self, key: str, default: int) -> int:
        try:
            return int(self.repo.get_setting(key, default) or default)
        except Exception:  # noqa: BLE001
            return default

    # ------------------------------------------------------------ 排队与后台采样
    def can_start(self, running_devices: int, profile_ram_mb: int | None = None,
                  profile_cores: int | None = None) -> tuple[bool, str, ResourceSnapshot]:
        snap = self.sample(running_devices, 0, profile_ram_mb, profile_cores)
        gate = self.gate(snap, profile_ram_mb, profile_cores)
        if gate.allowed <= 0:
            return False, gate.describe(), snap
        if running_devices >= gate.allowed:
            return False, f"资源闸门：最多同时运行 {gate.allowed} 台，当前已运行 {running_devices} 台，请等待或停止其它设备", snap
        return True, gate.describe(), snap

    def start_sampler(self, interval: int | None = None,
                       running_devices: Callable[[], int] | None = None) -> None:
        if self._thread and self._thread.is_alive():
            return
        sec = int(interval or self._setting_int("resource_sample_sec", 3))
        self._stop.clear()

        def loop() -> None:
            while not self._stop.wait(max(2, sec)):
                try:
                    running = running_devices() if running_devices else 0
                    snap = self.sample(running)
                    try:
                        self.repo.add_resource_snapshot(snap.as_row())
                    except Exception as exc:  # noqa: BLE001
                        logger.debug("写入资源快照失败：%s", exc)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("资源采样异常：%s", exc)

        self._thread = threading.Thread(target=loop, name="resource-sampler", daemon=True)
        self._thread.start()

    def stop_sampler(self) -> None:
        self._stop.set()

    def recent(self, limit: int = 60) -> list[dict[str, Any]]:
        try:
            return self.repo.list_resource_snapshots(limit)
        except Exception:  # noqa: BLE001
            return []


def _fallback_mem() -> tuple[int, int, int]:
    """没有 psutil 时的兜底（Windows 用 GlobalMemoryStatusEx）。"""
    try:
        import ctypes

        class _MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        stat = _MEMORYSTATUSEX()
        stat.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
            import os

            return (int(stat.ullTotalPhys / 1048576), int(stat.ullAvailPhys / 1048576),
                    os.cpu_count() or 0)
    except Exception:  # noqa: BLE001
        pass
    return 0, 0, 0
