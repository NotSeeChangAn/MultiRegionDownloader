"""远程更新链路测试：检查版本 → 下载安装包 → 校验 → 解压。

只读取发布信息与安装包，不替换本机文件；替换流程见 tests/test_update_apply.ps1。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import DEFAULT_SETTINGS, VERSION  # noqa: E402
from app.update import check_update, download, extract, is_newer, sha256_of  # noqa: E402


def main() -> int:
    settings = dict(DEFAULT_SETTINGS)
    info = check_update(settings)
    print(f"最新版本：{info.version}（本地 {VERSION}）  资产 {info.asset_name}  "
          f"{info.asset_size / 1048576:.1f} MB")
    print(f"更新说明：{info.notes.splitlines()[0] if info.notes else '-'}")
    print(f"digest：{info.asset_digest or '-'}")
    if not is_newer(info.version) and "--force" not in sys.argv:
        print("本地已是最新，跳过下载（加 --force 可强制走一遍下载）")
        return 0

    work = Path(tempfile.mkdtemp(prefix="mrd_update_"))
    last = {"pct": -1}

    def progress(done: int, total: int) -> None:
        pct = int(done * 100 / total) if total else 0
        if pct >= last["pct"] + 25:
            last["pct"] = pct
            print(f"  下载 {pct}%  {done / 1048576:.1f}/{total / 1048576:.1f} MB")

    if "--asset" in sys.argv:
        # 网络慢时用本地已有的安装包走后续校验（等价于下载完成的文件）
        package = Path(sys.argv[sys.argv.index("--asset") + 1]).resolve()
        print(f"使用本地安装包：{package}  {package.stat().st_size} 字节")
    else:
        package = download(info, work / "pkg", settings, progress)
        print(f"下载完成：{package}  {package.stat().st_size} 字节")
    if info.asset_digest.startswith("sha256:"):
        assert sha256_of(package) == info.asset_digest.split(":", 1)[1], "SHA256 不一致"
        print("SHA256 校验通过")

    root = extract(package, work / "build")
    exe = root / "MultiRegionDownloader.exe"
    assert exe.exists() and (root / "_internal").is_dir()
    local = ROOT / "dist" / "MultiRegionDownloader" / "MultiRegionDownloader.exe"
    if local.exists():
        same = sha256_of(exe) == sha256_of(local)
        print(f"解压出的 exe SHA256 与本机打包一致：{same}")
    print(f"解压目录：{root}")
    print("TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
