"""日志系统：滚动文件 + 控制台，并自动脱敏代理密码/密钥。"""
from __future__ import annotations

import logging
import logging.handlers
import re
import sys
from typing import Iterable

from app.config import LOG_PATH

_SECRET_VALUES: set[str] = set()
_MASK = "******"

# 常见敏感键值模式：password=xxx、pwd: xxx、scheme://user:pass@host
_PATTERNS = [
    re.compile(r"(?i)(password|passwd|pwd|auth|token|secret)\s*[=:]\s*(\S+)"),
    re.compile(r"(://[^:/@\s]+:)([^@\s]+)(@)"),
]


def register_secret(value: str | None) -> None:
    """登记需要脱敏的明文（代理密码等），日志中出现即被替换。"""
    if value and len(value) >= 2:
        _SECRET_VALUES.add(value)


def redact(text: str) -> str:
    if not text:
        return text
    for secret in _SECRET_VALUES:
        if secret and secret in text:
            text = text.replace(secret, _MASK)
    for pattern in _PATTERNS:
        if pattern.groups == 3:
            text = pattern.sub(lambda m: m.group(1) + _MASK + m.group(3), text)
        else:
            text = pattern.sub(lambda m: f"{m.group(1)}={_MASK}", text)
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        record.msg = redact(message)
        record.args = ()
        return True


def setup_logging(level: str = "INFO") -> logging.Logger:
    root = logging.getLogger()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    for handler in list(root.handlers):
        root.removeHandler(handler)

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")

    file_handler = logging.handlers.RotatingFileHandler(
        LOG_PATH, maxBytes=4 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    file_handler.addFilter(RedactFilter())
    root.addHandler(file_handler)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(fmt)
    console.addFilter(RedactFilter())
    root.addHandler(console)

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    return root


def set_log_level(level: str) -> None:
    logging.getLogger().setLevel(getattr(logging, level.upper(), logging.INFO))


def install_secrets(values: Iterable[str | None]) -> None:
    for value in values:
        register_secret(value)


class UILogHandler(logging.Handler):
    """把日志推送到界面（可选）。"""

    def __init__(self, callback):
        super().__init__()
        self.callback = callback

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.callback(self.format(record))
        except Exception:
            pass
