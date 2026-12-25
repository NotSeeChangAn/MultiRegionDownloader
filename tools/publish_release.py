"""把 release\\ 里的资产发布到 GitHub Releases。

用法：
    .venv\\Scripts\\python.exe tools\\publish_release.py 1.1.0 "更新说明"

令牌优先取环境变量 GH_TOKEN / GITHUB_TOKEN，其次读
%APPDATA%\\TelegramHub\\github_token.bin（Windows DPAPI 加密，仅本机本用户可解）。
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import VERSION  # noqa: E402

OWNER = "NotSeeChangAn"
REPO = "MultiRegionDownloader"
RELEASE_DIR = ROOT / "release"
API = "https://api.github.com"


def read_token() -> str:
    for key in ("GH_TOKEN", "GITHUB_TOKEN"):
        value = os.environ.get(key, "").strip()
        if value:
            return value
    path = Path(os.environ["APPDATA"]) / "TelegramHub" / "github_token.bin"
    if not path.exists():
        raise SystemExit("没有找到 GitHub 令牌：请设置 GH_TOKEN 或准备 %APPDATA%\\TelegramHub\\github_token.bin")
    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    raw = path.read_bytes()
    blob_in = DataBlob(len(raw), ctypes.cast(ctypes.create_string_buffer(raw), ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise SystemExit("令牌解密失败（不是当前 Windows 用户加密的文件？）")
    try:
        data = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return data.decode("utf-8").strip()


def headers(token: str) -> dict:
    return {
        "Authorization": f"token {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "MultiRegionDownloader-release",
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", nargs="?", default=VERSION)
    parser.add_argument("notes", nargs="?", default="")
    parser.add_argument("--draft", action="store_true")
    args = parser.parse_args()
    version = args.version.lstrip("v")
    tag = f"v{version}"
    notes = args.notes.strip() or f"v{version} 更新。"

    assets = sorted(p for p in RELEASE_DIR.glob("*") if p.is_file() and p.suffix in {".zip", ".txt"})
    if not assets:
        raise SystemExit("release\\ 下没有可上传的资产，请先运行 tools\\package_release.py")

    token = read_token()
    # 大文件走直连更稳；需要代理时设 GH_PROXY（如 http://127.0.0.1:10808）
    proxy = os.environ.get("GH_PROXY", "").strip() or None
    client = httpx.Client(headers=headers(token), timeout=None, follow_redirects=True, proxy=proxy)

    # 1) 复用或创建 Release
    response = client.get(f"{API}/repos/{OWNER}/{REPO}/releases/tags/{tag}")
    if response.status_code == 200:
        release = response.json()
        release_id = release["id"]
        print(f"[复用] Release {tag} id={release_id}")
        client.patch(f"{API}/repos/{OWNER}/{REPO}/releases/{release_id}",
                     json={"body": notes, "name": tag, "draft": args.draft}).raise_for_status()
    else:
        payload = {"tag_name": tag, "name": tag, "body": notes,
                   "draft": args.draft, "prerelease": False}
        created = client.post(f"{API}/repos/{OWNER}/{REPO}/releases", json=payload)
        if created.status_code >= 400:
            raise SystemExit(f"创建 Release 失败：{created.status_code} {created.text[:300]}")
        release = created.json()
        release_id = release["id"]
        print(f"[新建] Release {tag} id={release_id}")

    # 2) 覆盖同名资产
    existing = {item["name"]: item["id"] for item in release.get("assets", [])}
    for asset in assets:
        if asset.name in existing:
            client.delete(f"{API}/repos/{OWNER}/{REPO}/releases/assets/{existing[asset.name]}").raise_for_status()
            print(f"[删除旧资产] {asset.name}")
        upload_url = f"https://uploads.github.com/repos/{OWNER}/{REPO}/releases/{release_id}/assets"
        # 流式上传，避免把上百 MB 读进内存、也更容易在慢链路上保持连接
        with open(asset, "rb") as handle:
            resp = client.post(upload_url, params={"name": asset.name},
                               content=handle,
                               headers={"Content-Type": "application/zip"
                                        if asset.suffix == ".zip" else "text/plain",
                                        "Content-Length": str(asset.stat().st_size)})
        if resp.status_code >= 400:
            raise SystemExit(f"上传 {asset.name} 失败：{resp.status_code} {resp.text[:300]}")
        info = resp.json()
        print(f"[上传] {asset.name}  {info['size'] / 1048576:.1f} MB  digest={info.get('digest') or '-'}")

    final = client.get(f"{API}/repos/{OWNER}/{REPO}/releases/tags/{tag}").json()
    print(f"[完成] {final['html_url']}")
    for item in final["assets"]:
        print(f"   - {item['name']}  {item['size']} 字节  {item['browser_download_url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
