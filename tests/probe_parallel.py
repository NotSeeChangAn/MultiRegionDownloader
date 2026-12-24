"""测分段并发下载能从 GitHub 直连拿到多少总带宽。"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

URL = ("https://github.com/NotSeeChangAn/MultiRegionDownloader/releases/download/"
       "v1.1.2/MultiRegionDownloader_v1.1.2.zip")
HEADERS = {"User-Agent": "MultiRegionDownloader/probe"}


def run(threads: int, seconds: float = 10.0, proxy: str | None = None) -> None:
    counter = {"bytes": 0}
    lock = threading.Lock()
    stop = threading.Event()

    def worker(index: int) -> None:
        start = index * 8 * 1024 * 1024
        end = start + 8 * 1024 * 1024 - 1
        headers = dict(HEADERS)
        headers["Range"] = f"bytes={start}-{end}"
        try:
            with httpx.Client(proxy=proxy, timeout=20.0, headers=headers,
                              follow_redirects=True, trust_env=False) as client:
                with client.stream("GET", URL) as response:
                    if response.status_code not in (200, 206):
                        print(f"    线程{index} HTTP {response.status_code}", flush=True)
                        return
                    for chunk in response.iter_bytes(131072):
                        with lock:
                            counter["bytes"] += len(chunk)
                        if stop.is_set():
                            return
        except Exception as exc:  # noqa: BLE001
            print(f"    线程{index} 异常 {type(exc).__name__} {str(exc)[:50]}", flush=True)

    t0 = time.time()
    pool = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(threads)]
    for item in pool:
        item.start()
    while time.time() - t0 < seconds:
        time.sleep(0.2)
    stop.set()
    spent = time.time() - t0
    mbps = counter["bytes"] / 1048576 / spent * 8
    print(f"  {threads} 线程：{mbps:5.2f} Mbps  共 {counter['bytes'] / 1048576:6.1f} MB / {spent:.1f}s",
          flush=True)


def main() -> int:
    for proxy in (None, "http://127.0.0.1:10808"):
        print(f"\n===== 代理 {proxy or '不使用'} =====", flush=True)
        for threads in (1, 4, 8):
            run(threads, proxy=proxy)
    return 0


if __name__ == "__main__":
    sys.exit(main())
