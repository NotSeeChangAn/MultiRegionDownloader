"""代理节点与检测结果的数据模型。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.security.dpapi import protect_text, unprotect_text
from app.security.url_guard import build_proxy_url


@dataclass
class ProxyNode:
    id: int | None = None
    name: str = ""
    host: str = ""
    port: int = 0
    protocol: str = "http"
    username: str | None = None
    password: str | None = None
    # 用户期望（声明）地区
    country: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    # 实际检测结果
    exit_ip: str | None = None
    geo_country: str | None = None
    geo_province: str | None = None
    geo_city: str | None = None
    geo_district: str | None = None
    geo_precision: str = "unknown"
    geo_source: str | None = None
    geo_checked_at: str | None = None
    latency_ms: int | None = None
    status: str = "unknown"
    last_checked_at: str | None = None
    last_error: str | None = None
    transparent: int = 0
    source_id: int | None = None
    is_manual: int = 1
    created_at: str | None = None
    updated_at: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------- 派生属性
    @property
    def endpoint(self) -> str:
        return f"{self.host}:{self.port}"

    @property
    def has_auth(self) -> bool:
        return bool(self.username)

    def proxy_url(self) -> str:
        return build_proxy_url(self.protocol, self.host, self.port, self.username, self.password)

    def display_url(self) -> str:
        if self.username:
            return f"{self.protocol}://{self.username}:***@{self.host}:{self.port}"
        return f"{self.protocol}://{self.host}:{self.port}"

    def geo_text(self) -> str:
        parts = [p for p in (self.geo_country, self.geo_province, self.geo_city, self.geo_district) if p]
        return " / ".join(parts) if parts else "未知"

    def request_region_text(self) -> str:
        parts = [p for p in (self.country, self.province, self.city, self.district) if p]
        return " / ".join(parts) if parts else "不限"

    # ------------------------------------------------------------- 序列化
    def to_db(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "host": self.host,
            "port": int(self.port),
            "protocol": self.protocol,
            "username_enc": protect_text(self.username),
            "password_enc": protect_text(self.password),
            "country": self.country,
            "province": self.province,
            "city": self.city,
            "district": self.district,
            "exit_ip": self.exit_ip,
            "geo_country": self.geo_country,
            "geo_province": self.geo_province,
            "geo_city": self.geo_city,
            "geo_district": self.geo_district,
            "geo_precision": self.geo_precision,
            "geo_source": self.geo_source,
            "geo_checked_at": self.geo_checked_at,
            "latency_ms": self.latency_ms,
            "status": self.status,
            "last_checked_at": self.last_checked_at,
            "last_error": self.last_error,
            "transparent": int(self.transparent),
            "source_id": self.source_id,
            "is_manual": int(self.is_manual),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_row(cls, row: Any) -> "ProxyNode":
        data = dict(row)
        username = unprotect_text(data.pop("username_enc", None))
        password = unprotect_text(data.pop("password_enc", None))
        return cls(
            id=data.get("id"),
            name=data.get("name") or "",
            host=data.get("host") or "",
            port=int(data.get("port") or 0),
            protocol=data.get("protocol") or "http",
            username=username,
            password=password,
            country=data.get("country"),
            province=data.get("province"),
            city=data.get("city"),
            district=data.get("district"),
            exit_ip=data.get("exit_ip"),
            geo_country=data.get("geo_country"),
            geo_province=data.get("geo_province"),
            geo_city=data.get("geo_city"),
            geo_district=data.get("geo_district"),
            geo_precision=data.get("geo_precision") or "unknown",
            geo_source=data.get("geo_source"),
            geo_checked_at=data.get("geo_checked_at"),
            latency_ms=data.get("latency_ms"),
            status=data.get("status") or "unknown",
            last_checked_at=data.get("last_checked_at"),
            last_error=data.get("last_error"),
            transparent=int(data.get("transparent") or 0),
            source_id=data.get("source_id"),
            is_manual=int(data.get("is_manual") or 0),
            created_at=data.get("created_at"),
            updated_at=data.get("updated_at"),
        )


@dataclass
class TestResult:
    ok: bool
    exit_ip: str | None = None
    latency_ms: int | None = None
    error: str | None = None
    transparent: bool = False
    leak_headers: list[str] = field(default_factory=list)
    geo: Any = None
    checked_at: str | None = None
