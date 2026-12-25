"""Android Emulator 进程管理：启动、等待开机、停止、状态与日志。

约定：模拟器以无窗口模式（-no-window）运行，画面通过 adb screencap 拉取，
鼠标/键盘通过 adb input 注入。这样多台设备并发时不会弹出多个独立窗口，
也便于统一嵌到软件界面里。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from app.android import sdk as sdk_mod
from app.devices.adb import AdbClient, AdbError

logger = logging.getLogger(__name__)
HOST_GATEWAY = "10.0.2.2"      # 模拟器内访问 Windows 宿主机的固定别名
EMULATOR_BOOT_PROP = "sys.boot_completed"


class EmulatorError(RuntimeError):
    pass


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


@dataclass
class EmulatorOptions:
    name: str
    port: int = 5554
    ram_mb: int = 2048
    cores: int = 2
    gpu: str = "swiftshader_indirect"
    http_proxy: str = ""           # 例如 http://10.0.2.2:45678
    headless: bool = True
    wipe_data: bool = False
    no_snapshot: bool = True
    extra_args: list[str] | None = None

    @property
    def serial(self) -> str:
        return f"emulator-{self.port}"


class EmulatorProcess:
    def __init__(self, info: sdk_mod.SdkInfo, options: EmulatorOptions,
                 avd_home: str, log_path: str, adb: AdbClient | None = None) -> None:
        self.info = info
        self.options = options
        self.avd_home = avd_home
        self.log_path = Path(log_path)
        self.proc: subprocess.Popen | None = None
        self.adb = adb or AdbClient(info.adb or None)

    # ------------------------------------------------------------ 启动
    def command(self) -> list[str]:
        if not self.info.has_emulator:
            raise EmulatorError("未找到 emulator 可执行文件，请先完成 Android SDK 安装")
        o = self.options
        cmd = [self.info.emulator, "-avd", o.name, "-port", str(o.port),
               "-memory", str(o.ram_mb), "-cores", str(o.cores),
               "-gpu", o.gpu, "-no-audio", "-no-boot-anim",
               "-netdelay", "none", "-netspeed", "full",
               "-no-snapshot-save"]
        if o.headless:
            cmd.append("-no-window")
        if o.no_snapshot:
            cmd.append("-no-snapshot")
        if o.wipe_data:
            cmd.append("-wipe-data")
        if o.http_proxy:
            cmd += ["-http-proxy", o.http_proxy]
        if o.extra_args:
            cmd += list(o.extra_args)
        return cmd

    def start(self) -> subprocess.Popen:
        cmd = self.command()
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        logger.info("启动模拟器：%s", " ".join(cmd))
        env = sdk_mod.env_for_sdk(self.info, self.avd_home)
        log = self.log_path.open("ab")
        log.write(f"\n==== {time.strftime('%Y-%m-%d %H:%M:%S')} {self.options.name} ====\n".encode())
        log.flush()
        try:
            self.proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT,
                                         stdin=subprocess.DEVNULL, shell=False, env=env,
                                         cwd=str(Path(self.info.root) / "emulator") if self.info.root else None,
                                         creationflags=_no_window())
        except OSError as exc:
            log.close()
            raise EmulatorError(f"模拟器启动失败：{exc}") from exc
        finally:
            try:
                log.close()
            except Exception:  # noqa: BLE001
                pass
        return self.proc

    # ------------------------------------------------------------ 状态
    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    @property
    def pid(self) -> int:
        return self.proc.pid if self.proc else 0

    def log_tail(self, lines: int = 20) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return "\n".join(text.strip().splitlines()[-lines:])

    def wait_for_device(self, timeout: float = 120) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.proc is not None and self.proc.poll() is not None:
                raise EmulatorError(f"模拟器进程已退出（code={self.proc.returncode}）：{self.log_tail(6)}")
            try:
                for dev in self.adb.devices():
                    if dev.serial == self.options.serial and dev.state == "device":
                        return True
            except AdbError:
                pass
            time.sleep(2)
        return False

    def wait_boot(self, timeout: float = 180, progress=None,
                  should_stop=None) -> bool:
        if not self.wait_for_device(min(120, timeout)):
            return False
        end = time.time() + timeout
        while time.time() < end:
            if should_stop and should_stop():
                return False
            try:
                value = self.adb.getprop(self.options.serial, EMULATOR_BOOT_PROP).strip()
            except AdbError:
                value = ""
            if value == "1":
                return True
            if progress:
                progress(f"等待开机…（{int(end - time.time())}s）")
            time.sleep(3)
        return False

    # ------------------------------------------------------------ 停止
    def stop(self, timeout: float = 30) -> bool:
        """优先 emu kill（让 AVD 正常落盘），再兜底强杀进程树。"""
        serial = self.options.serial
        try:
            if self.adb.available:
                self.adb._run(["emu", "kill"], serial=serial, timeout=20)  # noqa: SLF001
        except AdbError:
            pass
        end = time.time() + timeout
        while time.time() < end and self.running:
            time.sleep(0.5)
        if self.running and self.proc:
            try:
                if os.name == "nt":
                    subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"],
                                   capture_output=True, timeout=20, shell=False,
                                   creationflags=_no_window())
                else:
                    self.proc.terminate()
            except (OSError, subprocess.SubprocessError):
                pass
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        return not self.running

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass


def check_whpx(emulator_exe: str) -> dict:
    """检查硬件加速（WHPX/AEHD）。未开启时如实返回，不假装可用。"""
    if not emulator_exe or not Path(emulator_exe).exists():
        return {"ok": False, "detail": "未找到 emulator"}
    try:
        proc = subprocess.run([emulator_exe, "-accel-check"], capture_output=True,
                              text=True, timeout=40, shell=False, encoding="utf-8",
                              errors="replace", creationflags=_no_window())
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "detail": f"检测失败：{exc}"}
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    ok = proc.returncode == 0 and "is installed and usable" in text.lower()
    return {"ok": ok, "detail": text or "无输出"}


def read_host_gateway_url(port: int, scheme: str = "http") -> str:
    return f"{scheme}://{HOST_GATEWAY}:{int(port)}"


def guess_serial_from_log(text: str) -> str:
    match = re.search(r"emulator-(\d{4})", text or "")
    return f"emulator-{match.group(1)}" if match else ""


def adb_available(path: str | None) -> bool:
    return bool(path and (shutil.which(path) or Path(path).exists()))
