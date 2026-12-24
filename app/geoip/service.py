"""IP 地理位置查询服务：多源回退 + 交叉校验 + 本地缓存 + 审计记录。

- 离线纯真库（qqwry）负责国内省/市，部分记录可到区县；
- 自定义 CSV 地理库用于确有区县级数据的场景（用户自备）；
- 其它免费在线源多数只能到市级，精度会被如实标记，绝不冒充区县；
- 下载前关键判定会做同级源交叉校验，冲突时自动降低精度并标记可信度。
"""
from __future__ import annotations

import ipaddress
import logging
import threading

from app.config import GEO_PRECISION_RANK, GEO_PRECISION_UNKNOWN
from app.database.repository import Repository
from app.geoip.model import GeoInfo
from app.geoip.providers import (
    BaiduProvider,
    CustomCsvProvider,
    GeoProvider,
    IpApiCoProvider,
    IpApiComProvider,
    IpApiIsProvider,
    IpInfoProvider,
    QqwryProvider,
)

logger = logging.getLogger(__name__)


class GeoService:
    def __init__(self, repo: Repository, cache_ttl_hours: int = 168) -> None:
        self.repo = repo
        self.cache_ttl_hours = cache_ttl_hours
        self.custom_csv = CustomCsvProvider()
        self.qqwry = QqwryProvider()
        self.providers: list[GeoProvider] = [
            self.custom_csv,
            self.qqwry,
            IpApiComProvider(),
            BaiduProvider(),
            IpApiIsProvider(),
            IpInfoProvider(),
            IpApiCoProvider(),
        ]
        self._mem_cache: dict[str, GeoInfo] = {}
        self._lock = threading.RLock()

    def reload_settings(self) -> None:
        self.cache_ttl_hours = self.repo.get_int("geo_cache_ttl_hours", 168)

    # ------------------------------------------------------------ 单源查询
    def lookup(self, ip: str, use_cache: bool = True) -> GeoInfo:
        ip = (ip or "").strip()
        if not ip:
            return GeoInfo.unknown(ip)
        try:
            if ipaddress.ip_address(ip).is_private:
                return GeoInfo.unknown(ip, source="private-ip")
        except ValueError:
            return GeoInfo.unknown(ip, source="invalid-ip")

        if use_cache:
            with self._lock:
                cached = self._mem_cache.get(ip)
            if cached is not None and cached.confidence != "single":
                return cached
            row = self.repo.get_cached_geo(ip, self.cache_ttl_hours)
            if row:
                info = GeoInfo(
                    ip=row["ip"], country=row.get("country"), province=row.get("province"),
                    city=row.get("city"), district=row.get("district"), isp=row.get("isp"),
                    precision=row.get("precision") or GEO_PRECISION_UNKNOWN,
                    source=(row.get("source") or "cache") + "（本地缓存）",
                    checked_at=row.get("checked_at"),
                )
                with self._lock:
                    self._mem_cache[ip] = info
                return info

        info = self._query_providers(ip)
        if info is not None:
            return info
        logger.warning("IP %s 未能确认归属地", ip)
        return GeoInfo.unknown(ip, source="unresolved")

    def _query_providers(self, ip: str, skip: set[str] | None = None,
                         max_tier: int | None = None) -> GeoInfo | None:
        skip = skip or set()
        best: GeoInfo | None = None
        best_rank = -1
        for provider in self.providers:
            if provider.name in skip:
                continue
            if max_tier is not None and getattr(provider, "tier", 2) > max_tier:
                continue
            try:
                result = provider.lookup(ip)
            except Exception:
                logger.exception("地理数据源异常：%s", provider.name)
                continue
            if not result or not result.country:
                continue
            if result.precision == GEO_PRECISION_UNKNOWN:
                if result.district:
                    result.precision = "district"
                elif result.city:
                    result.precision = "city"
                elif result.province:
                    result.precision = "province"
                else:
                    result.precision = "country"
            rank = GEO_PRECISION_RANK.get(result.precision, 0)
            if rank > best_rank:
                best, best_rank = result, rank
            # 已拿到市/区县级结果就不再继续请求，控制延迟
            if best_rank >= GEO_PRECISION_RANK["city"]:
                break
        if best is None:
            return None
        self.repo.save_geo(best)
        with self._lock:
            self._mem_cache[ip] = best
        logger.info(
            "IP %s 归属地：%s（%s，精度 %s）", ip, best.text(), best.source, best.precision
        )
        return best

    # ------------------------------------------------------------ 交叉校验
    def cross_check(self, ip: str) -> GeoInfo:
        """双源交叉校验，返回带 confidence 的结果（用于下载前关键判定）。"""
        primary = self.lookup(ip)
        if primary.precision == GEO_PRECISION_UNKNOWN:
            return primary
        if primary.confidence != "single":
            return primary

        from app.core.region import normalize_region

        primary_name = primary.source.split("（")[0].split(" + ")[0]
        primary_tier = next((getattr(p, "tier", 2) for p in self.providers if p.name == primary_name), 2)
        if primary_tier != 1:
            # 主源只到市级，没有同级可交叉校验的区县级数据源，保持单源结论
            return primary

        second = self._query_providers(ip, skip={primary_name}, max_tier=1)
        if not second:
            primary.confidence = "single"
            with self._lock:
                self._mem_cache[ip] = primary
            return primary

        agree_province = normalize_region(primary.province) == normalize_region(second.province)
        agree_city = normalize_region(primary.city) == normalize_region(second.city)
        agree_district = bool(primary.district) and bool(second.district) and \
            normalize_region(primary.district) == normalize_region(second.district)

        rank = GEO_PRECISION_RANK
        if agree_district:
            primary.confidence = "confirmed"
        elif agree_city:
            primary.confidence = "confirmed"
            if primary.precision == "district":
                # 两源一致到城市，但区县无法互证：降级为市级
                primary.precision = "city"
                primary.district = None
        elif agree_province:
            primary.confidence = "conflict"
            primary.precision = "province"
            primary.city = None
            primary.district = None
        else:
            primary.confidence = "conflict"
            primary.precision = "country"
            primary.province = None
            primary.city = None
            primary.district = None
        logger.info(
            "IP %s 交叉校验：主源 %s，副源 %s，结论 %s（精度 %s）",
            ip, primary.source, second.source, primary.confidence, primary.precision,
        )
        primary.source = f"{primary.source} + {second.source}"
        self.repo.save_geo(primary)
        with self._lock:
            self._mem_cache[ip] = primary
        return primary

    def clear_cache(self) -> None:
        with self._lock:
            self._mem_cache.clear()

    def invalidate(self, ip: str) -> None:
        with self._lock:
            self._mem_cache.pop(ip, None)

    def supports_district(self) -> bool:
        return any(getattr(p, "supports_district", False) and
                   (p.name != "custom-csv" or self.custom_csv.available())
                   for p in self.providers)
