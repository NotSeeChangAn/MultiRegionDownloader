"""探测更新安装包在各下载通道的真实速度（无代理 / 有本机代理两种情况）。"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

BASE = ("https://github.com/NotSeeChangAn/MultiRegionDownloader/releases/download/"
        "v1.1.2/MultiRegionDownloader_v1.1.2.zip")
MIRRORS = [
    ("直连 GitHub", ""),
    ("ghfast.top", "https://ghfast.top/"),
    ("gh-proxy.com", "https://gh-proxy.com/"),
    ("ghproxy.net", "https://ghproxy.net/"),
    ("gh.llkk.cc", "https://gh.llkk.cc/"),
    ("gitmirror", "https://hub.gitmirror.com/"),
    ("moeyy", "https://github.moeyy.xyz/"),
    ("gitproxy.click", "https://gitproxy.click/"),
]
PROXIES = [None, "http://127.0.0.1:10808"]


def probe(url: str, proxy: str | None, seconds: float = 6.0) -> tuple[float, int, int]:
    """返回 (Mbps, 已下载字节, HTTP 状态码)。"""
    headers = {"User-Agent": "MultiRegionDownloader/probe"}
    got = 0
    start = time.time()
    try:
        with httpx.Client(proxy=proxy, timeout=12.0, headers=headers,
                          follow_redirects=True, trust_env=False) as client:
            with client.stream("GET", url) as response:
                if response.status_code >= 400:
                    return 0.0, 0, response.status_code
                for chunk in response.iter_bytes(262144):
                    got += len(chunk)
                    if time.time() - start > seconds:
                        break
        spent = max(time.time() - start, 0.001)
        return got / 1048576 / spent * 8, got, response.status_code
    except Exception as exc:  # noqa: BLE001
        print(f"    异常：{type(exc).__name__} {str(exc)[:70]}", flush=True)
        return 0.0, got, -1


def main() -> int:
    for proxy in PROXIES:
        print(f"\n===== 代理：{proxy or '不使用'} =====", flush=True)
        for name, prefix in MIRRORS:
            url = f"{prefix}{BASE}" if prefix else BASE
            mbps, got, code = probe(url, proxy)
            flag = "✓" if mbps > 0 else "×"
            print(f"  {flag} {name:14s} {mbps:6.2f} Mbps  取到 {got / 1048576:5.2f} MB  HTTP {code}",
                  flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
