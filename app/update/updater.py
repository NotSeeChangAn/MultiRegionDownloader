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
import math
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import httpx

from app.config import APP_NAME_EN, BASE_DIR, VERSION
from app.update.sources import (Source, network_paths,
                                rank as source_rank, remember as remember_source)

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
    is_patch: bool = False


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
    """按“用户指定 → 直连 → 本机常见代理端口”的顺序尝试（接口查询用）。"""
    return network_paths(settings)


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


def _pick_asset(assets: list, version: str) -> tuple[dict | None, bool]:
    """优先选“从当前版本升级”的增量补丁，没有再退回完整安装包。"""
    patch_prefix = f"MultiRegionDownloader_Patch_v{version}_from_{VERSION}"
    for item in assets:
        name = str(item.get("name") or "")
        if name.startswith(patch_prefix) and name.lower().endswith(".zip"):
            return item, True
    for item in assets:
        name = str(item.get("name") or "")
        if name.startswith(ASSET_PREFIX) and name.lower().endswith(".zip"):
            return item, False
    return None, False


def check_update(settings: dict) -> ReleaseInfo:
    """读取最新 Release；返回的版本可能不大于当前版本，由调用方判断。"""
    owner, repo = _repo(settings)
    data = _get_json(settings, f"{GITHUB_API}/repos/{owner}/{repo}/releases/latest")
    tag = str(data.get("tag_name") or "")
    if not tag:
        raise UpdateError("发布信息里没有版本号")
    version = tag.lstrip("vV")
    asset, is_patch = _pick_asset(data.get("assets") or [], version)
    if asset is None:
        raise UpdateError("最新版本没有找到安装包（MultiRegionDownloader_v*.zip）")
    return ReleaseInfo(
        version=version,
        tag=tag,
        notes=str(data.get("body") or "").strip(),
        page_url=str(data.get("html_url") or ""),
        asset_name=str(asset.get("name") or ""),
        asset_url=str(asset.get("browser_download_url") or ""),
        asset_size=int(asset.get("size") or 0),
        asset_digest=str(asset.get("digest") or ""),
        is_patch=is_patch,
    )


# ---------------------------------------------------------------- 下载
def _range_total(source: Source, fallback: int) -> tuple[bool, int]:
    """探测是否支持分段，返回（是否支持, 总字节数）。"""
    headers = {"User-Agent": "MultiRegionDownloader/update", "Range": "bytes=0-0"}
    try:
        with httpx.Client(proxy=source.proxy, timeout=12.0, headers=headers,
                          follow_redirects=True, trust_env=False) as client:
            response = client.get(source.url)
        if response.status_code == 206:
            content_range = response.headers.get("content-range") or ""
            total = 0
            if "/" in content_range:
                tail = content_range.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    total = int(tail)
            return True, total or fallback
        if response.status_code == 200:
            return False, int(response.headers.get("content-length") or fallback)
    except Exception as exc:  # noqa: BLE001
        log.debug("Range 探测失败：%s", exc)
    return False, fallback


def _stream_download(source: Source, url: str, partial: Path,
                     progress: Callable[[int, int], None] | None,
                     offset: int = 0) -> int:
    """单连接下载；offset>0 时尝试续传。返回写入字节数。"""
    headers = {"User-Agent": "MultiRegionDownloader/update"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    mode = "ab" if offset else "wb"
    wrote = 0
    with httpx.Client(proxy=source.proxy, timeout=60.0, headers=headers,
                      follow_redirects=True, trust_env=False) as client:
        with client.stream("GET", url) as response:
            response.raise_for_status()
            total = int(response.headers.get("content-length") or 0) + offset
            with open(partial, mode) as handle:
                for chunk in response.iter_bytes(262144):
                    handle.write(chunk)
                    wrote += len(chunk)
                    if progress:
                        progress(offset + wrote, total or offset + wrote)
    return wrote


def _segment_worker(source: Source, url: str, seg_path: Path, start: int, end: int,
                    report: Callable[[int], None], stop: threading.Event) -> None:
    """下载 [start, end] 区间，支持用已有文件续传。"""
    have = seg_path.stat().st_size if seg_path.exists() else 0
    if have >= end - start + 1:
        report(0)
        return
    headers = {"User-Agent": "MultiRegionDownloader/update",
               "Range": f"bytes={start + have}-{end}"}
    with httpx.Client(proxy=source.proxy, timeout=60.0, headers=headers,
                      follow_redirects=True, trust_env=False) as client:
        with client.stream("GET", url) as response:
            if response.status_code not in (200, 206):
                raise UpdateError(f"分段请求失败（HTTP {response.status_code}）")
            with open(seg_path, "ab") as handle:
                for chunk in response.iter_bytes(131072):
                    if stop.is_set():
                        raise UpdateError("已取消")
                    handle.write(chunk)
                    report(len(chunk))


def _segmented_download(source: Source, url: str, partial: Path, total: int, threads: int,
                        progress: Callable[[int, int], None] | None) -> None:
    """把文件切成若干段并发下载，再拼成一个文件；已下好的段落可续传。"""
    count = max(1, min(threads, math.ceil(total / (2 * 1048576))))
    size = math.ceil(total / count)
    ranges = []
    for index in range(count):
        start = index * size
        end = min(total - 1, start + size - 1)
        if start > end:
            break
        ranges.append((index, start, end))

    done = {"bytes": sum(
        min((partial.with_suffix(partial.suffix + f".seg{i}").stat().st_size
             if partial.with_suffix(partial.suffix + f".seg{i}").exists() else 0),
            end - start + 1)
        for i, start, end in ranges)}
    lock = threading.Lock()
    stop = threading.Event()

    def report(chunk: int) -> None:
        with lock:
            done["bytes"] += chunk
            if progress:
                progress(min(done["bytes"], total), total)

    def run(item: tuple[int, int, int]) -> None:
        index, start, end = item
        seg = partial.with_suffix(partial.suffix + f".seg{index}")
        for attempt in range(3):
            try:
                _segment_worker(source, url, seg, start, end, report, stop)
                return
            except UpdateError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("分段 %s 第 %s 次失败：%s", index, attempt + 1, exc)
                time.sleep(1.0 + attempt)
        raise UpdateError(f"分段 {index} 多次失败")

    try:
        with ThreadPoolExecutor(max_workers=count) as pool:
            futures = [pool.submit(run, item) for item in ranges]
            for future in futures:
                future.result()
    except Exception:
        stop.set()
        raise

    with open(partial, "wb") as target:
        for index, _, _ in ranges:
            seg = partial.with_suffix(partial.suffix + f".seg{index}")
            with open(seg, "rb") as handle:
                shutil.copyfileobj(handle, target, 1 << 20)
            seg.unlink(missing_ok=True)


def download(info: ReleaseInfo, target_dir: Path, settings: dict,
             progress: Callable[[int, int], None] | None = None) -> Path:
    """下载安装包（或增量补丁）到 target_dir，返回文件路径（含 SHA256 校验）。

    通道按实测速度排序；支持分段的服务器会并发下载并续传未完成的段落。
    """
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / info.asset_name
    partial = dest.with_suffix(dest.suffix + ".part")
    if dest.exists() and info.asset_size and dest.stat().st_size == info.asset_size:
        if not info.asset_digest or sha256_of(dest) == info.asset_digest.split(":", 1)[1].lower():
            if progress:
                progress(info.asset_size, info.asset_size)
            return dest

    try:
        threads = int(settings.get("update_threads") or 4)
    except (TypeError, ValueError):
        threads = 4
    threads = max(1, min(threads, 8))

    errors: list[str] = []
    for source in source_rank(settings, info.asset_url):
        try:
            supports, total = _range_total(source, info.asset_size)
            total = total or info.asset_size
            if supports and total and threads > 1:
                log.info("更新下载：%s 分段 %s 线程，共 %s 字节", source.label, threads, total)
                _segmented_download(source, info.asset_url, partial, total, threads, progress)
            else:
                log.info("更新下载：%s 单连接", source.label)
                _stream_download(source, info.asset_url, partial, progress)
            partial.replace(dest)
            remember_source(info.asset_url, settings, source)
            break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{source.label}：{exc}")
            for leftover in partial.parent.glob(partial.name + "*"):
                leftover.unlink(missing_ok=True)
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


def extract(package: Path, work_dir: Path, patch: bool = False) -> Path:
    """解压安装包（或增量补丁），返回可直接覆盖安装目录的那一层目录。

    完整包要求 exe 与 `_internal` 同级；补丁包只校验 patch.json 与文件指纹。
    """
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

    if patch:
        return _verify_patch(work_dir)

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


def _verify_patch(root: Path) -> Path:
    """校验补丁包里的文件指纹，返回补丁根目录。"""
    manifest = root / "patch.json"
    if not manifest.exists():
        raise UpdateError("补丁包缺少 patch.json")
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise UpdateError(f"补丁描述损坏：{exc}") from exc
    if str(data.get("from") or "").lstrip("vV") not in ("", VERSION):
        raise UpdateError("补丁包与当前版本不匹配，请改用完整安装包")
    files = data.get("files") or {}
    if not files:
        raise UpdateError("补丁包里没有文件清单")
    for rel, info in files.items():
        target = root / rel
        if not target.exists():
            raise UpdateError(f"补丁缺少文件：{rel}")
        if target.stat().st_size != int(info.get("size", -1)):
            raise UpdateError(f"补丁文件大小不符：{rel}")
        if sha256_of(target) != str(info.get("sha256", "")).lower():
            raise UpdateError(f"补丁文件校验失败：{rel}")
    if not (root / EXE_NAME).exists():
        raise UpdateError("补丁包里没有主程序")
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


def launch_apply_patch(patch_root: Path, install_dir: Path) -> None:
    """增量补丁：由当前这份安装好的 exe 自己写补丁，写完再启动。"""
    exe = install_dir / EXE_NAME
    if not exe.exists():
        exe = Path(sys.executable)
    if not exe.exists():
        raise UpdateError("找不到当前程序，无法应用补丁")
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | \
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
    subprocess.Popen(
        [str(exe), "--apply-patch", str(install_dir), str(patch_root), str(os.getpid())],
        cwd=str(install_dir), close_fds=True, creationflags=flags,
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


def _copy_tree(source: Path, target: Path, attempts: int = 40,
               skip_files: set[str] | None = None) -> int:
    skip = {"data", "logs", "exports"}
    skip_files = skip_files or set()
    files = [p for p in source.rglob("*")
             if p.is_file() and p.relative_to(source).parts[0] not in skip
             and p.relative_to(source).as_posix() not in skip_files]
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


def apply_patch(patch_root: Path, install_dir: Path, wait_pid: int = 0,
                log_path: Path | None = None) -> None:
    """把增量补丁覆盖到安装目录（不启动新程序，按需删除旧文件）。"""
    lines: list[str] = []

    def note(text: str) -> None:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"[{stamp}] {text}")
        log.info("补丁：%s", text)

    try:
        note(f"等待旧进程 {wait_pid} 退出")
        _wait_process_exit(wait_pid)
        count = _copy_tree(patch_root, install_dir, skip_files={"patch.json"})
        note(f"已写入 {count} 个文件")
        manifest = patch_root / "patch.json"
        if manifest.exists():
            try:
                data = json.loads(manifest.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            for rel in data.get("deleted") or []:
                target = install_dir / str(rel)
                try:
                    if target.is_file():
                        target.unlink()
                        note(f"已删除 {rel}")
                except OSError as exc:
                    note(f"删除 {rel} 失败：{exc}")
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
    """处理替换类启动参数，返回进程退出码。

    --apply-update <安装目录> [PID]     ：当前 exe 就是新版本，把自己覆盖过去
    --apply-patch <安装目录> <补丁目录> [PID]：把补丁目录里的文件写进安装目录
    """
    if "--apply-patch" in argv:
        rest = argv[argv.index("--apply-patch") + 1:]
        if len(rest) < 2:
            return 2
        install_dir = Path(rest[0]).resolve()
        patch_root = Path(rest[1]).resolve()
        pid = 0
        for item in rest[2:]:
            if item.isdigit():
                pid = int(item)
                break
        try:
            apply_patch(patch_root, install_dir, pid, apply_log_path())
        except Exception:  # noqa: BLE001
            log.exception("应用补丁失败")
            return 1
        try:
            subprocess.Popen([str(install_dir / EXE_NAME)], cwd=str(install_dir),
                             close_fds=True)
        except OSError:
            log.exception("补丁写入完成，但启动新版本失败")
            return 1
        return 0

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
