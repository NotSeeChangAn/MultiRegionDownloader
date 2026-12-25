"""Android SDK 定位、环境检查与首次安装引导。

只负责"找到/引导安装"官方 SDK，不捆绑、不静默下载：
安装前必须把包名、估算大小与许可提示交给界面展示，用户确认后才执行。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

ANDROID_PLATFORM_REF = "android-34"
DEFAULT_SYSTEM_IMAGE = "system-images;android-34;google_apis;x86_64"

# (包名, 估算下载大小, 说明)
REQUIRED_PACKAGES: tuple[tuple[str, str, str], ...] = (
    ("platform-tools", "约 12 MB", "adb / fastboot"),
    ("emulator", "约 320 MB", "Android Emulator 主程序"),
    (DEFAULT_SYSTEM_IMAGE, "约 1.4 GB", "Android 14（API 34）x86_64 系统镜像"),
)
OPTIONAL_PACKAGES: tuple[tuple[str, str, str], ...] = (
    ("platforms;android-34", "约 60 MB", "SDK Platform（编译/工具需要）"),
    ("cmdline-tools;latest", "约 130 MB", "sdkmanager / avdmanager"),
)

_CANDIDATE_ROOTS = (
    r"%LOCALAPPDATA%\Android\Sdk",
    r"%USERPROFILE%\AppData\Local\Android\Sdk",
    r"C:\Android\Sdk",
    r"D:\Android\Sdk",
    r"C:\platform-tools",
)


class SdkError(RuntimeError):
    pass


@dataclass
class SdkInfo:
    root: str = ""
    adb: str = ""
    emulator: str = ""
    avdmanager: str = ""
    sdkmanager: str = ""
    java: str = ""
    emulator_version: str = ""
    system_images: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def has_platform_tools(self) -> bool:
        return bool(self.adb and Path(self.adb).exists())

    @property
    def has_emulator(self) -> bool:
        return bool(self.emulator and Path(self.emulator).exists())

    @property
    def has_avdmanager(self) -> bool:
        return bool(self.avdmanager and Path(self.avdmanager).exists())

    @property
    def ready(self) -> bool:
        return self.has_platform_tools and self.has_emulator and self.has_avdmanager

    def summary(self) -> str:
        if self.ready:
            return f"SDK 就绪：{self.root}"
        if not self.root:
            return "未找到 Android SDK"
        return "SDK 不完整：" + "、".join(self.problems or ["缺少组件"])


def _expand(path: str) -> str:
    return os.path.expandvars(os.path.expanduser(path))


def candidate_roots(extra: str | None = None) -> list[str]:
    roots: list[str] = []
    for value in (extra, os.environ.get("ANDROID_SDK_ROOT"), os.environ.get("ANDROID_HOME")):
        if value:
            roots.append(_expand(value))
    roots.extend(_expand(p) for p in _CANDIDATE_ROOTS)
    out: list[str] = []
    for root in roots:
        if root and root not in out:
            out.append(root)
    return out


def find_java(explicit: str | None = None) -> str:
    if explicit:
        candidate = Path(_expand(explicit)) / "bin" / "java.exe"
        if candidate.exists():
            return str(candidate)
        if Path(_expand(explicit)).exists() and Path(_expand(explicit)).suffix.lower() == ".exe":
            return _expand(explicit)
    home = os.environ.get("JAVA_HOME")
    if home:
        candidate = Path(home) / "bin" / "java.exe"
        if candidate.exists():
            return str(candidate)
    found = shutil.which("java")
    if found:
        return found
    for root in (r"C:\Program Files\Android\Android Studio\jbr",
                 r"C:\Program Files\Java", r"C:\Program Files\Eclipse Adoptium"):
        base = Path(root)
        if not base.exists():
            continue
        if (base / "bin" / "java.exe").exists():
            return str(base / "bin" / "java.exe")
        for child in sorted(base.glob("jdk*"), reverse=True):
            if (child / "bin" / "java.exe").exists():
                return str(child / "bin" / "java.exe")
    return ""


def _cmdline_bin(root: Path) -> Path | None:
    for rel in ("cmdline-tools/latest/bin", "cmdline-tools/bin", "tools/bin"):
        folder = root / rel
        if (folder / "avdmanager.bat").exists() or (folder / "avdmanager").exists():
            return folder
    return None


def detect(explicit_root: str | None = None) -> SdkInfo:
    info = SdkInfo()
    for root in candidate_roots(explicit_root):
        path = Path(root)
        if not path.exists():
            continue
        adb = path / "platform-tools" / "adb.exe"
        emulator = path / "emulator" / "emulator.exe"
        if not adb.exists() and not emulator.exists():
            continue
        info.root = str(path)
        info.adb = str(adb) if adb.exists() else ""
        info.emulator = str(emulator) if emulator.exists() else ""
        cmd_bin = _cmdline_bin(path)
        if cmd_bin:
            info.avdmanager = str(cmd_bin / "avdmanager.bat")
            info.sdkmanager = str(cmd_bin / "sdkmanager.bat")
        break
    info.java = find_java()
    if not info.root:
        info.problems.append("未找到 Android SDK 目录（需要 platform-tools 与 emulator）")
    if info.root:
        if not info.adb:
            info.problems.append("缺少 platform-tools（adb）")
        if not info.emulator:
            info.problems.append("缺少 emulator")
        if not info.avdmanager:
            info.problems.append("缺少 cmdline-tools（avdmanager）")
        if not info.java:
            info.problems.append("未找到 Java 运行时（sdkmanager 需要 JDK 17+）")
        info.system_images = list_system_images(info)
        if not info.system_images:
            info.problems.append("未安装任何系统镜像")
        info.emulator_version = emulator_version(info)
    return info


def emulator_version(info: SdkInfo) -> str:
    if not info.has_emulator:
        return ""
    try:
        proc = subprocess.run([info.emulator, "-version"], capture_output=True, text=True,
                              timeout=20, shell=False, encoding="utf-8", errors="replace")
        first = (proc.stdout or proc.stderr).strip().splitlines()
        return first[0].strip() if first else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def list_system_images(info: SdkInfo) -> list[str]:
    if not info.root:
        return []
    base = Path(info.root) / "system-images"
    if not base.exists():
        return []
    images: list[str] = []
    for abi_dir in base.glob("*/*/*"):
        if not abi_dir.is_dir():
            continue
        api = abi_dir.parent.parent.name
        tag = abi_dir.parent.name
        abi = abi_dir.name
        if (abi_dir / "system.img").exists() or (abi_dir / "x86_64").exists() or any(abi_dir.iterdir()):
            images.append(f"system-images;{api};{tag};{abi}")
    return sorted(set(images))


def env_for_sdk(info: SdkInfo, avd_home: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    if info.root:
        env["ANDROID_SDK_ROOT"] = info.root
        env["ANDROID_HOME"] = info.root
        parts = [str(Path(info.root) / "platform-tools"), str(Path(info.root) / "emulator")]
        env["PATH"] = os.pathsep.join(parts + [env.get("PATH", "")])
    if avd_home:
        env["ANDROID_AVD_HOME"] = avd_home
    if info.java:
        java_home = str(Path(info.java).parent.parent)
        env["JAVA_HOME"] = java_home
        env["PATH"] = os.pathsep.join([str(Path(info.java).parent), env.get("PATH", "")])
    return env


def install_plan(include_optional: bool = False) -> list[dict]:
    plan = [{"package": p, "size": s, "desc": d} for p, s, d in REQUIRED_PACKAGES]
    if include_optional:
        plan.extend({"package": p, "size": s, "desc": d} for p, s, d in OPTIONAL_PACKAGES)
    return plan


def install_command(info_root: str, packages: list[str]) -> list[str]:
    """返回 sdkmanager 安装命令。cmdline-tools 不存在时使用官方 zip 引导，本函数只处理已有 sdkmanager 的情形。"""
    root = Path(info_root)
    bin_dir = _cmdline_bin(root) if root.exists() else None
    sdkmanager = (bin_dir / "sdkmanager.bat") if bin_dir else (root / "cmdline-tools" / "latest" / "bin" / "sdkmanager.bat")
    return [str(sdkmanager), f"--sdk_root={root}", *packages]


def run_install(info_root: str, packages: list[str], on_line=None, should_stop=None,
                timeout: int = 3600) -> tuple[int, str]:
    """执行 sdkmanager 安装，流式回传输出。返回 (returncode, 末尾输出)。"""
    cmd = install_command(info_root, packages)
    if not Path(cmd[0]).exists():
        raise SdkError("未找到 sdkmanager，请先安装 Android Studio 或 cmdline-tools")
    java = find_java()
    env = dict(os.environ)
    if java:
        env["JAVA_HOME"] = str(Path(java).parent.parent)
        env["PATH"] = os.pathsep.join([str(Path(java).parent), env.get("PATH", "")])
    logger.info("安装 Android SDK 组件：%s", " ".join(cmd))
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", shell=False, env=env,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    tail: list[str] = []
    try:
        if proc.stdin:
            proc.stdin.write("y\n" * 40)
            proc.stdin.flush()
            proc.stdin.close()
        assert proc.stdout is not None
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                tail.append(line)
                tail[:] = tail[-400:]
                if on_line:
                    on_line(line)
            if should_stop and should_stop():
                proc.terminate()
                break
        proc.wait(timeout=timeout)
    finally:
        if proc.poll() is None:
            proc.kill()
    return proc.returncode or 0, "\n".join(tail)


def check_acceleration(info: SdkInfo) -> dict:
    """调用 emulator -accel-check，返回 {'ok': bool, 'detail': str}。"""
    if not info.has_emulator:
        return {"ok": False, "detail": "未找到 emulator"}
    try:
        proc = subprocess.run([info.emulator, "-accel-check"], capture_output=True, text=True,
                              timeout=40, shell=False, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "detail": f"检测失败：{exc}"}
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    ok = proc.returncode == 0 and "is installed and usable" in text.lower()
    return {"ok": ok, "detail": text or "无输出"}


def parse_api_level(image: str) -> int:
    match = re.search(r"android-(\d+)", image)
    return int(match.group(1)) if match else 0
