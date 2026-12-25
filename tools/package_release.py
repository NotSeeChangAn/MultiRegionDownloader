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
SKIP_PARTS = {"data", "logs", "runtime", "__pycache__", ".pytest_cache"}
SOURCE_SKIP_DIRS = {".venv", "build", "dist", "release", "data", "logs", "runtime", "__pycache__",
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


def build_patch_zip(version: str, from_version: str) -> Path | None:
    """生成“从 from_version 升级”的增量包：只装与旧版不同的文件。

    旧版以 release 目录里的上一版安装包为准，找不到就跳过（仍可用完整包更新）。
    """
    import json
    import tempfile

    old_zip = RELEASE_DIR / f"MultiRegionDownloader_v{from_version}.zip"
    if not old_zip.exists():
        print(f"[增量包] 跳过：没有找到上一版安装包 {old_zip.name}")
        return None

    new_files = [p for p in DIST_APP.rglob("*")
                 if p.is_file() and not (set(p.relative_to(DIST_APP).parts) & SKIP_PARTS)]
    new_rel = {p.relative_to(DIST_APP).as_posix(): p for p in new_files}

    old_digest: dict[str, str] = {}
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(old_zip) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            rel = Path(info.filename).as_posix()
            if set(Path(rel).parts) & SKIP_PARTS:
                continue
            old_digest[rel] = hashlib.sha256(archive.read(info.filename)).hexdigest()

    changed: dict[str, dict] = {}
    for rel, path in new_rel.items():
        digest = sha256_of(path)
        if old_digest.get(rel) == digest:
            continue
        changed[rel] = {"size": path.stat().st_size, "sha256": digest}
    deleted = sorted(set(old_digest) - set(new_rel))

    target = RELEASE_DIR / f"MultiRegionDownloader_Patch_v{version}_from_{from_version}.zip"
    manifest = {"from": from_version, "to": version, "files": changed, "deleted": deleted}
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for rel in changed:
            archive.write(new_rel[rel], rel)
        archive.writestr("patch.json", json.dumps(manifest, ensure_ascii=False, indent=1))
    total = sum(item["size"] for item in changed.values())
    print(f"[增量包] {target.name}  {target.stat().st_size / 1048576:.1f} MB"
          f"（{len(changed)} 个文件，解开 {total / 1048576:.1f} MB，删除 {len(deleted)} 个）")
    return target


def clean_old(version: str, keep: set[Path]) -> None:
    for item in RELEASE_DIR.glob("*"):
        if item.is_file() and item not in keep:
            item.unlink()
            print(f"[清理] {item.name}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", nargs="?", default=VERSION)
    parser.add_argument("--from", dest="from_version", default="",
                        help="为哪个旧版本生成增量包，默认自动取 release 里最新的旧版")
    args = parser.parse_args()
    version = args.version.lstrip("v")

    RELEASE_DIR.mkdir(parents=True, exist_ok=True)
    from_version = args.from_version.lstrip("v")
    if not from_version:
        olds = sorted(
            (p for p in RELEASE_DIR.glob("MultiRegionDownloader_v*.zip")
             if p.stem.rsplit("_v", 1)[-1] != version),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        from_version = olds[0].stem.rsplit("_v", 1)[-1] if olds else ""

    app_zip = build_app_zip(version)
    src_zip = build_source_zip(version)
    patch_zip = build_patch_zip(version, from_version) if from_version else None

    built = [app_zip, src_zip] + ([patch_zip] if patch_zip else [])
    lines = [f"{sha256_of(item)}  {item.name}" for item in built]
    sums = RELEASE_DIR / "SHA256SUMS.txt"
    sums.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"[清单] {sums.name}")
    for line in lines:
        print("  " + line)
    clean_old(version, set(built) | {sums})
    return 0


if __name__ == "__main__":
    sys.exit(main())
