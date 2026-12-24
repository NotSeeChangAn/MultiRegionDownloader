"""真实出口 IP 验证模块。

每个下载任务在开始前必须经过本模块：通过任务绑定的代理访问 IP 回显服务，
拿到「服务器实际看到的来源 IP」，再查询地理库，与任务要求地区逐级比对。
任何一步失败都不会降级为直连。
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field

from app.core.region import MatchResult, RegionQuery, match_geo, node_matches
from app.database.repository import Repository
from app.geoip.echo import check_leak_headers, get_direct_public_ip, probe_exit_ip
from app.geoip.model import GeoInfo
from app.geoip.service import GeoService
from app.proxy.model import ProxyNode

logger = logging.getLogger(__name__)


@dataclass
class Verification:
    ok: bool
    exit_ip: str | None = None
    latency_ms: int | None = None
    geo: GeoInfo | None = None
    error: str | None = None
    warning: str | None = None
    transparent: bool = False
    leak_headers: list[str] = field(default_factory=list)
    region: MatchResult | None = None

    def geo_text(self) -> str:
        return self.geo.text() if self.geo else "未知"


class ExitVerifier:
    """出口 IP 验证器（进程内复用，带直连 IP 短缓存）。"""

    def __init__(self, repo: Repository, geo: GeoService) -> None:
        self.repo = repo
        self.geo = geo
        self._direct_ip: str | None = None
        self._direct_at: float = 0.0
        self._lock = threading.RLock()

    # ------------------------------------------------------------ 直连 IP
    def direct_ip(self, force: bool = False, ttl: int = 180) -> str | None:
        with self._lock:
            if not force and self._direct_ip and time.time() - self._direct_at < ttl:
                return self._direct_ip
        result = get_direct_public_ip()
        with self._lock:
            self._direct_ip = result.get("ip")
            self._direct_at = time.time()
        if not self._direct_ip:
            logger.warning("本机直连出口 IP 探测失败：%s", result.get("error"))
        return self._direct_ip

    def direct_geo(self) -> tuple[str | None, GeoInfo | None]:
        ip = self.direct_ip()
        return ip, (self.geo.lookup(ip) if ip else None)

    # ------------------------------------------------------------ 节点验证
    def verify_node(
        self,
        node: ProxyNode,
        query: RegionQuery | None = None,
        timeout: float | None = None,
        check_leak: bool | None = None,
    ) -> Verification:
        timeout = timeout or float(self.repo.get_int("proxy_test_timeout_sec", 10))
        if check_leak is None:
            check_leak = self.repo.get_bool("check_transparent_proxy", True)
        try:
            proxy_url = node.proxy_url()
        except Exception as exc:
            return Verification(False, error=f"代理配置无法使用：{exc}")

        probe = probe_exit_ip(proxy_url, timeout=timeout)
        if not probe.get("ok"):
            return Verification(False, error=f"代理不可用：{probe.get('error')}")

        exit_ip = probe["ip"]
        latency = probe.get("latency_ms")
        direct = self.direct_ip()
        transparent = False
        warning = None

        if direct and exit_ip == direct:
            return Verification(
                False,
                exit_ip=exit_ip,
                latency_ms=latency,
                error="代理出口 IP 与本机直连公网 IP 相同，无法证明流量经由代理（疑似直连/透明代理）",
                transparent=True,
            )

        leaks: list[str] = []
        if check_leak:
            leaks = check_leak_headers(proxy_url, timeout=timeout)
            if leaks:
                transparent = True
                warning = "代理向目标服务器泄漏了 " + "、".join(leaks) + " 等头信息，存在透明代理特征"

        geo = self.geo.lookup(exit_ip)
        region = match_geo(query, geo) if query and not query.is_empty else None

        return Verification(
            ok=True, exit_ip=exit_ip, latency_ms=latency, geo=geo,
            warning=warning, transparent=transparent, leak_headers=leaks, region=region,
        )

    # ------------------------------------------------------------ 任务验证
    def verify_for_task(self, task: dict, node: ProxyNode) -> Verification:
        query = RegionQuery(
            country=task.get("req_country"), province=task.get("req_province"),
            city=task.get("req_city"), district=task.get("req_district"),
        )
        result = self.verify_node(node, query)
        if not result.ok:
            return result
        # 关键判定：双源交叉校验，冲突时降低地理精度
        if result.exit_ip and not query.is_empty:
            geo = self.geo.cross_check(result.exit_ip)
            result.geo = geo
            result.region = match_geo(query, geo)
        if result.transparent and not query.is_empty:
            result.ok = False
            result.error = "代理存在透明代理特征，不能用于指定地区的下载任务"
            return result
        if result.region and not result.region.matched:
            result.ok = False
            result.error = f"出口 IP 不符合任务指定地区：{result.region.reason}"
        return result

    # ------------------------------------------------------------ 地区统计
    def matching_nodes(self, query: RegionQuery, limit: int | None = None) -> list[ProxyNode]:
        nodes = self.repo.list_nodes(available_only=True)
        matched = [n for n in nodes if node_matches(n, query).matched]
        return matched[:limit] if limit else matched

    def region_summary(self, query: RegionQuery) -> str:
        matched = self.matching_nodes(query)
        if matched:
            return f"已找到 {len(matched)} 个符合要求的可用节点"
        if query.is_empty:
            return "未指定地区要求"
        return "当前没有找到符合该地区要求的可用公网出口 IP。"
