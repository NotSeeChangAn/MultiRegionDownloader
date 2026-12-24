"""打包发布资产：onedir 安装包 + 源码包，并清理旧版本文件。

用法：
    .venv\\Scripts\\python.exe tools\\package_release.py [版本号]
默认版本号取 app/config.py 里的 VERSION。
"""
from __future__ import annotations

import argparse
import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import VERSION  # noqa: E402

DIST_APP = ROOT / "dist" / "MultiRegionDownloader"
RELEASE_DIR = ROOT / "release"
SKIP_PARTS = {"data", "logs", "__pycache__", ".pytest_cache"}
SOURCE_SKIP_DIRS = {".venv", "build", "dist", "release", "data", "logs", "__pycache__",
                    ".git", ".idea", ".pytest_cache", "_internal"}
SOURCE_SKIP_SUFFIX = {".zip", ".pyc"}
SOURCE_SKIP_FILES = {"测试报告.pdf", "使用说明.pdf", "MultiRegionDownloader.exe"}


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _skip_source(rel: Path) -> bool:
    if any(part in SOURCE_SKIP_DIRS for part in rel.parts):
        return True
    if rel.parts[:2] == ("docs", "screenshots"):
        return True
    if rel.suffix in SOURCE_SKIP_SUFFIX or rel.name in SOURCE_SKIP_FILES:
        return True
    return False


def build_app_zip(version: str) -> Path:
    if not (DIST_APP / "MultiRegionDownloader.exe").exists():
        raise SystemExit(f"没有找到打包产物：{DIST_APP}\\MultiRegionDownloader.exe，请先运行 build.bat")
    if not (DIST_APP / "_internal").is_dir():
        raise SystemExit("缺少 _internal 目录，安装包结构不完整")
    files = [p for p in DIST_APP.rglob("*")
             if p.is_file() and not (set(p.relative_to(DIST_APP).parts) & SKIP_PARTS)]
    target = RELEASE_DIR / f"MultiRegionDownloader_v{version}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for item in files:
            archive.write(item, item.relative_to(DIST_APP).as_posix())
    print(f"[安装包] {target.name}  {target.stat().st_size / 1048576:.1f} MB  {len(files)} 个文件")
    return target


def build_source_zip(version: str) -> Path:
    files: list[Path] = []
    for item in ROOT.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(ROOT)
        if _skip_source(rel):
            continue
        files.append(item)
    target = RELEASE_DIR / f"MultiRegionDownloader_Source_v{version}.zip"
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for item in files:
            archive.write(item, item.relative_to(ROOT).as_posix())
    print(f"[源码包] {target.name}  {target.stat().st_size / 1048576:.1f} MB  {len(files)} 个文件")
    return target


def clean_old(version: str, keep: set[Path]) -> None:
    for item in RELEASE_DIR.glob("*"):
        if item.is_file() and item not in keep:
            item.unlink()
            print(f"[清理] {item.name}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", nargs="?", default=VERSION)
    args = parser.parse_args()
    version = args.version.lstrip("v")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    app_zip = build_app_zip(version)
    src_zip = build_source_zip(version)

    lines = [f"{sha256_of(app_zip)}  {app_zip.name}", f"{sha256_of(src_zip)}  {src_zip.name}"]
    sums = RELEASE_DIR / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[清单] {sums.name}")
    for line in lines:
        print("  " + line)
    clean_old(version, {app_zip, src_zip, sums})
    return 0


if __name__ == "__main__":
    sys.exit(main())
