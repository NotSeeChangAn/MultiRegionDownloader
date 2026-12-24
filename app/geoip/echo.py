"""出口 IP 探测：直连探测与经代理探测（含延迟测量）。

探测端点均为公开的 IP 回显服务，返回值即「目标服务器实际看到的来源 IP」，
因此可用作代理真实出口 IP 的证据。
"""
from __future__ import annotations

import json
import logging
import re
import time

import httpx

from app.config import USER_AGENT
from app.utils.helpers import humanize_error

logger = logging.getLogger(__name__)

_IPV4 = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")

# (名称, URL, 解析方式)
ECHO_ENDPOINTS: list[tuple[str, str, str]] = [
    ("ip-api.com", "http://ip-api.com/json/?fields=status,query,country,regionName,city", "ip-api"),
    ("ipify", "https://api.ipify.org?format=json", "ipify"),
    ("ipinfo.io", "https://ipinfo.io/json", "ipinfo"),
    ("ipapi.co", "https://ipapi.co/json/", "ipapi"),
]

_BASE_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}


def _parse_echo(text: str, kind: str) -> str | None:
    text = (text or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        for key in ("query", "ip", "origin"):
            value = data.get(key)
            if isinstance(value, str):
                match = _IPV4.search(value)
                if match:
                    return match.group(1)
    if kind == "ip-api" and data is None:
        return None
    match = _IPV4.search(text)
    return match.group(1) if match else None


def _make_client(proxy_url: str | None, timeout: float) -> httpx.Client:
    kwargs = dict(
        timeout=httpx.Timeout(timeout, connect=min(timeout, 8.0)),
        trust_env=False,               # 关键：不允许读取系统/环境代理，避免绕过指定代理
        follow_redirects=False,
        headers=_BASE_HEADERS,
        verify=True,
    )
    if proxy_url:
        kwargs["proxy"] = proxy_url
    return httpx.Client(**kwargs)


def probe_exit_ip(proxy_url: str | None, timeout: float = 10.0, endpoints: list[tuple[str, str, str]] | None = None) -> dict:
    """探测出口 IP。返回 {ok, ip, latency_ms, endpoint, error}。"""
    endpoints = endpoints or ECHO_ENDPOINTS
    last_error = "所有探测端点均不可用"
    for name, url, kind in endpoints:
        started = time.perf_counter()
        try:
            with _make_client(proxy_url, timeout) as client:
                response = client.get(url)
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                if response.status_code >= 400:
                    last_error = f"{name} 返回 HTTP {response.status_code}"
                    continue
                ip = _parse_echo(response.text, kind)
                if ip:
                    return {"ok": True, "ip": ip, "latency_ms": elapsed_ms, "endpoint": name, "error": None}
                last_error = f"{name} 返回内容无法解析"
        except Exception as exc:
            last_error = f"{name}：{humanize_error(exc)}"
            logger.debug("出口 IP 探测失败（%s）：%s", name, last_error)
    return {"ok": False, "ip": None, "latency_ms": None, "endpoint": None, "error": last_error}


def get_direct_public_ip(timeout: float = 8.0) -> dict:
    """本机直连出口公网 IP（不经过任何代理）。"""
    return probe_exit_ip(None, timeout)


def check_leak_headers(proxy_url: str, timeout: float = 10.0) -> list[str]:
    """检查代理是否把真实客户端信息泄漏给目标（透明代理特征之一）。"""
    try:
        with _make_client(proxy_url, timeout) as client:
            response = client.get("http://httpbin.org/headers")
            if response.status_code >= 400:
                return []
            text = response.text
    except Exception:
        return []
    leaks: list[str] = []
    for header in ("X-Forwarded-For", "X-Real-IP", "Via", "Forwarded"):
        if header.lower() in text.lower():
            leaks.append(header)
    return leaks
