"""AVD（Android Virtual Device）创建、克隆、删除与配置。

全部通过官方 avdmanager + AVD 目录操作实现；不伪造设备。
AVD 目录默认放在项目 runtime/android/avd 下，保证每台设备数据独立、可整体迁移。
"""
from __future__ import annotations

import configparser
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from app.android import sdk as sdk_mod

logger = logging.getLogger(__name__)


class AvdError(RuntimeError):
    pass


@dataclass
class AvdInfo:
    name: str
    path: str = ""
    target: str = ""
    based_on: str = ""
    abi: str = ""
    tag: str = ""
    api: int = 0
    width: int = 0
    height: int = 0
    density: int = 0
    ram_mb: int = 0
    cores: int = 0
    data_dir: str = ""

    @property
    def exists(self) -> bool:
        return bool(self.path) and Path(self.path).exists()


@dataclass
class AvdSpec:
    name: str
    image: str
    device: str = "pixel_6"
    width: int = 1080
    height: int = 2400
    density: int = 420
    ram_mb: int = 2048
    cores: int = 2
    disk_gb: int = 6
    sdcard_mb: int = 512
    gpu_mode: str = "swiftshader_indirect"
    extra: dict[str, str] = field(default_factory=dict)


class AvdManager:
    def __init__(self, info: sdk_mod.SdkInfo, avd_home: str) -> None:
        self.info = info
        self.avd_home = str(Path(avd_home).resolve())
        Path(self.avd_home).mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ 基础
    @property
    def available(self) -> bool:
        return self.info.has_avdmanager

    def _env(self) -> dict[str, str]:
        return sdk_mod.env_for_sdk(self.info, self.avd_home)

    def _run(self, args: list[str], stdin_text: str = "", timeout: int = 180) -> subprocess.CompletedProcess:
        if not self.info.avdmanager:
            raise AvdError("未找到 avdmanager，请先完成 Android SDK 安装")
        cmd = [self.info.avdmanager, *args]
        logger.info("avdmanager %s", " ".join(args))
        try:
            return subprocess.run(cmd, input=stdin_text, capture_output=True, text=True,
                                  timeout=timeout, shell=False, encoding="utf-8",
                                  errors="replace", env=self._env(),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            raise AvdError(f"avdmanager 超时：{' '.join(args)}") from exc
        except OSError as exc:
            raise AvdError(f"avdmanager 无法执行：{exc}") from exc

    # ------------------------------------------------------------ 查询
    def list(self) -> list[AvdInfo]:
        result: list[AvdInfo] = []
        try:
            proc = self._run(["list", "avd"], timeout=60)
            result = self._parse_list(proc.stdout or "")
        except AvdError:
            result = []
        known = {a.name for a in result}
        for ini in sorted(Path(self.avd_home).glob("*.ini")):
            if ini.stem not in known:
                result.append(self.read(ini.stem))
        return [a for a in result if a.name]

    def _parse_list(self, text: str) -> list[AvdInfo]:
        items: list[AvdInfo] = []
        current: AvdInfo | None = None
        for raw in text.splitlines():
            line = raw.rstrip()
            match = re.match(r"\s*Name:\s*(.+)$", line)
            if match:
                if current:
                    items.append(current)
                current = AvdInfo(name=match.group(1).strip())
                continue
            if not current:
                continue
            match = re.match(r"\s*Path:\s*(.+)$", line)
            if match:
                current.path = match.group(1).strip()
            match = re.match(r"\s*Target:\s*(.+)$", line)
            if match:
                current.target = match.group(1).strip()
            match = re.match(r"\s*Based on:\s*(.+)$", line)
            if match:
                current.based_on = match.group(1).strip()
            match = re.match(r"\s*Tag/ABI:\s*(.+)$", line)
            if match:
                parts = [p.strip() for p in match.group(1).split("/")]
                current.tag = parts[0] if parts else ""
                current.abi = parts[1] if len(parts) > 1 else ""
        if current:
            items.append(current)
        for item in items:
            if item.path and Path(item.path, "config.ini").exists():
                self._fill_from_config(item, Path(item.path, "config.ini"))
        return items

    def _fill_from_config(self, item: AvdInfo, cfg_path: Path) -> None:
        cfg = self._read_config_file(cfg_path)
        item.width = _int(cfg.get("hw.lcd.width"), item.width)
        item.height = _int(cfg.get("hw.lcd.height"), item.height)
        item.density = _int(cfg.get("hw.lcd.density"), item.density)
        item.ram_mb = _int(cfg.get("hw.ramSize"), item.ram_mb)
        item.cores = _int(cfg.get("hw.cpu.ncore"), item.cores)
        item.api = sdk_mod.parse_api_level(cfg.get("image.sysdir.1", "")) or item.api
        if not item.abi:
            item.abi = cfg.get("abi.type", "")
        if not item.tag:
            item.tag = cfg.get("tag.id", "")

    def read(self, name: str) -> AvdInfo:
        ini = Path(self.avd_home) / f"{name}.ini"
        info = AvdInfo(name=name)
        if ini.exists():
            cfg = self._read_config_file(ini)
            info.path = cfg.get("path", "")
            info.target = cfg.get("target", "")
            info.abi = cfg.get("abi.type", "")
        avd_dir = Path(info.path) if info.path else Path(self.avd_home) / f"{name}.avd"
        if avd_dir.exists():
            info.path = str(avd_dir)
            info.data_dir = str(avd_dir)
            cfg_path = avd_dir / "config.ini"
            if cfg_path.exists():
                self._fill_from_config(info, cfg_path)
        return info

    @staticmethod
    def _read_config_file(path: Path) -> dict[str, str]:
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.optionxform = str  # 保留大小写
        try:
            cfg.read(path, encoding="utf-8")
        except (OSError, configparser.Error):
            return {}
        if cfg.has_section("DEFAULT") or cfg.sections():
            section = cfg.defaults()
            for sec in cfg.sections():
                section.update(dict(cfg.items(sec)))
            return dict(section)
        return {}

    # ------------------------------------------------------------ 创建
    def create(self, spec: AvdSpec) -> AvdInfo:
        if not spec.image:
            raise AvdError("未指定系统镜像，请先安装系统镜像")
        if not self.info.has_avdmanager:
            raise AvdError("未找到 avdmanager，请先完成 Android SDK 安装")
        if (Path(self.avd_home) / f"{spec.name}.ini").exists():
            raise AvdError(f"AVD 已存在：{spec.name}")
        args = ["create", "avd", "-n", spec.name, "-k", spec.image, "-d", spec.device, "--force"]
        if spec.sdcard_mb:
            args += ["-c", f"{int(spec.sdcard_mb)}M"]
        proc = self._run(args, stdin_text="no\n", timeout=300)
        text = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if proc.returncode != 0 or not (Path(self.avd_home) / f"{spec.name}.ini").exists():
            raise AvdError(f"创建 AVD 失败：{text[-600:]}")
        self.write_config(spec)
        return self.read(spec.name)

    def write_config(self, spec: AvdSpec) -> None:
        avd_dir = Path(self.avd_home) / f"{spec.name}.avd"
        avd_dir.mkdir(parents=True, exist_ok=True)
        cfg_path = avd_dir / "config.ini"
        values = {
            "hw.lcd.width": str(spec.width),
            "hw.lcd.height": str(spec.height),
            "hw.lcd.density": str(spec.density),
            "hw.ramSize": str(spec.ram_mb),
            "hw.cpu.ncore": str(spec.cores),
            "disk.dataPartition.size": f"{spec.disk_gb}G",
            "hw.keyboard": "yes",
            "hw.mainKeys": "no",
            "hw.gpu.enabled": "yes",
            "hw.gpu.mode": spec.gpu_mode,
            "showDeviceFrame": "no",
            "skin.name": f"{spec.width}x{spec.height}",
            "skin.path": "_no_skin",
            "hw.audioInput": "no",
            "hw.audioOutput": "no",
            "hw.camera.back": "none",
            "hw.camera.front": "none",
            "fastboot.forceColdBoot": "yes",
            "fastboot.forceFastBoot": "no",
        }
        values.update(spec.extra)
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.optionxform = str
        if cfg_path.exists():
            try:
                cfg.read(cfg_path, encoding="utf-8")
            except (OSError, configparser.Error):
                cfg = configparser.ConfigParser(interpolation=None)
                cfg.optionxform = str
        for key, value in values.items():
            if not cfg.has_section("DEFAULT"):
                cfg["DEFAULT"] = {}
            cfg["DEFAULT"][key] = value
        with cfg_path.open("w", encoding="utf-8") as fh:
            cfg.write(fh)

    # ------------------------------------------------------------ 克隆 / 删除
    def clone(self, source: str, target: str) -> AvdInfo:
        src = self.read(source)
        if not src.exists:
            raise AvdError(f"源 AVD 不存在：{source}")
        if (Path(self.avd_home) / f"{target}.ini").exists():
            raise AvdError(f"目标 AVD 已存在：{target}")
        dst_dir = Path(self.avd_home) / f"{target}.avd"
        shutil.copytree(src.path, dst_dir)
        # 清掉可能残留的锁与临时镜像，避免克隆体带着"脏盘"
        for junk in ("*.lock", "hardware-qemu.ini.lock", "multiinstance.lock", "snapshots"):
            for path in dst_dir.glob(junk):
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
        ini_src = Path(self.avd_home) / f"{source}.ini"
        text = ini_src.read_text(encoding="utf-8") if ini_src.exists() else "avd.ini.encoding=UTF-8\n"
        lines = []
        for line in text.splitlines():
            if line.startswith("path="):
                lines.append(f"path={dst_dir}")
            elif line.startswith("AvdId="):
                lines.append(f"AvdId={target}")
            else:
                lines.append(line)
        (Path(self.avd_home) / f"{target}.ini").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.read(target)

    def delete(self, name: str, keep_files: bool = False) -> tuple[bool, str]:
        info = self.read(name)
        text = ""
        if self.info.has_avdmanager:
            proc = self._run(["delete", "avd", "-n", name], timeout=120)
            text = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if not keep_files:
            if info.path and Path(info.path).exists():
                shutil.rmtree(info.path, ignore_errors=True)
            ini = Path(self.avd_home) / f"{name}.ini"
            ini.unlink(missing_ok=True)
        gone = not (Path(self.avd_home) / f"{name}.ini").exists() if not keep_files else True
        return gone, text

    def free_port(self, used: set[int] | None = None) -> int:
        used = used or set()
        for port in range(5554, 5680, 2):
            if port in used:
                continue
            return port
        raise AvdError("没有可用的模拟器端口（5554-5678）")


def _int(value, default: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return default


def avd_home_default(project_root: str | os.PathLike) -> str:
    return str(Path(project_root) / "runtime" / "android" / "avd")


def default_spec(name: str, image: str = sdk_mod.DEFAULT_SYSTEM_IMAGE, **kwargs) -> AvdSpec:
    spec = AvdSpec(name=name, image=image or sdk_mod.DEFAULT_SYSTEM_IMAGE)
    for key, value in kwargs.items():
        if hasattr(spec, key) and value is not None:
            setattr(spec, key, value)
    return spec


def wait_file(path: Path, timeout: float = 5.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if path.exists():
            return True
        time.sleep(0.1)
    return path.exists()
