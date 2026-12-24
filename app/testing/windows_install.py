"""Windows 安装测试：EXE / MSI 安装、进程监测、启动检测、卸载测试。

只启动用户明确确认过的本地安装程序；不静默安装、不绕过 Windows 安全提示、
不自动执行下载得到的文件（必须由用户在界面上确认）。
"""
from __future__ import annotations

import hashlib
import logging
import os
import shlex
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

INSTALL_TIMEOUT_SEC = 900
UNINSTALL_TIMEOUT_SEC = 300
LAUNCH_GRACE_SEC = 3.0


def split_args(text: str) -> list[str]:
    """按平台拆分参数：Windows 下保留反斜杠路径，不把 \\ 当转义符。"""
    if not text.strip():
        return []
    if os.name == "nt":
        return [token.strip('"') for token in shlex.split(text, posix=False)]
    return shlex.split(text)


def file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def detect_file_type(path: str | Path) -> str:
    suffix = Path(path).suffix.lower()
    if suffix == ".exe":
        return "exe"
    if suffix == ".msi":
        return "msi"
    if suffix == ".apk":
        return "apk"
    return "other"


def file_version(path: str | Path, timeout_sec: float = 15.0) -> str:
    """尽力读取 EXE 版本资源，只读文件、不执行它；读不到返回空串。"""
    if os.name != "nt" or detect_file_type(path) != "exe":
        return ""
    import ctypes
    from ctypes import wintypes

    target = str(Path(path))
    version = ctypes.windll.version
    handle = wintypes.DWORD(0)
    size = version.GetFileVersionInfoSizeW(target, ctypes.byref(handle))
    if not size:
        return ""
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(target, 0, size, buffer):
        return ""
    pointer = ctypes.c_void_p()
    length = ctypes.c_uint()
    if not version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        return ""
    if not pointer.value or length.value < 16:
        return ""

    class FixedFileInfo(ctypes.Structure):
        _fields_ = [
            ("signature", wintypes.DWORD), ("strucVersion", wintypes.DWORD),
            ("fileVersionMS", wintypes.DWORD), ("fileVersionLS", wintypes.DWORD),
            ("productVersionMS", wintypes.DWORD), ("productVersionLS", wintypes.DWORD),
        ]

    info = ctypes.cast(pointer, ctypes.POINTER(FixedFileInfo)).contents
    parts = (
        info.fileVersionMS >> 16, info.fileVersionMS & 0xFFFF,
        info.fileVersionLS >> 16, info.fileVersionLS & 0xFFFF,
    )
    if not any(parts):
        return ""
    return ".".join(str(p) for p in parts)


@dataclass
class InstallOutcome:
    ok: bool
    message: str
    pid: int | None = None
    exit_code: int | None = None
    started_at: str = ""
    finished_at: str = ""
    timed_out: bool = False
    extra: dict = field(default_factory=dict)


class WindowsInstaller:
    """安装器封装；调用前必须由 UI 让用户确认。"""

    def install(self, path: str, extra_args: str = "", timeout: int = INSTALL_TIMEOUT_SEC) -> InstallOutcome:
        target = Path(path)
        if not target.exists():
            return InstallOutcome(False, f"文件不存在：{path}")
        ftype = detect_file_type(target)
        if ftype == "exe":
            cmd = [str(target)] + split_args(extra_args)
        elif ftype == "msi":
            cmd = ["msiexec", "/i", str(target)] + split_args(extra_args)
        else:
            return InstallOutcome(False, "只支持 EXE / MSI 安装测试")
        started = _now()
        try:
            proc = subprocess.Popen(cmd, shell=False)
        except OSError as exc:
            return InstallOutcome(False, f"无法启动安装程序：{exc}", started_at=started, finished_at=_now())
        deadline = time.monotonic() + timeout
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.5)
        timed_out = proc.poll() is None
        code = proc.poll()
        if timed_out:
            return InstallOutcome(
                False, f"安装进程超过 {timeout} 秒仍未结束（PID {proc.pid}），请在安装完成后手动确认结果",
                pid=proc.pid, timed_out=True, started_at=started, finished_at=_now(),
            )
        ok = code == 0
        message = f"安装进程结束，退出码 {code}" + ("" if ok else "（非 0 表示安装未成功或被取消）")
        return InstallOutcome(ok, message, pid=proc.pid, exit_code=code, started_at=started, finished_at=_now())

    def launch(self, path: str, grace: float = LAUNCH_GRACE_SEC) -> InstallOutcome:
        target = Path(path)
        if not target.exists():
            return InstallOutcome(False, f"启动目标不存在：{path}")
        started = _now()
        try:
            proc = subprocess.Popen([str(target)], shell=False)
        except OSError as exc:
            return InstallOutcome(False, f"无法启动程序：{exc}", started_at=started, finished_at=_now())
        time.sleep(max(1.0, grace))
        alive = proc.poll() is None
        code = proc.poll()
        message = (
            f"程序已启动并保持运行（PID {proc.pid}）" if alive else
            f"程序启动后已退出，退出码 {code}（可能是安装器/单次工具，或启动失败）"
        )
        return InstallOutcome(alive, message, pid=proc.pid, exit_code=code,
                              started_at=started, finished_at=_now())

    def uninstall(self, path: str, extra_args: str = "", timeout: int = UNINSTALL_TIMEOUT_SEC) -> InstallOutcome:
        target = Path(path)
        if not target.exists():
            return InstallOutcome(False, f"卸载程序不存在：{path}")
        cmd = [str(target)] + split_args(extra_args)
        started = _now()
        try:
            proc = subprocess.Popen(cmd, shell=False)
        except OSError as exc:
            return InstallOutcome(False, f"无法启动卸载程序：{exc}", started_at=started, finished_at=_now())
        deadline = time.monotonic() + timeout
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.5)
        code = proc.poll()
        if code is None:
            return InstallOutcome(False, f"卸载进程超过 {timeout} 秒未结束", pid=proc.pid,
                                  timed_out=True, started_at=started, finished_at=_now())
        return InstallOutcome(code == 0, f"卸载进程结束，退出码 {code}", pid=proc.pid, exit_code=code,
                              started_at=started, finished_at=_now())


def _now() -> str:
    from app.utils.helpers import now_iso
    return now_iso()

