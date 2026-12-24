"""开机自启动设置（HKCU Run 键，仅当前用户）。"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

from app.config import APP_NAME_EN, BASE_DIR

logger = logging.getLogger(__name__)

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def _command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{Path(sys.executable).resolve()}"'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    interpreter = pythonw if pythonw.exists() else Path(sys.executable)
    entry = BASE_DIR / "main.py"
    return f'"{interpreter.resolve()}" "{entry.resolve()}"'


def set_autostart(enabled: bool) -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME_EN, 0, winreg.REG_SZ, _command())
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME_EN)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        logger.exception("设置开机启动失败")
        return False


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            winreg.QueryValueEx(key, APP_NAME_EN)
        return True
    except OSError:
        return False
