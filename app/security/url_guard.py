"""URL / 代理地址安全校验（防 SSRF、防代理 URL 注入）。"""
from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import quote, urlsplit, urlunsplit

ALLOWED_TARGET_SCHEMES = {"http", "https"}
ALLOWED_PROXY_SCHEMES = {"http", "https", "socks5", "socks5h"}

_BLOCKED_HOSTS = {
    "localhost", "localhost.localdomain", "ip6-localhost", "metadata.google.internal",
    "metadata", "instance-data", "100.100.100.200",
}
_BAD_CHARS = re.compile(r"[\r\n\t\x00]")
_HOST_RE = re.compile(r"^[A-Za-z0-9\-._~%\[\]:]+$")


class SecurityError(Exception):
    """安全校验失败。"""


def _is_private_address(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_reserved or addr.is_multicast or addr.is_unspecified
    )


def resolve_host_ips(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise SecurityError(f"域名无法解析：{host}") from exc
    ips: list[str] = []
    for info in infos:
        ip = info[4][0]
        if ip not in ips:
            ips.append(ip)
    return ips


def check_target_url(url: str, allow_private: bool = False) -> str:
    """校验下载目标 URL，返回规范化后的 URL；不合规抛出 SecurityError。"""
    url = (url or "").strip()
    if not url:
        raise SecurityError("下载地址不能为空")
    if len(url) > 4096:
        raise SecurityError("下载地址过长")
    if _BAD_CHARS.search(url):
        raise SecurityError("下载地址包含非法控制字符")

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in ALLOWED_TARGET_SCHEMES:
        raise SecurityError(f"仅支持 http/https 下载地址（当前：{scheme or '空'}）")
    if parts.username or parts.password:
        raise SecurityError("下载地址不应包含账号密码，请改用代理认证")
    host = parts.hostname
    if not host:
        raise SecurityError("下载地址缺少主机名")
    if _BAD_CHARS.search(host) or not _HOST_RE.match(host):
        raise SecurityError(f"主机名包含非法字符：{host}")
    if parts.port is not None and not (0 < parts.port < 65536):
        raise SecurityError("端口不合法")

    if allow_private:
        return urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, parts.fragment))

    if host.lower() in _BLOCKED_HOSTS:
        raise SecurityError("禁止访问本机或内网管理地址")
    try:
        literal_ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if _is_private_address(str(literal_ip)):
            raise SecurityError(f"禁止访问内网/保留地址：{literal_ip}")
    else:
        ips = resolve_host_ips(host)
        private = [ip for ip in ips if _is_private_address(ip)]
        if private:
            raise SecurityError(f"该域名解析到内网/保留地址（{private[0]}），已阻止访问")

    return urlunsplit((scheme, parts.netloc, parts.path or "/", parts.query, parts.fragment))


def check_proxy_endpoint(host: str, port: int) -> None:
    host = (host or "").strip()
    if not host or _BAD_CHARS.search(host):
        raise SecurityError("代理地址不合法")
    if not _HOST_RE.match(host):
        raise SecurityError(f"代理地址包含非法字符：{host}")
    if not (0 < int(port) < 65536):
        raise SecurityError("代理端口需在 1-65535 之间")


def build_proxy_url(protocol: str, host: str, port: int, username: str | None, password: str | None) -> str:
    """构造代理 URL。

    SOCKS5 统一使用 socks5h（由代理端解析域名），避免本机 DNS 泄漏。
    """
    protocol = protocol.lower()
    if protocol not in ALLOWED_PROXY_SCHEMES:
        raise SecurityError(f"不支持的代理协议：{protocol}")
    check_proxy_endpoint(host, port)
    scheme = "socks5h" if protocol in {"socks5", "socks5h"} else protocol
    host_part = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if username:
        user = quote(username, safe="")
        pwd = quote(password or "", safe="")
        auth = f"{user}:{pwd}@"
    else:
        auth = ""
    return f"{scheme}://{auth}{host_part}:{int(port)}"


def mask_proxy_url(url: str) -> str:
    if "@" not in url:
        return url
    head, tail = url.rsplit("@", 1)
    scheme, _, _rest = head.partition("://")
    return f"{scheme}://******@{tail}"
