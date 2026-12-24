"""远程更新：从 GitHub Releases 检查新版本、下载安装包并完成替换。

安装包是 onedir 形式的压缩包，内含 `MultiRegionDownloader.exe` 与 `_internal`。
替换动作不能在正在运行的程序里做，所以下载完成后会启动解压出来的新 exe，
带上 `--apply-update <安装目录> <旧进程 PID>` 参数；旧进程退出后由新 exe
把文件覆盖到安装目录，再启动正式程序。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from app.config import APP_NAME_EN, BASE_DIR, VERSION

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
EXE_NAME = "MultiRegionDownloader.exe"
ASSET_PREFIX = "MultiRegionDownloader_v"
DEFAULT_OWNER = "NotSeeChangAn"
DEFAULT_REPO = "MultiRegionDownloader"
PROXY_PORTS = (10808, 10809, 7890, 1080)


class UpdateError(RuntimeError):
    """更新过程中的可展示错误。"""


@dataclass
class ReleaseInfo:
    version: str
    tag: str
    notes: str
    page_url: str
    asset_name: str
    asset_url: str
    asset_size: int
    asset_digest: str = ""


# ---------------------------------------------------------------- 版本
def parse_version(text: str) -> tuple[int, ...]:
    parts: list[int] = []
    for chunk in str(text).strip().lstrip("vV").replace("-", ".").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if digits:
            parts.append(int(digits))
    while len(parts) < 3:
        parts.append(0)
    return tuple(parts[:4])


def is_newer(candidate: str, current: str = VERSION) -> bool:
    return parse_version(candidate) > parse_version(current)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


# ---------------------------------------------------------------- 网络
def _port_open(host: str, port: int, timeout: float = 0.12) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def proxy_candidates(settings: dict) -> list[str | None]:
    """按“用户指定 → 直连 → 本机常见代理端口”的顺序尝试。"""
    ordered: list[str | None] = []
    configured = str(settings.get("update_proxy") or "").strip()
    if configured:
        ordered.append(configured)
    ordered.append(None)
    for port in PROXY_PORTS:
        if _port_open("127.0.0.1", port):
            ordered.append(f"http://127.0.0.1:{port}")
            ordered.append(f"socks5://127.0.0.1:{port}")
    seen: set = set()
    unique = []
    for item in ordered:
        key = item or "direct"
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
    return unique


def _headers() -> dict:
    return {
        "User-Agent": f"{APP_NAME_EN}/{VERSION}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _client(proxy: str | None, timeout: float = 15.0) -> httpx.Client:
    return httpx.Client(proxy=proxy, timeout=timeout, headers=_headers(),
                        follow_redirects=True, trust_env=False)


def _repo(settings: dict) -> tuple[str, str]:
    owner = str(settings.get("update_owner") or DEFAULT_OWNER).strip()
    repo = str(settings.get("update_repo") or DEFAULT_REPO).strip()
    return owner, repo


def _get_json(settings: dict, url: str) -> dict:
    """逐个网络通道请求接口；404 只代表当前通道没拿到，换下一个再试。"""
    errors: list[str] = []
    only_404 = True
    for proxy in proxy_candidates(settings):
        label = proxy or "直连"
        for attempt in range(2):
            try:
                with _client(proxy) as client:
                    response = client.get(url)
                if response.status_code in (403, 404):
                    errors.append(f"{label}：HTTP {response.status_code}")
                    if response.status_code == 403:
                        only_404 = False
                    break
                response.raise_for_status()
                return response.json()
            except Exception as exc:  # noqa: BLE001
                only_404 = False
                errors.append(f"{label}：{exc}")
                time.sleep(1.0)
    if only_404:
        raise UpdateError("代码库或发布页不存在（404），请确认发布源 owner/repo 与网络是否正常")
    raise UpdateError("连接 GitHub 失败：" + "；".join(errors[-2:]))


def check_update(settings: dict) -> ReleaseInfo:
    """读取最新 Release；返回的版本可能不大于当前版本，由调用方判断。"""
    owner, repo = _repo(settings)
    data = _get_json(settings, f"{GITHUB_API}/repos/{owner}/{repo}/releases/latest")
    tag = str(data.get("tag_name") or "")
    if not tag:
        raise UpdateError("发布信息里没有版本号")
    assets = data.get("assets") or []
    asset = None
    for item in assets:
        name = str(item.get("name") or "")
        if name.startswith(ASSET_PREFIX) and name.lower().endswith(".zip"):
            asset = item
            break
    if asset is None:
        raise UpdateError("最新版本没有找到安装包（MultiRegionDownloader_v*.zip）")
    return ReleaseInfo(
        version=tag.lstrip("vV"),
        tag=tag,
        notes=str(data.get("body") or "").strip(),
        page_url=str(data.get("html_url") or ""),
        asset_name=str(asset.get("name") or ""),
        asset_url=str(asset.get("browser_download_url") or ""),
        asset_size=int(asset.get("size") or 0),
        asset_digest=str(asset.get("digest") or ""),
    )


def download(info: ReleaseInfo, target_dir: Path, settings: dict,
             progress: Callable[[int, int], None] | None = None) -> Path:
    """下载安装包到 target_dir，返回文件路径（含 SHA256 校验）。"""
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / info.asset_name
    partial = dest.with_suffix(dest.suffix + ".part")
    errors: list[str] = []
    for proxy in proxy_candidates(settings):
        try:
            with _client(proxy, timeout=60.0) as client:
                with client.stream("GET", info.asset_url) as response:
                    response.raise_for_status()
                    total = int(response.headers.get("content-length") or info.asset_size or 0)
                    done = 0
                    with open(partial, "wb") as handle:
                        for chunk in response.iter_bytes(262144):
                            handle.write(chunk)
                            done += len(chunk)
                            if progress:
                                progress(done, total or done)
            partial.replace(dest)
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{proxy or '直连'}：{exc}")
            partial.unlink(missing_ok=True)
    else:
        raise UpdateError("下载安装包失败：" + "；".join(errors[-2:]))

    if info.asset_size and dest.stat().st_size != info.asset_size:
        raise UpdateError(f"安装包大小不符（{dest.stat().st_size} / {info.asset_size} 字节）")
    if info.asset_digest.startswith("sha256:"):
        expected = info.asset_digest.split(":", 1)[1].lower()
        actual = sha256_of(dest)
        if actual != expected:
            raise UpdateError("安装包 SHA256 校验失败")
    return dest


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def extract(package: Path, work_dir: Path) -> Path:
    """解压安装包，返回新版本 exe 所在目录。"""
    if work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)
    if work_dir.exists():  # 上一次的文件被占用/杀毒锁住，换一个目录解压
        work_dir = work_dir.with_name(f"{work_dir.name}-{int(time.time())}")
    work_dir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(package) as archive:
            archive.extractall(work_dir)
    except zipfile.BadZipFile as exc:
        raise UpdateError(f"安装包已损坏：{exc}") from exc
    except PermissionError as exc:
        raise UpdateError(f"解压失败，文件可能被占用或被安全软件拦截：{exc}") from exc
    exe = None
    for candidate in work_dir.rglob(EXE_NAME):
        exe = candidate
        break
    if exe is None:
        raise UpdateError(f"安装包里没有找到 {EXE_NAME}")
    root = exe.parent
    if not (root / "_internal").is_dir():
        raise UpdateError("安装包结构不完整（缺少 _internal）")
    return root


def launch_apply(new_root: Path, install_dir: Path) -> None:
    """启动新版本的 exe 完成替换，当前进程随后需要退出。"""
    exe = new_root / EXE_NAME
    if not exe.exists():
        raise UpdateError("解压后的程序不存在，无法完成更新")
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | \
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    subprocess.Popen(
        [str(exe), "--apply-update", str(install_dir), str(os.getpid())],
        cwd=str(new_root), close_fds=True, creationflags=flags,
    )


# ---------------------------------------------------------------- 替换
def _wait_process_exit(pid: int, timeout: float = 120.0) -> None:
    if pid <= 0:
        return
    if os.name != "nt":
        time.sleep(2.0)
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(0x00100000, False, int(pid))  # SYNCHRONIZE
    if not handle:
        time.sleep(1.5)
        return
    try:
        kernel32.WaitForSingleObject(handle, int(timeout * 1000))
    finally:
        kernel32.CloseHandle(handle)
    time.sleep(0.8)


def _copy_tree(source: Path, target: Path, attempts: int = 40) -> int:
    skip = {"data", "logs", "exports"}
    files = [p for p in source.rglob("*")
             if p.is_file() and p.relative_to(source).parts[0] not in skip]
    pending = files
    for _ in range(attempts):
        remaining: list[Path] = []
        for item in pending:
            dest = target / item.relative_to(source)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, dest)
            except (PermissionError, OSError):
                remaining.append(item)
        if not remaining:
            return len(files)
        pending = remaining
        time.sleep(0.75)
    raise UpdateError(f"{len(pending)} 个文件被占用，未能替换")


def apply_update(new_root: Path, install_dir: Path, wait_pid: int = 0,
                 log_path: Path | None = None) -> None:
    """把 new_root 里的文件覆盖到 install_dir，然后启动新程序。"""
    lines: list[str] = []

    def note(text: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"[{stamp}] {text}")
        log.info("更新：%s", text)

    try:
        note(f"等待旧进程 {wait_pid} 退出")
        _wait_process_exit(wait_pid)
        note(f"开始替换：{new_root} → {install_dir}")
        count = _copy_tree(new_root, install_dir)
        note(f"已替换 {count} 个文件")
        exe = install_dir / EXE_NAME
        note(f"启动新版本：{exe}")
        subprocess.Popen([str(exe)], cwd=str(install_dir), close_fds=True)
        note("完成")
    except Exception as exc:  # noqa: BLE001
        note(f"失败：{exc}")
        raise
    finally:
        if log_path is not None:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                log_path.write_text("\n".join(lines), encoding="utf-8")
            except OSError:
                pass


def apply_log_path() -> Path:
    return Path(os.environ.get("TEMP", str(BASE_DIR))) / "MultiRegionDownloader_update.log"


def run_apply_from_argv(argv: list[str]) -> int:
    """处理 `--apply-update <安装目录> [PID]`，返回进程退出码。"""
    try:
        index = argv.index("--apply-update")
    except ValueError:
        return 2
    rest = argv[index + 1:]
    if not rest:
        return 2
    install_dir = Path(rest[0]).resolve()
    pid = 0
    for item in rest[1:]:
        if item.isdigit():
            pid = int(item)
            break
    new_root = Path(sys.executable).resolve().parent
    try:
        apply_update(new_root, install_dir, pid, apply_log_path())
    except Exception:  # noqa: BLE001
        log.exception("应用更新失败")
        return 1
    return 0
