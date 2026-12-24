"""IP 地理位置数据结构。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class GeoInfo:
    ip: str
    country: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    isp: str | None = None
    precision: str = "unknown"
    source: str = "unknown"
    checked_at: str | None = None
    # 可信度：single=单源结果，confirmed=双源一致，conflict=多源冲突
    confidence: str = "single"
    raw: Any = field(default=None, repr=False)

    def text(self) -> str:
        parts = [p for p in (self.country, self.province, self.city, self.district) if p]
        return " / ".join(parts) if parts else "未知"

    @property
    def confidence_label(self) -> str:
        return {"single": "单源", "confirmed": "双源一致", "conflict": "数据源冲突"}.get(self.confidence, self.confidence)

    @classmethod
    def unknown(cls, ip: str, source: str = "unknown") -> "GeoInfo":
        return cls(ip=ip, precision="unknown", source=source, confidence="single")
