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
from app.android.netlock import MODE_LOCK, MODE_PROXY_ONLY, AndroidNetLock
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
        self._netlock = AndroidNetLock(self.adb, repo)
        self._stop_event = threading.Event()
        self._watchdog: threading.Thread | None = None
        self._last_deep_check: dict[int, float] = {}
        self._start_watchdog()

    # ------------------------------------------------------------ 网络锁定
    @property
    def netlock(self) -> AndroidNetLock:
        # SDK 刷新会替换 adb 实例，这里跟着走，避免拿着旧路径
        if self._netlock.adb is not self.adb:
            self._netlock = AndroidNetLock(self.adb, self.repo)
        return self._netlock

    def _net_mode_setting(self) -> str:
        return (self.repo.get_setting("device_net_mode", "netlock") or "netlock").strip().lower()

    def _start_watchdog(self) -> None:
        interval = max(5, int(self.repo.get_setting("device_watchdog_sec", 20) or 20))
        self._watchdog = threading.Thread(target=self._watchdog_loop, args=(interval,),
                                          name="android-net-watchdog", daemon=True)
        self._watchdog.start()

    def _watchdog_loop(self, interval: int) -> None:
        """看护每台设备的租约与网关：失效立即阻断，绝不自动直连、绝不自动换节点。"""
        deep_every = max(60, int(self.repo.get_setting("device_probe_interval_min", 10) or 10) * 60)
        while not self._stop_event.wait(interval):
            try:
                self._watchdog_once(deep_every)
            except Exception:  # noqa: BLE001
                logger.exception("设备网络看护异常")

    def _watchdog_once(self, deep_every: int) -> None:
        now = time.time()
        for device_id, runtime in list(self._runtime.items()):
            lease = runtime.get("lease")
            gateway = runtime.get("gateway")
            if gateway is None:
                continue
            lease_id = getattr(lease, "id", None)
            lease_row = self.repo.get_lease(lease_id) if lease_id else None
            if not lease_row or lease_row.get("state") != "active":
                if gateway.suspended is None:
                    reason = "代理租约已失效（" + (lease_row.get("state") if lease_row else "不存在") + "）"
                    gateway.suspend(reason)
                    self._event(device_id, "block", "blocked", reason, lease_id)
                    self._store_net_status(device_id, {
                        "verdict": "blocked", "verdict_text": reason, "checked_at": now_iso()})
                continue
            if gateway.suspended is not None:
                continue
            if now - self._last_deep_check.get(device_id, 0) >= deep_every:
                self._last_deep_check[device_id] = now
                try:
                    self.verify_network(device_id, record=True)
                except Exception:  # noqa: BLE001
                    logger.debug("周期复检失败", exc_info=True)

    def _event(self, device_id: int, event: str, verdict: str = "", detail: str = "",
               lease_id: str | None = None) -> None:
        try:
            self.repo.add_net_event(device_id, event, verdict, detail, lease_id)
        except Exception:  # noqa: BLE001
            logger.debug("写设备网络事件失败", exc_info=True)

    def _store_net_status(self, device_id: int, status: dict[str, Any]) -> None:
        import json as _json

        try:
            self.repo.update_virtual_device(
                device_id, net_status_json=_json.dumps(status, ensure_ascii=False),
                net_checked_at=status.get("checked_at") or now_iso())
        except Exception:  # noqa: BLE001
            logger.debug("保存设备网络状态失败", exc_info=True)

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
        net_mode = MODE_PROXY_ONLY
        try:
            port = self._pick_port()
            serial = f"emulator-{port}"
            gateway = self._make_gateway(device_id)
            gateway.start()
            lease = self.leases.acquire("android", str(device_id),
                                        protocols=("http", "https", "socks5"))
            gateway.switch_lease(lease.id, lease.proxy_url, node_id=lease.node_id,
                                 exit_ip=lease.exit_ip)
            report(f"代理租约已就绪：{lease.exit_ip or '待验证'}（网关 :{gateway.port}）")
            # 代理地址留给 reverse 建立之后再写进设备：先设置会指向一个还不通的端口
            emulator = EmulatorProcess(
                info,
                EmulatorOptions(name=row.get("avd_name") or row.get("name"),
                                port=port, ram_mb=ram_mb, cores=cores,
                                gpu=(profile.get("gpu_mode") or "swiftshader_indirect"),
                                http_proxy="", headless=True),
                self.avd_home, log_path=str(self.log_dir / f"{serial}.log"), adb=self.adb,
            )
            emulator.start()
            report("模拟器进程已启动，等待开机…")
            boot_timeout = int(timeout or self.repo.get_setting("device_boot_timeout_sec", 180) or 180)
            if not emulator.wait_boot(boot_timeout, progress=report):
                raise DeviceError("等待设备开机超时：" + emulator.log_tail(8))
            serial = emulator.options.serial

            # 1) 端口映射：guest 127.0.0.1:<port> → 宿主机 EXE 网关（127.0.0.1 不是宿主机，必须 reverse）
            if not self.netlock.ensure_reverse(serial, gateway.port):
                raise DeviceError("adb reverse 建立失败：设备无法访问宿主网关；已中止启动，不使用直连兜底")
            report(f"端口映射已建立：设备 127.0.0.1:{gateway.port} → 宿主网关")

            # 2) 网络层锁定（fail-closed）：只放行回环，其余一律拒绝
            locked = 0
            if self._net_mode_setting() == MODE_LOCK:
                if not self.netlock.ensure_root(serial):
                    self._event(device_id, "lock", "blocked",
                                "镜像不支持 adb root，网络层锁定不可用，降级为系统代理模式")
                    report("警告：该镜像无法 root，仅系统代理（可能被部分 App 绕过）")
                else:
                    lock_info = self.netlock.apply_lock(serial, gateway.port)
                    if lock_info.get("ok"):
                        net_mode, locked = MODE_LOCK, 1
                        report("设备网络已锁定：非代理流量一律拒绝" +
                               ("（含 IPv6）" if lock_info.get("ipv6") else "（IPv6 规则未生效，需复核）"))
                        self._event(device_id, "lock", "ok", f"{lock_info.get('detail')}", lease.id)
                    else:
                        self._event(device_id, "lock", "blocked",
                                    "网络锁定未生效：" + str(lock_info.get("detail")), lease.id)
                        report("警告：网络锁定未生效，降级为系统代理模式（不具备全设备保证）")

            # 3) 系统代理指向 reverse 后的 loopback 端口
            report("系统已开机，正在配置设备代理…")
            self._configure_device(serial, gateway.port, profile)
            with self._lock:
                self._runtime[device_id] = {"emulator": emulator, "gateway": gateway,
                                            "lease": lease, "port": port, "serial": serial,
                                            "net_mode": net_mode, "locked": locked}
                self._port_used.add(port)
            self._set_state(device_id, "RUNNING", serial=serial, port=port,
                            gateway_port=gateway.port, lease_id=lease.id,
                            http_proxy_url=f"http://127.0.0.1:{gateway.port}",
                            net_mode=net_mode, net_locked=locked,
                            lease_bound_at=now_iso(), last_error=None)
            self._last_deep_check[device_id] = time.time()
            verify = self.verify_network(device_id, record=True)
            report("设备已就绪；网络验证：" + str(verify.get("verdict_text", "未知")))
            return self.device(device_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("设备启动失败")
            if emulator:
                try:
                    serial = emulator.options.serial
                    if emulator.running:
                        self.netlock.clear_proxy(serial)
                        self.netlock.remove_lock(serial)
                        self.netlock.remove_reverse(serial, gateway.port if gateway else 0)
                except Exception:  # noqa: BLE001
                    pass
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
            self._event(device_id, "error", "blocked", str(exc)[:500],
                        lease.id if lease else None)
            self._set_state(device_id, "ERROR", last_error=str(exc)[:800])
            raise DeviceError(str(exc)) from exc

    def _make_gateway(self, device_id: int):
        if self.gateway_factory:
            return self.gateway_factory(owner_type="android", owner_id=str(device_id))
        from app.netguard.gateway import LeaseGateway

        return LeaseGateway(owner_type="android", owner_id=str(device_id),
                            deny_ports=_deny_ports(self.repo),
                            max_conns=int(self.repo.get_setting("gateway_max_conns", 512) or 512),
                            audit=self.audit)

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
        try:
            self.netlock.apply_proxy(serial, gateway_port)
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
        gateway_obj = runtime.get("gateway")
        gateway_port = int(runtime.get("gateway_port") or (getattr(gateway_obj, "port", 0) or 0))
        if emulator:
            if serial:
                # 先撤掉锁定与代理，再关机，避免设备带着"断网规则"留在下次启动
                try:
                    self.netlock.clear_proxy(serial)
                    self.netlock.remove_lock(serial)
                    if gateway_port:
                        self.netlock.remove_reverse(serial, gateway_port)
                except Exception:  # noqa: BLE001
                    logger.debug("清理设备网络规则失败", exc_info=True)
            emulator.stop(30)
        self._event(device_id, "stop", "ok",
                    f"停止并释放租约（模式 {runtime.get('net_mode') or '-'}）",
                    str(getattr(runtime.get("lease"), "id", "") or "") or None)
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
    def _echo_url(self) -> str:
        from app.geoip.echo import build_endpoints

        endpoints = build_endpoints(self.repo.get_setting("echo_endpoints", "") or None) or []
        urls = [entry[1] for entry in endpoints if entry[1].startswith("http")]
        return urls[0] if urls else "http://api.ipify.org"

    def probe_egress(self, device_id: int, deep: bool = True) -> dict[str, Any]:
        """设备数据面取证（不是"看配置"，而是在设备里真发请求）。

        两条证据缺一不可：
        - 走代理路径：能取到出口 IP，且等于租约出口；
        - 不走代理路径：必须拿不到任何出口（锁定生效），否则说明存在直连绕过。
        """
        result: dict[str, Any] = {"ok": False, "ip": "", "method": "", "verdict": "unknown",
                                  "verdict_text": "未验证", "checked_at": now_iso()}
        try:
            serial = self.serial_of(device_id)
        except DeviceError as exc:
            result["error"] = str(exc)
            return result
        row = self.device(device_id)
        lease_row = self.repo.get_lease(row.get("lease_id")) if row.get("lease_id") else None
        lease_ip = (lease_row or {}).get("exit_ip") or ""
        port = int(row.get("gateway_port") or 0)

        proxied = self.netlock.verify_proxy_egress(serial, port, self._echo_url()) if port else {
            "ok": False, "detail": "没有网关端口"}
        direct = self.netlock.verify_direct_blocked(serial) if deep else {"direct_blocked": None}
        result.update({
            "proxy_ip": proxied.get("ip") or "",
            "proxy_method": proxied.get("method") or "",
            "proxy_error": "" if proxied.get("ok") else proxied.get("detail", ""),
            "direct_blocked": direct.get("direct_blocked"),
            "direct_detail": direct.get("detail", ""),
            "reachable_hosts": direct.get("reachable_hosts", []),
            "dns_blocked": direct.get("dns_blocked"),
            "net_mode": row.get("net_mode") or "",
        })
        ip = result["proxy_ip"]
        if direct.get("direct_blocked") is False:
            result.update(verdict="leak",
                          verdict_text="检测到直连出口：" + "、".join(direct.get("reachable_hosts") or []) +
                                       "；设备并非全流量受控")
        elif ip and lease_ip and ip == lease_ip:
            if direct.get("direct_blocked"):
                result.update(ok=True, verdict="ok",
                              verdict_text=f"代理出口与租约一致（{ip}），直连已被阻断")
            else:
                result.update(ok=True, verdict="proxy_ok",
                              verdict_text=f"代理出口与租约一致（{ip}），直连阻断未验证")
        elif ip and lease_ip and ip != lease_ip:
            result.update(verdict="mismatch",
                          verdict_text=f"设备代理出口 {ip} 与租约记录 {lease_ip} 不一致")
        elif not ip and direct.get("direct_blocked"):
            result.update(verdict="blocked",
                          verdict_text="设备当前无法出网（代理路径不可用，直连已阻断），符合失败即断开")
        else:
            result.update(verdict="unknown",
                          verdict_text="无法确认：" + (result["proxy_error"] or direct.get("detail") or "证据不足"))
        try:
            self.repo.update_virtual_device(device_id,
                                            last_probe_json=json.dumps(result, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
        return result

    def verify_network(self, device_id: int, record: bool = False) -> dict[str, Any]:
        """完整网络结论：设备内取证 + NetGuard 策略 + 锁定证据。"""
        from app.netguard.policy import LEVEL_BLOCKED, LEVEL_SAFE, LEVEL_WARNING, Verdict

        probe = self.probe_egress(device_id)
        row = self.device(device_id)
        verdict = Verdict(scope=f"Android 设备 {row.get('name')}")
        mode = row.get("net_mode") or ""
        locked = int(row.get("net_locked") or 0)
        if mode == MODE_LOCK and locked:
            verdict.add("lock", "网络层锁定", LEVEL_SAFE,
                        "设备内 OUTPUT 白名单已生效：非代理流量（含 UDP/DNS/IPv6）一律拒绝")
        elif mode:
            verdict.add("lock", "网络层锁定", LEVEL_WARNING,
                        "仅系统 HTTP 代理，部分 App/协议可绕过；无全设备保证")
        else:
            verdict.add("lock", "网络层锁定", LEVEL_WARNING, "设备未启动或无网络模式记录")
        if row.get("lease_id") and (self.repo.get_lease(row["lease_id"]) or {}).get("state") == "active":
            verdict.add("lease", "代理租约", LEVEL_SAFE, str(row["lease_id"]))
        else:
            verdict.add("lease", "代理租约", LEVEL_BLOCKED, "没有有效租约")
        pv = probe.get("verdict")
        if pv == "ok":
            verdict.add("dataplane", "设备数据面", LEVEL_SAFE, probe.get("verdict_text", ""))
        elif pv in ("leak", "mismatch"):
            verdict.add("dataplane", "设备数据面", LEVEL_BLOCKED, probe.get("verdict_text", ""))
        elif pv == "blocked":
            verdict.add("dataplane", "设备数据面", LEVEL_BLOCKED, probe.get("verdict_text", ""))
        else:
            verdict.add("dataplane", "设备数据面", LEVEL_WARNING, probe.get("verdict_text", ""))
        verdict.add("coverage", "流量覆盖范围", LEVEL_SAFE if probe.get("direct_blocked") else LEVEL_WARNING,
                    "HTTP(S) 走代理；其他协议被拒绝（不做透明转发），不存在直连兜底"
                    if probe.get("direct_blocked") else "尚未证明其他协议会被阻断")
        verdict.exit_ip = probe.get("proxy_ip", "")
        verdict.finalize()
        status = {
            "verdict": verdict.level, "verdict_text": verdict.level_text,
            "summary": verdict.summary(), "checked_at": verdict.checked_at,
            "probe": probe, "findings": [f.to_dict() for f in verdict.findings],
            "mode": mode, "locked": locked,
        }
        self._store_net_status(device_id, status)
        if record:
            self._event(device_id, "verify", probe.get("verdict", "unknown"),
                        probe.get("verdict_text", ""), row.get("lease_id"))
        return status

    # ------------------------------------------------------------ 代理分配 / 阻断
    def network_status(self, device_id: int) -> dict[str, Any]:
        row = self.device(device_id)
        runtime = self._runtime.get(device_id) or {}
        gateway = runtime.get("gateway")
        stats = gateway.stats() if gateway else None
        status: dict[str, Any] = {
            "device_id": device_id, "name": row.get("name"),
            "state": row.get("state"), "net_mode": row.get("net_mode"),
            "net_locked": bool(row.get("net_locked")), "lease_id": row.get("lease_id"),
            "gateway_port": row.get("gateway_port"),
            "http_proxy_url": row.get("http_proxy_url"),
            "suspended": getattr(gateway, "suspended", None) if gateway else None,
            "checked_at": row.get("net_checked_at"),
            "last_probe": None, "verdict": "unknown", "verdict_text": "未验证",
        }
        if row.get("last_probe_json"):
            try:
                status["last_probe"] = json.loads(row["last_probe_json"])
            except (TypeError, ValueError):
                pass
        if row.get("net_status_json"):
            try:
                saved = json.loads(row["net_status_json"])
                status["verdict"] = saved.get("verdict", "unknown")
                status["verdict_text"] = saved.get("verdict_text", "")
                status["summary"] = saved.get("summary", "")
            except (TypeError, ValueError):
                pass
        if stats:
            status["gateway"] = {
                "accepted": stats.accepted, "denied": stats.denied, "failed": stats.failed,
                "active": stats.active, "bytes_up": stats.bytes_up, "bytes_down": stats.bytes_down,
                "generation": stats.generation, "suspended": stats.suspended,
            }
        return status

    def rotate_proxy(self, device_id: int, verify: bool = True) -> dict[str, Any]:
        """换一个代理出口：只影响这一台设备，不影响其他设备与下载任务。"""
        runtime = self._runtime.get(device_id)
        if not runtime or runtime.get("gateway") is None:
            raise DeviceError("设备未运行，不能更换代理")
        gateway = runtime["gateway"]
        old = runtime.get("lease")
        row = self.device(device_id)
        exclude_nodes: tuple[int, ...] = ()
        exclude_ips: tuple[str, ...] = ()
        if old:
            if getattr(old, "node_id", None):
                exclude_nodes = (int(old.node_id),)
            if getattr(old, "exit_ip", None):
                exclude_ips = (str(old.exit_ip),)
        if row.get("lease_id"):
            try:
                self.leases.release(row["lease_id"], state="released")
            except Exception:  # noqa: BLE001
                logger.debug("释放旧租约失败", exc_info=True)
        gateway.suspend("正在更换代理")
        lease = self.leases.acquire("android", str(device_id), protocols=("http", "https", "socks5"),
                                    exclude_node_ids=exclude_nodes or (),
                                    exclude_exit_ips=exclude_ips or ())
        gateway.switch_lease(lease.id, lease.proxy_url, node_id=lease.node_id, exit_ip=lease.exit_ip)
        runtime["lease"] = lease
        self.repo.update_virtual_device(device_id, lease_id=lease.id, lease_bound_at=now_iso(),
                                        http_proxy_url=f"http://127.0.0.1:{gateway.port}")
        self._event(device_id, "lease", "ok", f"更换代理：{lease.exit_ip or '待验证'}", lease.id)
        if verify:
            status = self.verify_network(device_id, record=True)
            return {"lease_id": lease.id, "exit_ip": lease.exit_ip, "status": status}
        return {"lease_id": lease.id, "exit_ip": lease.exit_ip, "status": None}

    def block_device(self, device_id: int, reason: str = "用户手动阻断") -> None:
        runtime = self._runtime.get(device_id)
        if not runtime or runtime.get("gateway") is None:
            raise DeviceError("设备未运行")
        runtime["gateway"].suspend(reason)
        self._event(device_id, "block", "blocked", reason, self.device(device_id).get("lease_id"))
        self._store_net_status(device_id, {"verdict": "blocked", "verdict_text": reason,
                                           "checked_at": now_iso()})

    def resume_device(self, device_id: int) -> dict[str, Any]:
        """恢复前必须重新验证出口；验证不过就不恢复。"""
        runtime = self._runtime.get(device_id)
        if not runtime or runtime.get("gateway") is None:
            raise DeviceError("设备未运行")
        row = self.device(device_id)
        lease_row = self.repo.get_lease(row.get("lease_id")) if row.get("lease_id") else None
        if not lease_row or lease_row.get("state") != "active":
            raise DeviceError("租约已失效，不能直接恢复；请先更换代理")
        runtime["gateway"].resume()
        status = self.verify_network(device_id, record=True)
        if status.get("probe", {}).get("verdict") == "ok":
            self._event(device_id, "resume", status.get("verdict", ""), "已验证后恢复", row.get("lease_id"))
            return status
        runtime["gateway"].suspend("恢复后验证未通过")
        self._event(device_id, "block", "blocked", "恢复后验证未通过，已再次阻断", row.get("lease_id"))
        raise DeviceError("恢复失败：出口验证未通过（" + str(status.get("verdict_text")) + "）")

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
        self._stop_event.set()
        if self._watchdog is not None and self._watchdog.is_alive():
            self._watchdog.join(timeout=3)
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
