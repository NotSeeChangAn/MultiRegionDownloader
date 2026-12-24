"""地区模型与严格匹配规则（含地理可信度分级）。

原则：区县级必须由「确实返回区县字段」的地理数据源支撑，
仅能确认到市级时，不得判定为符合区县要求。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.config import (
    GEO_PRECISION_CITY,
    GEO_PRECISION_COUNTRY,
    GEO_PRECISION_DISTRICT,
    GEO_PRECISION_LABELS,
    GEO_PRECISION_PROVINCE,
    GEO_PRECISION_RANK,
    GEO_PRECISION_UNKNOWN,
)
from app.geoip.model import GeoInfo

_SUFFIXES = (
    "特别行政区", "自治区", "自治州", "自治县", "自治旗", "地区", "省", "市", "县", "区", "盟", "旗",
)
_SPACE = re.compile(r"\s+")

_COUNTRY_ALIASES = {
    "china": "中国", "prc": "中国", "cn": "中国",
    "中华人民共和国": "中国", "people's republic of china": "中国",
    "hongkong": "中国香港", "hong kong": "中国香港", "hk": "中国香港",
    "macau": "中国澳门", "macao": "中国澳门", "mo": "中国澳门",
    "taiwan": "中国台湾", "tw": "中国台湾",
    "united states": "美国", "usa": "美国", "us": "美国",
    "japan": "日本", "jp": "日本", "korea": "韩国", "kr": "韩国",
    "singapore": "新加坡", "sg": "新加坡", "germany": "德国", "de": "德国",
    "united kingdom": "英国", "uk": "英国", "gb": "英国",
}


def normalize_region(name: str | None) -> str:
    if not name:
        return ""
    text = _SPACE.sub("", str(name)).strip().lower()
    text = _COUNTRY_ALIASES.get(text, text)
    for suffix in _SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            text = text[: -len(suffix)]
            break
    return text


@dataclass
class RegionQuery:
    country: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None

    @property
    def is_empty(self) -> bool:
        return not any((self.country, self.province, self.city, self.district))

    @property
    def level(self) -> str:
        if self.district:
            return GEO_PRECISION_DISTRICT
        if self.city:
            return GEO_PRECISION_CITY
        if self.province:
            return GEO_PRECISION_PROVINCE
        if self.country:
            return GEO_PRECISION_COUNTRY
        return GEO_PRECISION_UNKNOWN

    def text(self) -> str:
        parts = [p for p in (self.country, self.province, self.city, self.district) if p]
        return " / ".join(parts) if parts else "不限地区"


@dataclass
class MatchResult:
    matched: bool
    reason: str
    required_level: str
    available_precision: str
    geo_text: str

    @property
    def precision_label(self) -> str:
        return GEO_PRECISION_LABELS.get(self.available_precision, self.available_precision)


def match_geo(query: RegionQuery, geo: GeoInfo | None) -> MatchResult:
    """判断检测到的地理信息是否满足任务要求（逐级严格比对）。"""
    if geo is None:
        return MatchResult(False, "未获取到实际出口 IP 的地理信息", query.level, GEO_PRECISION_UNKNOWN, "未知")
    precision = geo.precision or GEO_PRECISION_UNKNOWN
    geo_text = geo.text()

    if query.is_empty:
        return MatchResult(True, "未指定地区要求", query.level, precision, geo_text)

    if query.country and normalize_region(query.country) != normalize_region(geo.country):
        return MatchResult(
            False,
            f"出口 IP 国家/地区为「{geo.country or '未知'}」，不符合要求的「{query.country}」",
            query.level, precision, geo_text,
        )

    if query.province:
        if GEO_PRECISION_RANK.get(precision, 0) < GEO_PRECISION_RANK[GEO_PRECISION_PROVINCE]:
            return MatchResult(
                False, f"地理库无法确认省份（精度：{GEO_PRECISION_LABELS.get(precision)}）",
                query.level, precision, geo_text,
            )
        if normalize_region(query.province) != normalize_region(geo.province):
            return MatchResult(
                False, f"出口 IP 省份为「{geo.province or '未知'}」，不符合要求的「{query.province}」",
                query.level, precision, geo_text,
            )

    if query.city:
        if GEO_PRECISION_RANK.get(precision, 0) < GEO_PRECISION_RANK[GEO_PRECISION_CITY]:
            return MatchResult(
                False, f"地理库仅能确认到{GEO_PRECISION_LABELS.get(precision, '未知')}，无法验证城市「{query.city}」",
                query.level, precision, geo_text,
            )
        if normalize_region(query.city) != normalize_region(geo.city):
            return MatchResult(
                False, f"出口 IP 城市为「{geo.city or '未知'}」，不符合要求的「{query.city}」",
                query.level, precision, geo_text,
            )

    if query.district:
        if GEO_PRECISION_RANK.get(precision, 0) < GEO_PRECISION_RANK[GEO_PRECISION_DISTRICT] or not geo.district:
            return MatchResult(
                False,
                f"地理数据源无法确认到区县级（当前精度：{GEO_PRECISION_LABELS.get(precision, '未知')}），"
                f"不能判定其符合「{query.district}」",
                query.level, precision, geo_text,
            )
        if normalize_region(query.district) != normalize_region(geo.district):
            return MatchResult(
                False, f"出口 IP 区县为「{geo.district}」，不符合要求的「{query.district}」",
                query.level, precision, geo_text,
            )

    return MatchResult(True, "地理信息与要求一致", query.level, precision, geo_text)


def node_matches(node, query: RegionQuery) -> MatchResult:
    """用节点已保存的检测结果判断是否符合地区要求。"""
    geo = GeoInfo(
        ip=node.exit_ip or "",
        country=node.geo_country, province=node.geo_province,
        city=node.geo_city, district=node.geo_district,
        precision=node.geo_precision, source=node.geo_source or "",
        checked_at=node.geo_checked_at,
    ) if node.exit_ip else None
    if node.status != "available":
        return MatchResult(False, "节点当前不可用", query.level, node.geo_precision, geo.text() if geo else "未知")
    if node.transparent:
        return MatchResult(False, "节点疑似透明代理，已排除", query.level, node.geo_precision, geo.text() if geo else "未知")
    return match_geo(query, geo)


def district_capability_note(providers) -> str:
    """说明当前数据源对区县级的支持情况。"""
    capable = [p.name for p in providers if getattr(p, "supports_district", False)]
    if capable:
        return "支持区县级校验的数据源：" + "、".join(capable)
    return "当前未启用支持区县级的地理数据源，区县级只能标记为「无法确认」"
