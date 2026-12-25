"""Android 虚拟设备管理器：把 AVD、模拟器进程、ADB、代理网关与数据库串起来。

生命周期状态（数据库 virtual_devices.state）：
    CREATED → STARTING → RUNNING → STOPPING → STOPPED（保留数据）
    STOPPED → STARTING（恢复）
    STOPPED/CREATED/RUNNING → PENDING_DELETE → DELETED（只有用户确认才走到这里）
失败进入 ERROR，并保留 last_error 供界面展示。
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from app.android import sdk as sdk_mod
from app.android.avd import AvdError, AvdManager, AvdSpec
from app.android.emulator import EmulatorError, EmulatorOptions, EmulatorProcess, HOST_GATEWAY
from app.devices.adb import AdbClient, AdbError
from app.utils.helpers import now_iso, safe_filename

logger = logging.getLogger(__name__)

LIFECYCLE = ("CREATED", "STARTING", "RUNNING", "STOPPING", "STOPPED",
             "PENDING_DELETE", "DELETED", "ERROR")

_TRANSITIONS: dict[str, set[str]] = {
    "CREATED": {"STARTING", "PENDING_DELETE", "DELETED", "ERROR"},
    "STARTING": {"RUNNING", "STOPPED", "ERROR"},
    "RUNNING": {"STOPPING", "STOPPED", "ERROR", "PENDING_DELETE"},
    "STOPPING": {"STOPPED", "ERROR"},
    "STOPPED": {"STARTING", "PENDING_DELETE", "DELETED"},
    "PENDING_DELETE": {"DELETED", "STOPPED"},
    "ERROR": {"STARTING", "PENDING_DELETE", "DELETED", "STOPPED"},
    "DELETED": set(),
}

STATE_TEXT = {
    "CREATED": "已创建（未启动）",
    "STARTING": "启动中",
    "RUNNING": "运行中",
    "STOPPING": "停止中",
    "STOPPED": "已停止（数据保留）",
    "PENDING_DELETE": "待删除",
    "DELETED": "已删除",
    "ERROR": "异常",
}


class DeviceError(RuntimeError):
    pass


class VirtualDeviceManager:
    def __init__(self, repo, leases, project_root: str, gateway_factory=None,
                 audit=None, adb: AdbClient | None = None) -> None:
        self.repo = repo
        self.leases = leases
        self.project_root = Path(project_root)
        self.gateway_factory = gateway_factory
        self.audit = audit
        root = self.project_root / "runtime" / "android"
        self.avd_home = str(root / "avd")
        self.log_dir = root / "logs"
        self.device_root = root / "devices"
        for path in (self.avd_home, self.log_dir, self.device_root):
            Path(path).mkdir(parents=True, exist_ok=True)
        self._sdk: sdk_mod.SdkInfo | None = None
        self._sdk_ts = 0.0
        self._runtime: dict[int, dict[str, Any]] = {}
        self._lock = threading.RLock()
        self.adb = adb or AdbClient()
        self._port_used: set[int] = set()

    # ------------------------------------------------------------ SDK / ADB
    def sdk(self, refresh: bool = False) -> sdk_mod.SdkInfo:
        if refresh or self._sdk is None or time.time() - self._sdk_ts > 60:
            explicit = self.repo.get_setting("android_sdk_root", "") or ""
            self._sdk = sdk_mod.detect(str(explicit) or None)
            self._sdk_ts = time.time()
            if self._sdk.adb:
                self.adb = AdbClient(self._sdk.adb)
            elif explicit:
                self.adb = AdbClient()
        return self._sdk

    @property
    def avd(self) -> AvdManager:
        return AvdManager(self.sdk(), self.avd_home)

    def acceleration(self) -> dict:
        info = self.sdk()
        return sdk_mod.check_acceleration(info)

    # ------------------------------------------------------------ 查询
    def profiles(self) -> list[dict[str, Any]]:
        return self.repo.list_device_profiles()

    def devices(self, include_deleted: bool = False) -> list[dict[str, Any]]:
        rows = self.repo.list_virtual_devices(include_deleted=include_deleted)
        for row in rows:
            row["state_text"] = STATE_TEXT.get(row.get("state", ""), row.get("state", ""))
            row["running"] = bool(self._runtime.get(row["id"], {}).get("emulator"))
        return rows

    def device(self, device_id: int) -> dict[str, Any]:
        row = self.repo.get_virtual_device(device_id)
        if not row:
            raise DeviceError(f"设备不存在：{device_id}")
        return row

    def running_count(self) -> int:
        return sum(1 for r in self.devices() if r.get("state") == "RUNNING")

    # ------------------------------------------------------------ 状态机
    def _set_state(self, device_id: int, state: str, **fields: Any) -> None:
        row = self.repo.get_virtual_device(device_id)
        if not row:
            return
        current = row.get("state") or "CREATED"
        if state != current and state not in _TRANSITIONS.get(current, set()):
            logger.warning("非法状态迁移 %s: %s → %s（仍写入，便于排查）", device_id, current, state)
        self.repo.update_virtual_device(device_id, state=state, **fields)

    # ------------------------------------------------------------ 创建
    def create(self, profile_id: int, count: int = 1, name_prefix: str = "",
               start: bool = False) -> list[int]:
        info = self.sdk(refresh=True)
        if not info.ready:
            raise DeviceError("Android 环境未就绪：" + info.summary() +
                              "。请先在「虚拟手机」页完成 SDK 安装引导")
        profile = self.repo.get_device_profile(profile_id)
        if not profile:
            raise DeviceError("设备模板不存在")
        existing = self.repo.count_virtual_devices(include_deleted=False)
        limit = int(self.repo.get_setting("device_manage_limit", 10) or 10)
        if existing + count > limit:
            raise DeviceError(f"设备管理上限为 {limit} 台，当前已有 {existing} 台，无法再创建 {count} 台")
        images = info.system_images
        image = profile.get("image_ref") or sdk_mod.DEFAULT_SYSTEM_IMAGE
        if images and image not in images:
            image = images[-1]
        prefix = _sanitize(name_prefix or profile.get("name") or "dev")[:12]
        created: list[int] = []
        for index in range(1, count + 1):
            seq = existing + index
            avd_name = f"MR_{prefix}_{seq:02d}"
            while (Path(self.avd_home) / f"{avd_name}.ini").exists():
                seq += 1
                avd_name = f"MR_{prefix}_{seq:02d}"
            spec = AvdSpec(
                name=avd_name, image=image,
                device=profile.get("device_def") or "pixel_6",
                width=int(profile.get("width") or 1080), height=int(profile.get("height") or 2400),
                density=int(profile.get("dpi") or 420),
                ram_mb=int(profile.get("ram_mb") or 2048), cores=int(profile.get("cores") or 2),
                disk_gb=max(1, int((profile.get("disk_mb") or 2048) / 1024)),
                sdcard_mb=int(profile.get("sdcard_mb") or 0),
                gpu_mode=profile.get("gpu_mode") or "swiftshader_indirect",
            )
            try:
                avd_info = self.avd.create(spec)
            except AvdError as exc:
                raise DeviceError(str(exc)) from exc
            data_dir = self.device_root / avd_name
            data_dir.mkdir(parents=True, exist_ok=True)
            snapshot = dict(profile)
            snapshot.pop("id", None)
            device_id = self.repo.create_virtual_device({
                "name": avd_name, "backend": "avd", "avd_name": avd_name,
                "profile_id": profile_id, "state": "CREATED",
                "data_dir": str(avd_info.path or data_dir),
                "profile_snapshot_json": json.dumps(snapshot, ensure_ascii=False),
            })
            created.append(device_id)
        for device_id in created if start else []:
            try:
                self.start(device_id)
            except DeviceError as exc:
                logger.warning("创建设备后启动失败：%s", exc)
        return created

    # ------------------------------------------------------------ 启动
    def start(self, device_id: int, progress: Callable[[str], None] | None = None,
              timeout: int | None = None) -> dict[str, Any]:
        with self._lock:
            row = self.device(device_id)
            if row.get("state") in ("RUNNING", "STARTING"):
                raise DeviceError("设备已在运行或正在启动")
            if row.get("state") in ("PENDING_DELETE", "DELETED"):
                raise DeviceError("设备已标记删除，不能启动")
            if self.running_count() >= int(self.repo.get_setting("device_manage_limit", 10) or 10):
                raise DeviceError("已达到设备管理上限")
            self._set_state(device_id, "STARTING", last_error=None, last_started_at=now_iso())
        report = progress or (lambda _msg: None)
        info = self.sdk(refresh=True)
        if not info.ready:
            self._set_state(device_id, "ERROR", last_error=info.summary())
            raise DeviceError(info.summary())
        profile = self.repo.get_device_profile(row.get("profile_id") or 0) or {}
        ram_mb = int(profile.get("ram_mb") or 2048)
        cores = int(profile.get("cores") or 2)
        # 资源闸门
        from app.resources.center import ResourceCenter

        rc = ResourceCenter(self.repo, str(self.project_root))
        ok, why, _snap = rc.can_start(self.running_count(), ram_mb, cores)
        if not ok:
            self._set_state(device_id, "STOPPED", last_error=why)
            raise DeviceError(why)
        report(why)

        gateway = None
        lease = None
        emulator: EmulatorProcess | None = None
        try:
            port = self._pick_port()
            serial = f"emulator-{port}"
            gateway = self._make_gateway(device_id)
            gateway.start()
            lease = self.leases.acquire("android", str(device_id),
                                        protocols=("http", "https", "socks5"))
            gateway.switch_lease(lease.id, lease.proxy_url, node_id=lease.node_id,
                                 exit_ip=lease.exit_ip)
            proxy_url = f"http://{HOST_GATEWAY}:{gateway.port}"
            report(f"代理已就绪：{lease.exit_ip or '?'}（网关 :{gateway.port}）")
            emulate = EmulatorProcess(
                info,
                EmulatorOptions(name=row.get("avd_name") or row.get("name"),
                                port=port, ram_mb=ram_mb, cores=cores,
                                gpu=(profile.get("gpu_mode") or "swiftshader_indirect"),
                                http_proxy=proxy_url, headless=True),
                self.avd_home, log_path=str(self.log_dir / f"{serial}.log"), adb=self.adb,
            )
            emulator.start()
            report("模拟器进程已启动，等待开机…")
            boot_timeout = int(timeout or self.repo.get_setting("device_boot_timeout_sec", 180) or 180)
            if not emulator.wait_boot(boot_timeout, progress=report):
                raise DeviceError("等待设备开机超时：" + emulator.log_tail(8))
            report("系统已开机，正在配置设备代理…")
            self._configure_device(serial, gateway.port, profile)
            with self._lock:
                self._runtime[device_id] = {"emulator": emulator, "gateway": gateway,
                                            "lease": lease, "port": port, "serial": serial}
                self._port_used.add(port)
            self._set_state(device_id, "RUNNING", serial=serial, port=port,
                            gateway_port=gateway.port, lease_id=lease.id,
                            http_proxy_url=proxy_url, last_error=None)
            probe = self.probe_egress(device_id)
            report("设备已就绪；出口验证：" + probe.get("verdict_text", "未知"))
            return self.device(device_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("设备启动失败")
            if emulator:
                try:
                    emulator.stop(15)
                except Exception:  # noqa: BLE001
                    pass
            if gateway:
                try:
                    gateway.stop()
                except Exception:  # noqa: BLE001
                    pass
            if lease:
                try:
                    self.leases.release(lease.id, state="failed")
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._runtime.pop(device_id, None)
            self._set_state(device_id, "ERROR", last_error=str(exc)[:800])
            raise DeviceError(str(exc)) from exc

    def _make_gateway(self, device_id: int):
        if self.gateway_factory:
            return self.gateway_factory(owner_type="android", owner_id=str(device_id))
        from app.netguard.gateway import LeaseGateway

        return LeaseGateway(owner_type="android", owner_id=str(device_id),
                            deny_ports=_deny_ports(self.repo),
                            max_conns=int(self.repo.get_setting("gateway_max_conns", 512) or 512))

    def _pick_port(self) -> int:
        used = set(self._port_used)
        for row in self.devices():
            if row.get("port"):
                used.add(int(row["port"]))
        for port in range(5554, 5680, 2):
            if port not in used:
                return port
        raise DeviceError("没有可用的模拟器端口（5554-5678）")

    def _configure_device(self, serial: str, gateway_port: int, profile: dict) -> None:
        proxy = f"{HOST_GATEWAY}:{int(gateway_port)}"
        try:
            self.adb.put_global(serial, "http_proxy", proxy)
            self.adb.put_global(serial, "global_http_proxy_host", HOST_GATEWAY)
            self.adb.put_global(serial, "global_http_proxy_port", str(int(gateway_port)))
            self.adb.shell(serial, "settings", "put", "global", "private_dns_mode", "off", timeout=15)
            locale = (profile.get("locale") or "zh-CN").replace("-", "_")
            self.adb.shell(serial, "setprop", "persist.sys.locale", locale, timeout=10)
            tz = profile.get("timezone") or "Asia/Shanghai"
            self.adb.shell(serial, "setprop", "persist.sys.timezone", tz, timeout=10)
        except AdbError as exc:
            logger.warning("配置设备代理失败：%s", exc)

    # ------------------------------------------------------------ 停止 / 重启 / 删除
    def stop(self, device_id: int) -> dict[str, Any]:
        with self._lock:
            row = self.device(device_id)
            runtime = self._runtime.pop(device_id, None)
            if not runtime:
                if row.get("state") in ("RUNNING", "STARTING", "ERROR"):
                    self._set_state(device_id, "STOPPED", last_stopped_at=now_iso())
                return self.device(device_id)
            self._set_state(device_id, "STOPPING")
        emulator: EmulatorProcess | None = runtime.get("emulator")
        serial = runtime.get("serial") or row.get("serial") or ""
        if emulator:
            try:
                if serial:
                    self.adb.put_global(serial, "http_proxy", ":0")
            except AdbError:
                pass
            emulator.stop(30)
        gateway = runtime.get("gateway")
        if gateway:
            try:
                gateway.stop()
            except Exception:  # noqa: BLE001
                pass
        lease = runtime.get("lease")
        if lease:
            try:
                self.leases.release(lease.id, state="released")
            except Exception:  # noqa: BLE001
                pass
        with self._lock:
            if runtime.get("port"):
                self._port_used.discard(runtime["port"])
        self._set_state(device_id, "STOPPED", last_stopped_at=now_iso())
        return self.device(device_id)

    def reboot(self, device_id: int, progress=None) -> dict[str, Any]:
        self.stop(device_id)
        return self.start(device_id, progress=progress)

    def keep(self, device_id: int, reason: str = "用户选择保留") -> dict[str, Any]:
        self.stop(device_id)
        self.repo.update_virtual_device(device_id, keep_reason=reason)
        return self.device(device_id)

    def request_delete(self, device_id: int) -> dict[str, Any]:
        """只标记为待删除，真正的删除必须再调用 delete(confirmed=True)。"""
        self._set_state(device_id, "PENDING_DELETE")
        return self.device(device_id)

    def delete(self, device_id: int, confirmed: bool = False, keep_data: bool = False) -> dict[str, Any]:
        if not confirmed:
            raise DeviceError("删除设备需要明确确认（confirmed=True）")
        row = self.device(device_id)
        if row.get("state") == "DELETED":
            return row
        try:
            self.stop(device_id)
        except DeviceError:
            pass
        avd_name = row.get("avd_name") or row.get("name")
        try:
            self.avd.delete(avd_name)
        except AvdError as exc:
            logger.warning("删除 AVD 失败：%s", exc)
        data_dir = row.get("data_dir")
        if data_dir and not keep_data:
            path = Path(data_dir)
            runtime_root = (self.project_root / "runtime").resolve()
            try:
                if path.exists() and runtime_root in path.resolve().parents:
                    shutil.rmtree(path, ignore_errors=True)
            except OSError:
                pass
        self.repo.update_virtual_device(device_id, state="DELETED", deleted_at=now_iso())
        return self.device(device_id)

    # ------------------------------------------------------------ APK / 文件 / 输入
    def serial_of(self, device_id: int) -> str:
        runtime = self._runtime.get(device_id)
        if runtime and runtime.get("serial"):
            return runtime["serial"]
        row = self.device(device_id)
        serial = row.get("serial") or ""
        if not serial:
            raise DeviceError("设备未运行，无法执行该操作")
        return serial

    def install_apk(self, device_id: int, apk_path: str) -> tuple[bool, str]:
        return self.adb.install(self.serial_of(device_id), apk_path)

    def uninstall(self, device_id: int, package: str) -> tuple[bool, str]:
        return self.adb.uninstall(self.serial_of(device_id), package)

    def packages(self, device_id: int) -> set[str]:
        return self.adb.third_party_packages(self.serial_of(device_id))

    def screenshot(self, device_id: int) -> bytes:
        return self.adb.screencap(self.serial_of(device_id))

    def push(self, device_id: int, local: str, remote: str) -> tuple[bool, str]:
        return self.adb.push(self.serial_of(device_id), local, remote)

    def pull(self, device_id: int, remote: str, local: str) -> tuple[bool, str]:
        return self.adb.pull(self.serial_of(device_id), remote, local)

    def tap(self, device_id: int, x: int, y: int) -> None:
        self.adb.tap(self.serial_of(device_id), x, y)

    def swipe(self, device_id: int, x1: int, y1: int, x2: int, y2: int, duration: int = 300) -> None:
        self.adb.swipe(self.serial_of(device_id), x1, y1, x2, y2, duration)

    def text(self, device_id: int, value: str) -> None:
        self.adb.text(self.serial_of(device_id), value)

    def keyevent(self, device_id: int, key: str | int) -> None:
        self.adb.keyevent(self.serial_of(device_id), key)

    def record_start(self, device_id: int, seconds: int = 180) -> str:
        remote = f"/sdcard/mr_{int(time.time())}.mp4"
        self.adb.screenrecord_start(self.serial_of(device_id), remote, seconds)
        return remote

    def record_stop(self, device_id: int, remote: str, local: str) -> tuple[bool, str]:
        serial = self.serial_of(device_id)
        self.adb.screenrecord_stop(serial)
        time.sleep(1.5)
        return self.adb.pull(serial, remote, local)

    # ------------------------------------------------------------ 出口取证
    def probe_egress(self, device_id: int) -> dict[str, Any]:
        """从设备内部实际访问出口查询端点，拿到设备视角的公网 IP。

        Android shell 的 wget/curl 不读取系统 HTTP 代理，所以这个结果反映的是
        "设备数据面真实出口"：等于租约出口 IP 说明代理在数据面生效；
        等于宿主机直连 IP 则说明存在绕过（系统代理没兜住），必须如实标红。
        """
        result: dict[str, Any] = {"ok": False, "ip": "", "method": "", "verdict": "unknown",
                                  "verdict_text": "未验证", "at": now_iso()}
        try:
            serial = self.serial_of(device_id)
        except DeviceError as exc:
            result["error"] = str(exc)
            return result
        from app.geoip.echo import build_endpoints, parse_ip

        endpoints = build_endpoints(self.repo.get_setting("echo_endpoints", "") or None) or []
        urls = [entry[1] for entry in endpoints if entry[1].startswith("http")]
        ip = ""
        method = ""
        for url in urls[:3]:
            for cmd in (["wget", "-q", "-O", "-", "--timeout=8", url],
                        ["curl", "-s", "--max-time", "8", url]):
                try:
                    text = self.adb.shell(serial, *cmd, timeout=25)
                except AdbError:
                    continue
                found, _ver = parse_ip(text)
                if found:
                    ip = found
                    method = f"{cmd[0]} {url}"
                    break
            if ip:
                break
        if not ip:
            result["error"] = "设备内未取得出口 IP（可能缺少 wget/curl 或无网络）"
            result["verdict_text"] = "无法验证（不是安全通过）"
            return result
        result.update(ok=True, ip=ip, method=method)
        row = self.device(device_id)
        lease_ip = ""
        if row.get("lease_id"):
            lease_row = self.repo.get_lease(row["lease_id"]) or {}
            lease_ip = lease_row.get("exit_ip") or ""
        host_ip = ""
        try:
            from app.geoip.echo import get_direct_public_ip

            host_ip = get_direct_public_ip(timeout=6) or ""
        except Exception:  # noqa: BLE001
            host_ip = ""
        if lease_ip and ip == lease_ip:
            result.update(verdict="ok", verdict_text=f"数据面出口 = 租约出口 {ip}")
        elif host_ip and ip == host_ip:
            result.update(verdict="leak",
                          verdict_text=f"检测到绕过：设备数据面出口是本机直连 {ip}，系统代理未覆盖全部流量")
        else:
            result.update(verdict="mismatch",
                          verdict_text=f"出口 {ip} 与租约 {lease_ip or '?'} / 本机 {host_ip or '?'} 均不一致，需人工确认")
        try:
            self.repo.update_virtual_device(device_id, last_probe_json=json.dumps(result, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
        return result

    # ------------------------------------------------------------ 收尾
    def reconcile(self) -> int:
        """启动软件时把数据库里"运行中"但实际已不存在的设备纠正为已停止。"""
        fixed = 0
        for row in self.devices():
            if row.get("state") in ("STARTING", "RUNNING") and row["id"] not in self._runtime:
                self.repo.update_virtual_device(row["id"], state="STOPPED",
                                                last_stopped_at=now_iso(),
                                                last_error="软件重启后设备进程已不在，已标记为停止")
                fixed += 1
        return fixed

    def shutdown(self) -> None:
        for device_id in list(self._runtime):
            try:
                self.stop(device_id)
            except Exception:  # noqa: BLE001
                logger.exception("关闭设备失败：%s", device_id)


def _sanitize(name: str) -> str:
    text = re.sub(r"[^A-Za-z0-9._-]+", "_", str(name))
    return text.strip("_") or "dev"


def _deny_ports(repo) -> set[int]:
    raw = repo.get_setting("gateway_deny_ports", "25,465,587") or ""
    ports: set[int] = set()
    for part in str(raw).replace("，", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ports.add(int(part))
    return ports or {25, 465, 587}
