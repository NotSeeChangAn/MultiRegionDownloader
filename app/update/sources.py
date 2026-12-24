"""更新安装包的下载通道：官方直连、国内镜像、本机代理。

为什么需要这一层：
- 没有代理的用户直连 GitHub 往往只有几十到几百 KB/s，甚至握手失败；
- 国内公共镜像时好时坏，必须按当前网络实测速度挑选，不能写死顺序；
- GitHub 对单条连接限速明显，分段并发能显著提速（实测 1 线程 1.2 Mbps，
  4 线程约 13 Mbps）。

这里只负责“有哪些通道、哪个最快”，真正的下载在 updater.download()。
"""
from __future__ import annotations

import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

PROXY_PORTS = (10808, 10809, 7890, 1080)

# 国内常见的 GitHub Release 加速前缀（把原始 URL 直接拼在后面）
MIRROR_PREFIXES = (
    ("gh-proxy", "https://gh-proxy.com/"),
    ("ghproxy.net", "https://ghproxy.net/"),
    ("ghfast", "https://ghfast.top/"),
    ("moeyy", "https://github.moeyy.xyz/"),
    ("gitmirror", "https://hub.gitmirror.com/"),
    ("gh.llkk", "https://gh.llkk.cc/"),
)

PROBE_BYTES = 262144
PROBE_TIMEOUT = 3.0
CACHE_TTL = 900.0
_cache: dict[str, tuple[float, list["Source"]]] = {}
_cache_lock = threading.Lock()


@dataclass(frozen=True)
class Source:
    """一个可用的下载通道。"""

    label: str
    url: str
    proxy: str | None = None

    @property
    def key(self) -> str:
        return f"{self.label}|{self.proxy or 'direct'}"


def port_open(host: str, port: int, timeout: float = 0.12) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def network_paths(settings: dict) -> list[str | None]:
    """按“用户指定 → 直连 → 本机常见代理端口”给出网络出口。"""
    paths: list[str | None] = []
    configured = str(settings.get("update_proxy") or "").strip()
    if configured:
        paths.append(configured)
    paths.append(None)
    for port in PROXY_PORTS:
        if port_open("127.0.0.1", port):
            paths.append(f"http://127.0.0.1:{port}")
            paths.append(f"socks5://127.0.0.1:{port}")
    seen: set = set()
    unique: list[str | None] = []
    for item in paths:
        key = item or "direct"
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _mirror_urls(url: str, use_mirrors: bool) -> list[tuple[str, str]]:
    items = [("GitHub 官方", url)]
    if use_mirrors and url.startswith("https://github.com/"):
        tail = url[len("https://github.com/"):]
        for name, prefix in MIRROR_PREFIXES:
            items.append((name, prefix + "https://github.com/" + tail))
    return items


def candidates(settings: dict, url: str) -> list[Source]:
    """列出所有候选通道：官方 + 镜像 × 网络出口。"""
    use_mirrors = str(settings.get("update_mirror", "1")) not in ("0", "", "False", "false")
    paths = network_paths(settings)
    result: list[Source] = []
    for index, proxy in enumerate(paths):
        # 走代理时镜像没有意义，只试官方
        urls = _mirror_urls(url, use_mirrors and index == 0 and proxy is None)
        for label, target in urls:
            suffix = "" if proxy is None else f"（代理）"
            result.append(Source(f"{label}{suffix}", target, proxy))
    return result


def probe(source: Source, seconds: float = PROBE_TIMEOUT) -> float:
    """用一小段 Range 请求量一下速度，返回 Mbps；失败返回 0。"""
    headers = {
        "User-Agent": "MultiRegionDownloader/update-probe",
        "Range": f"bytes=0-{PROBE_BYTES - 1}",
    }
    got = 0
    start = time.time()
    try:
        with httpx.Client(proxy=source.proxy, timeout=8.0, headers=headers,
                          follow_redirects=True, trust_env=False) as client:
            with client.stream("GET", source.url) as response:
                if response.status_code >= 400:
                    return 0.0
                for chunk in response.iter_bytes(65536):
                    got += len(chunk)
                    if time.time() - start > seconds:
                        break
    except Exception as exc:  # noqa: BLE001
        log.debug("探测 %s 失败：%s", source.label, exc)
        return 0.0
    spent = max(time.time() - start, 0.001)
    return got / 1048576 / spent * 8


def rank(settings: dict, url: str, limit: int = 3) -> list[Source]:
    """实测各通道速度，按快慢排序返回前几个（结果缓存 15 分钟）。"""
    cache_key = f"{url}|{settings.get('update_proxy') or ''}|{settings.get('update_mirror', '1')}"
    now = time.time()
    with _cache_lock:
        hit = _cache.get(cache_key)
        if hit and now - hit[0] < CACHE_TTL and hit[1]:
            return hit[1]

    items = candidates(settings, url)
    scored: list[tuple[float, Source]] = []
    with ThreadPoolExecutor(max_workers=min(8, max(1, len(items)))) as pool:
        futures = {pool.submit(probe, item): item for item in items}
        for future, item in futures.items():
            try:
                speed = future.result()
            except Exception:  # noqa: BLE001
                speed = 0.0
            if speed > 0.02:
                scored.append((speed, item))
                log.info("通道 %s：%.2f Mbps", item.label, speed)
    scored.sort(key=lambda pair: pair[0], reverse=True)
    picked = [item for _, item in scored[:limit]]
    if not picked:  # 全部测不通时退回原始顺序，让下载阶段再报明确的错
        picked = items[:limit]
    with _cache_lock:
        _cache[cache_key] = (now, picked)
    return picked


def remember(url: str, settings: dict, source: Source) -> None:
    """把实测可用的通道提前，下次直接用。"""
    cache_key = f"{url}|{settings.get('update_proxy') or ''}|{settings.get('update_mirror', '1')}"
    with _cache_lock:
        entry = _cache.get(cache_key)
        rest = [item for item in (entry[1] if entry else []) if item.key != source.key]
        _cache[cache_key] = (time.time(), [source] + rest)
