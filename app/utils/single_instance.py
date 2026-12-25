"""单实例互斥：避免两个进程同时操作同一个 SQLite 库。

Windows 使用命名互斥体（CreateMutexW）；其它平台退化为本地锁文件。
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path

MUTEX_NAME = "Global\\MultiRegionDownloader_SingleInstance_v1"


class SingleInstance:
    def __init__(self, name: str = MUTEX_NAME, lock_dir: Path | None = None) -> None:
        self.name = name
        self._handle = None
        self._lock_file = None
        self._lock_path = (lock_dir or Path(tempfile.gettempdir())) / "MultiRegionDownloader.lock"

    # ------------------------------------------------------------ 获取
    def acquire(self) -> bool:
        if os.name == "nt":
            return self._acquire_windows()
        return self._acquire_file()

    def _acquire_windows(self) -> bool:
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateMutexW.argtypes = [wintypes.LPCVOID, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CreateMutexW.restype = wintypes.HANDLE
            handle = kernel32.CreateMutexW(None, True, self.name)
            already = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
            if not handle:
                return self._acquire_file()
            if already:
                kernel32.CloseHandle(handle)
                return False
            self._handle = handle
            return True
        except Exception:
            return self._acquire_file()

    def _acquire_file(self) -> bool:
        path = self._lock_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle = open(path, "a+")
        except OSError:
            return True  # 无法创建锁文件时宁可不拦，也不阻塞启动
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except Exception:
            handle.close()
            return False
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()
        self._lock_file = handle
        return True

    # ------------------------------------------------------------ 释放
    def release(self) -> None:
        if self._handle is not None:
            try:
                import ctypes

                ctypes.WinDLL("kernel32").CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None
        if self._lock_file is not None:
            try:
                if os.name == "nt":
                    import msvcrt

                    self._lock_file.seek(0)
                    msvcrt.locking(self._lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
            try:
                self._lock_file.close()
            except Exception:
                pass
            self._lock_file = None
