"""设备网络看护（fail-closed）测试：租约失效必须立即阻断，且不自动直连/不自动换节点。

用轻量假对象代替数据库与网关，不启动模拟器。
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.android.manager import VirtualDeviceManager  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


class FakeRepo:
    def __init__(self) -> None:
        self.settings = {"device_watchdog_sec": "3600", "device_probe_interval_min": "60"}
        self.leases: dict[str, dict] = {}
        self.events: list[tuple] = []
        self.device_updates: list[dict] = []
        self.rows = {
            1: {"id": 1, "name": "dev1", "state": "RUNNING", "lease_id": "L1",
                "gateway_port": 45001, "net_mode": "netlock", "net_locked": 1,
                "last_probe_json": "", "net_status_json": ""},
        }

    def get_setting(self, key, default=""):
        return self.settings.get(key, default)

    def get_int(self, key, default=0):
        try:
            return int(self.settings.get(key, default))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key, default=False):
        return str(self.settings.get(key, "1" if default else "0")) not in ("0", "false", "")

    def get_lease(self, lease_id):
        return self.leases.get(lease_id)

    def add_net_event(self, device_id, event, verdict="", detail="", lease_id=None):
        self.events.append((device_id, event, verdict, detail, lease_id))

    def update_virtual_device(self, device_id, **fields):
        self.device_updates.append({"id": device_id, **fields})
        row = self.rows.get(device_id)
        if row:
            row.update(fields)

    def get_virtual_device(self, device_id):
        row = self.rows.get(device_id)
        return dict(row) if row else None

    def list_virtual_devices(self, include_deleted=False):
        return [dict(r) for r in self.rows.values()]

    def count_virtual_devices(self, include_deleted=False, only_running=False):
        return len(self.rows)

    def list_device_profiles(self):
        return []


class FakeLeases:
    def __init__(self) -> None:
        self.released: list[str] = []

    def release(self, lease_id, state="released"):
        self.released.append(lease_id)

    def acquire(self, *a, **kw):
        raise AssertionError("看护逻辑不允许自动申请新租约（必须由用户触发换代理）")


class FakeGateway:
    def __init__(self) -> None:
        self.suspended = None
        self.stopped = False
        self.port = 45001

    def suspend(self, reason):
        self.suspended = reason

    def resume(self):
        self.suspended = None

    def stop(self):
        self.stopped = True

    def stats(self):
        return SimpleNamespace(accepted=1, denied=0, failed=0, active=0, bytes_up=10,
                               bytes_down=20, generation=1, suspended=self.suspended)


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    repo = FakeRepo()
    manager = VirtualDeviceManager(repo, FakeLeases(), str(tmp))
    gateway = FakeGateway()
    manager._runtime[1] = {"gateway": gateway, "lease": SimpleNamespace(id="L1"),
                           "emulator": None, "port": 5554, "serial": "emulator-5554",
                           "net_mode": "netlock", "locked": 1}

    # 1) 租约不存在 → 立即阻断
    repo.leases["L1"] = {"id": "L1", "state": "released"}
    manager._watchdog_once(deep_every=3600)
    check("租约失效后网关被阻断", gateway.suspended is not None, str(gateway.suspended))
    check("阻断原因写明租约失效", "租约" in (gateway.suspended or ""), str(gateway.suspended))
    check("写入 block 事件", any(e[1] == "block" for e in repo.events), str(repo.events))
    check("状态落库为 blocked",
          any(u.get("net_status_json") and "blocked" in u["net_status_json"] for u in repo.device_updates))

    # 2) 再次轮询不重复写事件
    before = len(repo.events)
    manager._watchdog_once(deep_every=3600)
    check("阻断后不重复记录", len(repo.events) == before, f"{before} -> {len(repo.events)}")

    # 3) 租约恢复 active 且未阻断 → 不会被无故 suspend
    gateway.suspended = None
    repo.leases["L1"] = {"id": "L1", "state": "active", "exit_ip": "203.0.113.9"}
    manager._watchdog_once(deep_every=0)  # 触发一次周期复检（会因无 adb 失败但不应阻断）
    check("租约有效时不误阻断", gateway.suspended is None, str(gateway.suspended))

    # 4) 关闭时释放租约与网关
    manager.shutdown()
    check("shutdown 关闭网关", gateway.stopped is True)
    check("shutdown 停止看护线程", not any(t.name == "android-net-watchdog" and t.is_alive()
                                            for t in __import__("threading").enumerate()))
    time.sleep(0.1)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：" + "、".join(FAILED))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
