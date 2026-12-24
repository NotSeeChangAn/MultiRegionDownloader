"""代理文本解析：支持多种常见导入格式，并做严格格式过滤。

支持：
  1.2.3.4:8080
  1.2.3.4:8080:用户名:密码
  用户名:密码@1.2.3.4:8080
  http://1.2.3.4:8080
  socks5://用户名:密码@1.2.3.4:1080
  1.2.3.4:8080|CN / 1.2.3.4:8080 # 备注
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from app.config import PROTOCOLS
from app.security.url_guard import SecurityError, check_proxy_endpoint

_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9\-._]*[A-Za-z0-9])?$")
_PORT_RE = re.compile(r"^\d{1,5}$")
_COUNTRY_LABEL = re.compile(r"^[A-Za-z]{2,3}$")


class ProxyParseError(ValueError):
    pass


@dataclass
class ParsedProxy:
    host: str
    port: int
    protocol: str
    username: str | None = None
    password: str | None = None
    label: str | None = None

    def key(self) -> tuple[str, int, str]:
        return (self.host.lower(), self.port, self.protocol)


def _clean(line: str) -> str:
    line = line.strip().lstrip("\ufeff")
    line = line.split(" #")[0].split("\t#")[0]
    line = line.split("|")[0]
    return line.strip()


def _normalize_protocol(value: str | None, default: str | None) -> str:
    value = (value or "").lower()
    if value in {"socks5h", "socks"}:
        return "socks5"
    if value in PROTOCOLS:
        return value
    if value:
        raise ProxyParseError(f"不支持的协议：{value}")
    if default in PROTOCOLS:
        return default
    return "http"


def parse_line(line: str, default_protocol: str | None = None) -> ParsedProxy:
    raw = _clean(line)
    if not raw or raw.startswith("#") or raw.startswith("//"):
        raise ProxyParseError("空行或注释")

    if "://" in raw:
        parts = urlsplit(raw)
        protocol = _normalize_protocol(parts.scheme, default_protocol)
        host = parts.hostname or ""
        if not parts.port:
            raise ProxyParseError(f"缺少端口：{raw}")
        username = unquote(parts.username) if parts.username else None
        password = unquote(parts.password) if parts.password else None
        _validate(host, parts.port, protocol)
        return ParsedProxy(host, int(parts.port), protocol, username, password)

    if "@" in raw:
        auth, endpoint = raw.rsplit("@", 1)
        host, port = _split_endpoint(endpoint, raw)
        if ":" in auth:
            username, password = auth.split(":", 1)
        else:
            username, password = auth, None
        _validate(host, port, _normalize_protocol(None, default_protocol))
        return ParsedProxy(host, port, _normalize_protocol(None, default_protocol),
                           username or None, password)

    fields = [f.strip() for f in raw.split(":") if f.strip()]
    if len(fields) == 2:
        host, port = fields
        protocol = _normalize_protocol(None, default_protocol)
        _validate(host, port, protocol)
        return ParsedProxy(host, int(port), protocol)
    if len(fields) == 3 and _COUNTRY_LABEL.match(fields[2]) and not _PORT_RE.match(fields[2]):
        host, port, label = fields
        protocol = _normalize_protocol(None, default_protocol)
        _validate(host, port, protocol)
        return ParsedProxy(host, int(port), protocol, label=label.upper())
    if len(fields) == 4:
        host, port, username, password = fields
        protocol = _normalize_protocol(None, default_protocol)
        _validate(host, port, protocol)
        return ParsedProxy(host, int(port), protocol, username, password)
    raise ProxyParseError(f"无法识别的格式：{raw[:80]}")


def _split_endpoint(text: str, raw: str) -> tuple[str, str]:
    if ":" not in text:
        raise ProxyParseError(f"缺少端口：{raw[:80]}")
    host, _, port = text.rpartition(":")
    if not host:
        raise ProxyParseError(f"缺少主机：{raw[:80]}")
    return host, port


def _validate(host: str, port: str | int, protocol: str) -> None:
    host = (host or "").strip()
    if not host or not _HOST_RE.match(host):
        raise ProxyParseError(f"主机地址不合法：{host}")
    try:
        port_int = int(port)
    except (TypeError, ValueError):
        raise ProxyParseError(f"端口不合法：{port}") from None
    try:
        check_proxy_endpoint(host, port_int)
    except SecurityError as exc:
        raise ProxyParseError(str(exc)) from exc


def parse_many(lines: list[str], default_protocol: str | None = None) -> tuple[list[ParsedProxy], list[tuple[str, str]]]:
    """批量解析，返回（有效列表（已去重）, 错误列表）。"""
    valid: list[ParsedProxy] = []
    errors: list[tuple[str, str]] = []
    seen: set[tuple[str, int, str]] = set()
    for line in lines:
        try:
            parsed = parse_line(line, default_protocol)
        except ProxyParseError as exc:
            if line.strip() and not line.strip().startswith("#"):
                errors.append((line.strip()[:120], str(exc)))
            continue
        if parsed.key() in seen:
            continue
        seen.add(parsed.key())
        valid.append(parsed)
    return valid, errors


def format_export(node, include_auth: bool = True) -> str:
    if include_auth and node.username:
        return f"{node.protocol}://{node.username}:{node.password or ''}@{node.host}:{node.port}"
    if node.username:
        return f"{node.host}:{node.port}:{node.username}:{node.password or ''}"
    return f"{node.host}:{node.port}"
