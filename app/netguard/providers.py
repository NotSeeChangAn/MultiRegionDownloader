"""代理供应商注册表：本地列表源 + 第三方 API 供应商。

不改变原有 ``proxy_sources``（列表抓取）逻辑，只在其上增加「供应商」维度：
一个供应商可以是列表 URL，也可以是带 Key 的 API（如 IPIDEA/巨量等通用 REST）。
"""
from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable

import httpx

from app.security.dpapi import protect_text, unprotect_text

logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    pass


FetchHook = Callable[[dict], None]


class ProviderRegistry:
    """管理 ``proxy_providers`` 表；负责按供应商定义拉取节点文本。"""

    def __init__(self, repo) -> None:
        self.repo = repo

    # ------------------------------------------------------------ 查询
    def providers(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        return self.repo.list_providers(enabled_only=enabled_only)

    def get(self, provider_id: int) -> dict[str, Any] | None:
        return self.repo.get_provider(provider_id)

    # ------------------------------------------------------------ 编辑
    def save(self, data: dict[str, Any]) -> int:
        payload = dict(data)
        key = payload.pop("api_key", None)
        if key:
            payload["api_key_enc"] = protect_text(key)
        if "api_headers" in payload:
            headers = payload.pop("api_headers") or {}
            payload["api_headers_json"] = json.dumps(headers, ensure_ascii=False)
        if "api_field_map" in payload:
            mapping = payload.pop("api_field_map") or {}
            payload["api_field_map_json"] = json.dumps(mapping, ensure_ascii=False)
        if not payload.get("name"):
            raise ProviderError("供应商名称不能为空")
        if payload.get("kind", "list") == "list" and not payload.get("list_url"):
            raise ProviderError("列表型供应商必须填写列表地址")
        if payload.get("kind") == "api" and not payload.get("api_url_template"):
            raise ProviderError("API 型供应商必须填写接口地址模板")
        return self.repo.upsert_provider(payload)

    def remove(self, provider_id: int) -> None:
        self.repo.delete_provider(provider_id)

    # ------------------------------------------------------------ 拉取
    def fetch(self, provider_id: int, timeout: float = 20.0, limit: int = 0) -> list[str]:
        """返回 ``host:port`` 或 ``scheme://user:pass@host:port`` 文本行。"""
        provider = self.get(provider_id)
        if not provider:
            raise ProviderError("供应商不存在")
        kind = provider.get("kind") or "list"
        try:
            if kind == "api":
                lines = self._fetch_api(provider, timeout)
            else:
                lines = self._fetch_list(provider, timeout)
        except Exception as exc:
            self.repo.mark_provider_fetch(provider_id, 0, str(exc))
            raise
        if limit:
            lines = lines[:limit]
        self.repo.mark_provider_fetch(provider_id, len(lines))
        return lines

    def _client(self, timeout: float) -> httpx.Client:
        return httpx.Client(timeout=timeout, trust_env=False, follow_redirects=True)

    def _fetch_list(self, provider: dict[str, Any], timeout: float) -> list[str]:
        url = provider.get("list_url")
        with self._client(timeout) as client:
            resp = client.get(url)
            resp.raise_for_status()
            text = resp.text
        return _parse_lines(text)

    def _fetch_api(self, provider: dict[str, Any], timeout: float) -> list[str]:
        template = provider.get("api_url_template") or ""
        key = unprotect_text(provider.get("api_key_enc"))
        url = template.replace("{key}", key or "")
        headers = {}
        try:
            headers = json.loads(provider.get("api_headers_json") or "{}")
        except ValueError:
            headers = {}
        method = (provider.get("api_method") or "GET").upper()
        with self._client(timeout) as client:
            if method == "POST":
                resp = client.post(url, headers=headers, json={})
            else:
                resp = client.get(url, headers=headers)
            resp.raise_for_status()
            body = resp.text
        result_path = (provider.get("api_result_path") or "").strip()
        data: Any
        try:
            data = json.loads(body)
        except ValueError:
            return _parse_lines(body)
        for part in [p for p in result_path.split(".") if p]:
            if isinstance(data, dict):
                data = data.get(part)
            elif isinstance(data, list) and part.isdigit():
                data = data[int(part)] if int(part) < len(data) else None
            else:
                data = None
            if data is None:
                break
        if data is None:
            data = json.loads(body)
        mapping = {}
        try:
            mapping = json.loads(provider.get("api_field_map_json") or "{}")
        except ValueError:
            mapping = {}

        lines: list[str] = []
        items = data if isinstance(data, list) else data.get("data") if isinstance(data, dict) else None
        if isinstance(items, list):
            for item in items:
                if isinstance(item, str):
                    lines.append(item.strip())
                elif isinstance(item, dict):
                    host = item.get(mapping.get("host", "host")) or item.get("ip")
                    port = item.get(mapping.get("port", "port"))
                    scheme = item.get(mapping.get("scheme", "protocol")) or "http"
                    user = item.get(mapping.get("username", "username"))
                    pwd = item.get(mapping.get("password", "password"))
                    if host and port:
                        if user and pwd:
                            lines.append(f"{scheme}://{user}:{pwd}@{host}:{port}")
                        else:
                            lines.append(f"{host}:{port}")
        elif isinstance(data, str):
            lines = _parse_lines(data)
        return [ln for ln in lines if ln]


def _parse_lines(text: str) -> list[str]:
    out: list[str] = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        out.append(line)
    return out
