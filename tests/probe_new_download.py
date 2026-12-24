"""验证 updater.download 的提速效果：多通道择优 + 分段并发。

用法：
    python tests/probe_new_download.py            # 只测通道排序与单段速度
    python tests/probe_new_download.py --full     # 真下 63MB 全量，打印总耗时
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.update import sources, updater  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--proxy", default="")
    parser.add_argument("--threads", default="4")
    args = parser.parse_args()

    settings = {"update_proxy": args.proxy, "update_mirror": "1",
                "update_threads": str(args.threads)}
    start = time.time()
    info = updater.check_update(settings)
    print(f"最新版本 {info.version}  补丁={info.is_patch}  包={info.asset_name} "
          f"{info.asset_size} 字节  查询耗时 {time.time() - start:.1f}s")

    start = time.time()
    ranked = sources.rank(settings, info.asset_url)
    print(f"通道排序耗时 {time.time() - start:.1f}s：")
    for item in ranked:
        print(f"  - {item.label}  proxy={item.proxy}")

    if not args.full:
        for item in ranked:
            speed = sources.probe(item, seconds=3.0)
            print(f"  {item.label}: {speed:.2f} Mbps")
        return 0

    work = ROOT / "logs" / "download_probe"
    for leftover in work.glob("*"):
        leftover.unlink(missing_ok=True)
    marks: list[tuple[float, int]] = []
    start = time.time()

    def progress(done: int, total: int) -> None:
        marks.append((time.time(), done))
        if len(marks) % 40 == 0:
            speed = done / 1048576 / max(time.time() - start, 0.001) * 8
            print(f"  {done * 100 / max(total, 1):5.1f}%  {speed:5.2f} Mbps")

    path = updater.download(info, work, settings, progress)
    spent = time.time() - start
    size = path.stat().st_size
    speed = size / 1048576 / max(spent, 0.001) * 8
    print(f"完成：{path.name} {size} 字节，耗时 {spent:.1f}s，平均 {speed:.2f} Mbps")
    print(f"SHA256 {updater.sha256_of(path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
