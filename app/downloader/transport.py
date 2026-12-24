"""下载传输层：代理绑定的 HTTP 客户端、手动跟随重定向（逐跳 SSRF 校验）、资源探测。

安全要点：
- trust_env=False，绝不读取系统代理，避免任务「偷偷直连」；
- 重定向手动跟随，每一跳都重新做 URL 安全校验，防止跳转到内网地址；
- 所有请求都绑定任务自己的代理，不存在全局代理切换。
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import urljoin

import httpx

from app.config import USER_AGENT
from app.security.url_guard import SecurityError, check_target_url
from app.utils.helpers import humanize_error

logger = logging.getLogger(__name__)

REDIRECT_CODES = {301, 302, 303, 307, 308}
_CONTENT_RANGE = re.compile(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", re.IGNORECASE)
_CONTENT_RANGE_UNSATISFIED = re.compile(r"bytes\s+\*/(\d+)", re.IGNORECASE)


class TransportError(Exception):
    pass


def build_client(proxy_url: str, timeout: float = 30.0, read_timeout: float = 60.0) -> httpx.Client:
    return httpx.Client(
        proxy=proxy_url,
        trust_env=False,
        follow_redirects=False,
        verify=True,
        timeout=httpx.Timeout(read_timeout, connect=min(timeout, 15.0), read=read_timeout),
        headers={"User-Agent": USER_AGENT, "Accept": "*/*"},
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
    )


def open_stream(
    client: httpx.Client,
    url: str,
    headers: dict[str, str] | None = None,
    allow_private: bool = False,
    max_redirects: int = 5,
) -> tuple[Any, httpx.Response, str]:
    """打开流式响应并逐跳校验重定向。返回 (context_manager, response, final_url)。

    调用方必须负责 `context_manager.__exit__`。
    """
    current = url
    for _hop in range(max_redirects + 1):
        check_target_url(current, allow_private)
        context = client.stream("GET", current, headers=headers or {})
        response = context.__enter__()
        if response.status_code in REDIRECT_CODES:
            location = response.headers.get("location")
            try:
                context.__exit__(None, None, None)
            except Exception:
                pass
            if not location:
                raise TransportError(f"服务器返回 {response.status_code} 重定向但缺少 Location")
            current = urljoin(str(response.url), location)
            continue
        return context, response, current
    raise TransportError("重定向次数过多，已中止")


def close_quietly(response: httpx.Response | None) -> None:
    if response is None:
        return
    try:
        response.close()
    except Exception:
        pass


def probe_resource(
    client: httpx.Client,
    url: str,
    allow_private: bool = False,
) -> dict[str, Any]:
    """探测文件大小、是否支持 Range、ETag 等。

    优先 Range: bytes=0-0，服务器不支持 Range 时自动按普通下载处理。
    """
    headers = {"Range": "bytes=0-0", "Accept-Encoding": "identity"}
    try:
        context, response, final_url = open_stream(client, url, headers, allow_private)
    except SecurityError as exc:
        raise TransportError(f"目标地址被安全策略阻止：{exc}") from exc
    except httpx.HTTPError as exc:
        raise TransportError(f"无法访问下载地址：{humanize_error(exc)}") from exc

    try:
        status = response.status_code
        if status >= 400 and status not in (416,):
            raise TransportError(f"目标服务器返回 HTTP {status}")

        total = 0
        accepts_ranges = False
        if status == 206:
            match = _CONTENT_RANGE.search(response.headers.get("content-range", ""))
            if match and match.group(3) != "*":
                total = int(match.group(3))
                accepts_ranges = total > 0
        elif status == 416:
            match = _CONTENT_RANGE_UNSATISFIED.search(response.headers.get("content-range", ""))
            if match:
                total = int(match.group(1))
                accepts_ranges = True
        else:  # 200：服务器忽略 Range
            total = int(response.headers.get("content-length") or 0)
            accepts_ranges = False

        return {
            "final_url": final_url,
            "total_bytes": total,
            "accepts_ranges": accepts_ranges,
            "etag": response.headers.get("etag"),
            "last_modified": response.headers.get("last-modified"),
            "content_type": response.headers.get("content-type"),
            "status": status,
        }
    finally:
        try:
            context.__exit__(None, None, None)
        except Exception:
            pass


def probe_size_only(proxy_url: str, url: str, allow_private: bool = False, timeout: float = 30.0) -> dict[str, Any]:
    with build_client(proxy_url, timeout=timeout) as client:
        return probe_resource(client, url, allow_private)
