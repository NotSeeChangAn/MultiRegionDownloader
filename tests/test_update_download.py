"""完整下载实测（后台跑，网络较慢时约 10 分钟以上）。

用法：python tests/test_update_download.py [代理地址]
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import DEFAULT_SETTINGS  # noqa: E402
from app.update import check_update, download, sha256_of  # noqa: E402


def main() -> int:
    settings = dict(DEFAULT_SETTINGS)
    if len(sys.argv) > 1:
        settings["update_proxy"] = sys.argv[1]
    info = check_update(settings)
    work = Path(tempfile.mkdtemp(prefix="mrd_dl_"))
    t0 = time.time()
    last = [-1]

    def progress(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        if pct >= last[0] + 10:
            last[0] = pct
            print(f"  {pct}%  {done / 1048576:.1f}/{total / 1048576:.1f} MB  "
                  f"{time.time() - t0:.0f}s", flush=True)

    package = download(info, work, settings, progress)
    spent = time.time() - t0
    digest = sha256_of(package)
    expect = info.asset_digest.split(":", 1)[1] if info.asset_digest.startswith("sha256:") else ""
    print(f"完成：{package.name} {package.stat().st_size} 字节  {spent:.0f}s "
          f"({package.stat().st_size / 1048576 / spent * 8:.2f} Mbps)")
    print(f"SHA256 {digest}")
    print(f"与 Release 声明一致：{digest == expect}" if expect else "Release 未声明 digest")
    print("DOWNLOAD OK" if (not expect or digest == expect) else "DOWNLOAD DIGEST MISMATCH")
    return 0 if (not expect or digest == expect) else 2


if __name__ == "__main__":
    sys.exit(main())
