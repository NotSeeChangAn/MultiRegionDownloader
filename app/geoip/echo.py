"""出口 IP 探测：直连探测与经代理探测（含延迟测量、IPv4/IPv6、可配置端点）。

设计要点
- 端点列表可配置（设置项 ``echo_endpoints`` / ``leak_check_endpoints``），
  不再把单一站点当作唯一依据；
- 同时识别 IPv4 与 IPv6：IPv6-only 出口不再被误判成“代理不可用”，
  而是明确区分 ``unavailable``（连不上）与 ``unparsable``（连上了但读不出地址）；
- 探测客户端一律 ``trust_env=False``，绝不读取系统代理。
"""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import time

import httpx

from app.config import USER_AGENT
from app.utils.helpers import humanize_error

logger = logging.getLogger(__name__)

_IPV4 = re.compile(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")
_IPV6_CANDIDATE = re.compile(r"[0-9a-fA-F:]{4,45}")

# (名称, URL, 解析方式)
ECHO_ENDPOINTS: list[tuple[str, str, str]] = [
    ("ip-api.com", "http://ip-api.com/json/?fields=status,query,country,regionName,city", "json"),
    ("ipify", "https://api.ipify.org?format=json", "json"),
    ("ipinfo.io", "https://ipinfo.io/json", "json"),
    ("ipapi.co", "https://ipapi.co/json/", "json"),
    ("ipify-v6", "https://api6.ipify.org?format=json", "json"),
]

LEAK_ENDPOINTS: list[str] = [
    "https://httpbin.org/headers",
    "https://postman-echo.com/headers",
]

_BASE_HEADERS = {"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"}

# 错误分类：让上层能区分“代理坏了”和“读不出地址”
ERR_UNREACHABLE = "unreachable"
ERR_HTTP = "http_error"
ERR_UNPARSABLE = "unparsable"
ERR_NO_ENDPOINT = "no_endpoint"


def parse_ip(text: str) -> tuple[str | None, int | None]:
    """从任意文本里提取一个合法 IP，返回 ``(ip, version)``。"""
    text = (text or "").strip()
    match = _IPV4.search(text)
    if match:
        candidate = match.group(1)
        try:
            ipaddress.IPv4Address(candidate)
        except ValueError:
            pass
        else:
            return candidate, 4
    for candidate in _IPV6_CANDIDATE.findall(text):
        candidate = candidate.strip("[]")
        if candidate.count(":") < 2:
            continue
        try:
            parsed = ipaddress.IPv6Address(candidate)
        except ValueError:
            continue
        # 排除 IPv4 映射地址（::ffff:1.2.3.4），它本质是 v4 出口
        if parsed.ipv4_mapped:
            return str(parsed.ipv4_mapped), 4
        return str(parsed), 6
    return None, None


def _parse_echo(text: str) -> tuple[str | None, int | None]:
    text = (text or "").strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        for key in ("query", "ip", "origin", "IPv4", "IPv6"):
            value = data.get(key)
            if isinstance(value, str):
                ip, version = parse_ip(value)
                if ip:
                    return ip, version
    return parse_ip(text)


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


def build_endpoints(raw: str | None) -> list[tuple[str, str, str]] | None:
    """把设置项里的逗号分隔 URL 转成端点列表；为空返回 None（用默认）。"""
    if not raw:
        return None
    items: list[tuple[str, str, str]] = []
    for chunk in str(raw).replace("\n", ",").split(","):
        url = chunk.strip()
        if not url.startswith(("http://", "https://")):
            continue
        items.append((f"custom-{len(items) + 1}", url, "json"))
    return items or None


def build_leak_endpoints(raw: str | None) -> list[str]:
    if not raw:
        return list(LEAK_ENDPOINTS)
    items = [chunk.strip() for chunk in str(raw).replace("\n", ",").split(",")]
    return [u for u in items if u.startswith(("http://", "https://"))] or list(LEAK_ENDPOINTS)


def probe_exit_ip(
    proxy_url: str | None,
    timeout: float = 10.0,
    endpoints: list[tuple[str, str, str]] | None = None,
) -> dict:
    """探测出口 IP。

    返回 ``{ok, ip, ip_version, latency_ms, endpoint, error, error_kind}``。
    ``ok=False`` 时用 ``error_kind`` 区分：
    - ``unreachable``：所有端点都连不上（代理/网络问题）
    - ``unparsable``：连上了但读不出 IP（例如回显格式变化）
    - ``http_error``：端点返回 4xx/5xx
    """
    endpoints = endpoints or ECHO_ENDPOINTS
    errors: list[tuple[str, str]] = []          # (kind, message)
    for name, url, _kind in endpoints:
        started = time.perf_counter()
        try:
            with _make_client(proxy_url, timeout) as client:
                response = client.get(url)
                elapsed_ms = int((time.perf_counter() - started) * 1000)
                if response.status_code >= 400:
                    errors.append((ERR_HTTP, f"{name} 返回 HTTP {response.status_code}"))
                    continue
                ip, version = _parse_echo(response.text)
                if ip:
                    return {
                        "ok": True, "ip": ip, "ip_version": version,
                        "latency_ms": elapsed_ms, "endpoint": name,
                        "error": None, "error_kind": None,
                    }
                errors.append((ERR_UNPARSABLE, f"{name} 返回内容无法解析"))
        except Exception as exc:
            message = humanize_error(exc)
            errors.append((ERR_UNREACHABLE, f"{name}：{message}"))
            logger.debug("出口 IP 探测失败（%s）：%s", name, message)

    if not errors:
        return {"ok": False, "ip": None, "ip_version": None, "latency_ms": None,
                "endpoint": None, "error": "未配置任何探测端点", "error_kind": ERR_NO_ENDPOINT}

    # 有任何一个端点“连上了但读不出” → 归类 unparsable，避免把好代理判死
    kinds = {kind for kind, _ in errors}
    if ERR_UNPARSABLE in kinds:
        error_kind = ERR_UNPARSABLE
    elif ERR_HTTP in kinds and ERR_UNREACHABLE not in kinds:
        error_kind = ERR_HTTP
    else:
        error_kind = ERR_UNREACHABLE
    summary = errors[0][1] if len(errors) == 1 else f"{errors[0][1]} 等 {len(errors)} 个端点失败"
    return {"ok": False, "ip": None, "ip_version": None, "latency_ms": None,
            "endpoint": None, "error": summary, "error_kind": error_kind}


def get_direct_public_ip(timeout: float = 8.0,
                         endpoints: list[tuple[str, str, str]] | None = None) -> dict:
    """本机直连出口公网 IP（不经过任何代理）。"""
    return probe_exit_ip(None, timeout, endpoints=endpoints)


def check_leak_headers(
    proxy_url: str,
    timeout: float = 10.0,
    endpoints: list[str] | None = None,
) -> list[str]:
    """检查代理是否把真实客户端信息泄漏给目标（透明代理特征之一）。"""
    leaks, _errors = check_leak_headers_detail(proxy_url, timeout, endpoints)
    return leaks


def check_leak_headers_detail(
    proxy_url: str,
    timeout: float = 10.0,
    endpoints: list[str] | None = None,
) -> tuple[list[str], list[str]]:
    """返回 ``(泄漏头列表, 探测失败信息)``，避免“全端点失败被当成没有泄漏”。"""
    leaks: list[str] = []
    failures: list[str] = []
    for url in (endpoints or LEAK_ENDPOINTS):
        try:
            with _make_client(proxy_url, timeout) as client:
                response = client.get(url)
                if response.status_code >= 400:
                    failures.append(f"{url} 返回 HTTP {response.status_code}")
                    continue
                text = response.text.lower()
        except Exception as exc:
            failures.append(f"{url}：{humanize_error(exc)}")
            continue
        for header in ("x-forwarded-for", "x-real-ip", "via", "forwarded"):
            if header in text and header not in leaks:
                leaks.append(header)
        if leaks:
            break
    return leaks, failures
