"""验证增量补丁：把补丁打在旧版目录上，结果应与新版 dist 完全一致。

用法：
    python tests/test_patch_apply.py <旧版安装包.zip> <补丁包.zip> [新版dist目录]
"""
from __future__ import annotations

import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.update import apply_patch, extract, sha256_of  # noqa: E402

SKIP = {"data", "logs", "exports"}


def _tree(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in root.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(root).as_posix()
        if rel.split("/")[0] in SKIP:
            continue
        result[rel] = sha256_of(item)
    return result


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    old_zip = Path(sys.argv[1]).resolve()
    patch_zip = Path(sys.argv[2]).resolve()
    new_dir = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else ROOT / "dist" / "MultiRegionDownloader"

    # 补丁是给“旧版本”用的，这里把当前版本号当成旧版本，才能通过补丁的版本校验
    import re

    from app.update import updater

    match = re.search(r"_from_([\d.]+)\.zip$", patch_zip.name)
    if match:
        updater.VERSION = match.group(1)
        print(f"以旧版本 v{updater.VERSION} 的身份应用补丁")

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "install"
        with zipfile.ZipFile(old_zip) as archive:
            archive.extractall(target)
        print(f"旧版已解压：{target}（{len(_tree(target))} 个文件）")

        patch_root = extract(patch_zip, Path(tmp) / "patch", patch=True)
        print(f"补丁已解压：{patch_root}")
        apply_patch(patch_root, target)

        got = _tree(target)
        want = _tree(new_dir)

        missing = sorted(set(want) - set(got))
        extra = sorted(set(got) - set(want))
        diff = sorted(rel for rel in set(want) & set(got) if want[rel] != got[rel])
        print(f"打补丁后：{len(got)} 个文件；目标：{len(want)} 个文件")
        print(f"缺失 {len(missing)}，多余 {len(extra)}，内容不一致 {len(diff)}")
        for name, items in (("缺失", missing), ("多余", extra), ("不一致", diff)):
            for rel in items[:10]:
                print(f"  [{name}] {rel}")
        ok = not (missing or extra or diff)
        print("结果：" + ("一致 ✅" if ok else "不一致 ❌"))
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
