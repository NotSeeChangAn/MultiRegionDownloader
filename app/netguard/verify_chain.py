"""双段出口验证：① 直连上游代理取出口 ② 经本地网关取出口，两段必须一致。

为什么必须两段
- 只验证上游代理，证明不了「客户端确实走了这个代理」（网关可能没生效）
- 只验证网关，证明不了「网关后面接的确实是期望的那个上游」
- 两段一致，才能把「浏览器/设备看到的出口」与「租约声明的出口」绑定起来

任何一段失败一律 fail-closed：返回 ``ok=False``，调用方必须阻断，不允许直连。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from app.core.region import MatchResult, RegionQuery, match_geo
from app.geoip.echo import (
    build_endpoints,
    build_leak_endpoints,
    check_leak_headers_detail,
    probe_exit_ip,
)
from app.geoip.model import GeoInfo
from app.geoip.service import GeoService

logger = logging.getLogger(__name__)


@dataclass
class ChainResult:
    ok: bool
    exit_ip: str | None = None
    ip_version: int | None = None
    geo: GeoInfo | None = None
    region: MatchResult | None = None
    error: str | None = None
    warning: str | None = None
    stage_direct: dict[str, Any] = field(default_factory=dict)
    stage_gateway: dict[str, Any] = field(default_factory=dict)
    leak_headers: list[str] = field(default_factory=list)
    leak_checked: bool = False

    def geo_text(self) -> str:
        return self.geo.text() if self.geo else "未知"


def gateway_proxy_url(port: int, host: str = "127.0.0.1") -> str:
    return f"http://{host}:{port}"


def probe_via(proxy_url: str | None, repo, timeout: float | None = None) -> dict[str, Any]:
    endpoints = build_endpoints(repo.get_setting("echo_endpoints", ""))
    timeout = timeout or float(repo.get_int("proxy_test_timeout_sec", 10))
    return probe_exit_ip(proxy_url, timeout=timeout, endpoints=endpoints)


def verify_chain(
    *,
    lease,
    gateway_port: int,
    repo,
    geo: GeoService,
    query: RegionQuery | None = None,
    check_leak: bool = False,
    timeout: float | None = None,
    gateway_host: str = "127.0.0.1",
) -> ChainResult:
    """完整两段验证。``lease.proxy_url`` 是上游代理地址。"""
    stage_a = probe_via(lease.proxy_url, repo, timeout)
    if not stage_a.get("ok"):
        return ChainResult(False, error=f"上游直连段失败：{stage_a.get('error')}",
                           stage_direct=stage_a)
    stage_b = probe_via(gateway_proxy_url(gateway_port, gateway_host), repo, timeout)
    if not stage_b.get("ok"):
        return ChainResult(False, error=f"经网关段失败（网关可能未生效）：{stage_b.get('error')}",
                           stage_direct=stage_a, stage_gateway=stage_b,
                           exit_ip=stage_a.get("ip"), ip_version=stage_a.get("ip_version"))

    ip_a, ip_b = stage_a.get("ip"), stage_b.get("ip")
    if ip_a != ip_b:
        return ChainResult(
            False,
            error=f"两段出口不一致（上游 {ip_a} / 网关 {ip_b}），拒绝使用该租约",
            exit_ip=ip_b, ip_version=stage_b.get("ip_version"),
            stage_direct=stage_a, stage_gateway=stage_b,
        )

    geo_info = geo.lookup(ip_b)
    region = match_geo(query, geo_info) if query and not query.is_empty else None
    result = ChainResult(
        True, exit_ip=ip_b, ip_version=stage_b.get("ip_version"), geo=geo_info,
        region=region, stage_direct=stage_a, stage_gateway=stage_b,
    )
    if query and not query.is_empty and region and not region.matched:
        result.ok = False
        result.error = f"出口不符合要求：{region.reason}"

    if check_leak:
        leaks, failures = check_leak_headers_detail(
            gateway_proxy_url(gateway_port, gateway_host), timeout=timeout or 10.0,
            endpoints=build_leak_endpoints(repo.get_setting("leak_check_endpoints", "")),
        )
        result.leak_headers = leaks
        result.leak_checked = not failures or bool(leaks)
        if leaks:
            result.ok = False
            result.error = "代理链路泄漏了 " + "、".join(leaks) + " 等请求头"
        elif not result.leak_checked and repo.get_bool("verify_require_baseline", False):
            result.ok = False
            result.error = "泄漏取证端点全部失败（已开启严格验证），不能判定为安全通过"
    return result
