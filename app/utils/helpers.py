"""通用工具：格式化、文件名清洗、时间处理。"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

_INVALID_FILENAME_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')


def now_iso() -> str:
    """本地时间 ISO 字符串（秒级）。"""
    return datetime.now().replace(microsecond=0).isoformat(sep=" ")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_bytes(num: float | int | None) -> str:
    if not num or num <= 0:
        return "0 B"
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(num)
    idx = 0
    while size >= 1024 and idx < len(units) - 1:
        size /= 1024
        idx += 1
    if idx == 0:
        return f"{int(size)} B"
    return f"{size:.2f} {units[idx]}"


def format_speed(bps: float | None) -> str:
    if not bps or bps <= 0:
        return "-"
    return format_bytes(bps) + "/s"


def format_eta(remaining: float | None, speed: float | None) -> str:
    if remaining is None or remaining <= 0:
        return "-"
    if not speed or speed <= 0:
        return "-"
    seconds = int(remaining / speed)
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分 {seconds % 60} 秒"
    return f"{seconds // 3600} 小时 {(seconds % 3600) // 60} 分"


def format_percent(done: int, total: int) -> str:
    if not total:
        return "-"
    return f"{done * 100 / total:.1f}%"


def safe_filename(name: str, fallback: str = "download.bin") -> str:
    name = (name or "").strip()
    name = name.replace("\x00", "")
    name = _INVALID_FILENAME_CHARS.sub("_", name)
    name = unicodedata.normalize("NFC", name)
    # 去掉路径前缀，防止目录穿越
    name = Path(name).name
    if not name or name in {".", ".."}:
        name = fallback
    return name[:200]


def filename_from_url(url: str, fallback: str = "download.bin") -> str:
    try:
        path = url.split("?")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
    except Exception:
        path = ""
    from urllib.parse import unquote
    name = unquote(path)
    return safe_filename(name or fallback, fallback)


def unique_path(path: Path) -> Path:
    """若文件已存在，追加 (1)(2)… 后缀。"""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for i in range(1, 999):
        candidate = path.with_name(f"{stem} ({i}){suffix}")
        if not candidate.exists():
            return candidate
    return path


def humanize_error(exc: BaseException | str) -> str:
    text = str(exc) or exc.__class__.__name__
    low = text.lower()
    mapping = {
        "proxyerror": "代理连接失败（代理不可用或被拒绝）",
        "connecttimeout": "连接超时",
        "readtimeout": "读取超时",
        "connecterror": "无法建立连接",
        "socks": "SOCKS 代理握手失败",
        "certificate": "TLS 证书校验失败",
        "name or service not known": "域名解析失败",
        "getaddrinfo failed": "域名解析失败",
        "timed out": "请求超时",
        "407": "代理需要认证或认证失败",
        "403": "目标服务器拒绝访问（403）",
        "404": "目标地址不存在（404）",
        "connection reset": "连接被重置",
        "incomplete": "数据传输中断",
    }
    for key, value in mapping.items():
        if key in low:
            return f"{value}：{text}"
    return text
