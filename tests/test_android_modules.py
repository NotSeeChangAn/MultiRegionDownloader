"""Android / 资源闸门模块的静态与离线测试。

说明：本机没有安装 Android SDK 时无法真正启动模拟器，这里只验证：
- SDK 检测结论是否自洽（不会把缺失说成就绪）
- 资源公式与设备上限
- AVD/模拟器命令拼装
- 设备生命周期与"删除必须确认"的硬约束

真正启动 AVD 的能力验证见 docs/完整测试报告.md 的阻塞说明。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.android import sdk as sdk_mod  # noqa: E402
from app.android.emulator import EmulatorOptions, EmulatorProcess  # noqa: E402
from app.android.manager import DeviceError, VirtualDeviceManager  # noqa: E402
from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402
from app.resources.center import ResourceCenter, ResourceSnapshot  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


class DummyLeases:
    def acquire(self, *a, **k):
        raise RuntimeError("测试不启动真实租约")

    def release(self, *a, **k):
        return None


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="android-test-"))
    db = Database(tmp / "app.db")
    repo = Repository(db)
    repo.set_setting("device_manage_limit", 10)

    print("== 1. SDK 检测自洽性 ==")
    info = sdk_mod.detect()
    check("就绪状态与组件一致",
          info.ready == (info.has_platform_tools and info.has_emulator and info.has_avdmanager),
          f"root={info.root or '未找到'}")
    check("未就绪时给出原因", info.ready or bool(info.problems), "；".join(info.problems))
    plan = sdk_mod.install_plan()
    check("安装计划包含 3 个必需组件", len(plan) == 3, str([p["package"] for p in plan]))
    check("安装计划标明大小", all(p["size"] for p in plan))

    print("== 2. 资源闸门公式 ==")
    rc = ResourceCenter(repo, str(tmp))
    snap = ResourceSnapshot(ram_total_mb=32768, ram_avail_mb=18432, cpu_logical=20,
                            cpu_load_pct=12.0, disk_free_gb={"D:\\": 482.7})
    gate = rc.gate(snap, 2048, 2)
    reserve = max(4096, int(32768 * 0.25))
    per_dev = 2048 + 500
    ram_cap = (18432 - reserve) // per_dev
    cpu_cap = int(0.75 * 20 / 2)
    disk_cap = int((482.7 - 20) / 2.5)
    expect = max(0, min(ram_cap, cpu_cap, disk_cap, 10))
    check("内存预留 = max(4096, 25%)", gate.reserve_mb == reserve, str(gate.reserve_mb))
    check("单台内存 = profile + 500MB", gate.per_device_mb == per_dev, str(gate.per_device_mb))
    check("允许台数 = min(ram,cpu,disk,上限)", gate.allowed == expect,
          f"got={gate.allowed} expect={expect} ({gate.ram_cap}/{gate.cpu_cap}/{gate.disk_cap})")
    check("上限不超过 10 台", gate.allowed <= 10, str(gate.allowed))

    big = rc.gate(ResourceSnapshot(ram_total_mb=262144, ram_avail_mb=240000, cpu_logical=128,
                                   disk_free_gb={"D:\\": 2000}), 1024, 1)
    check("资源极充足时仍封顶 10 台", big.allowed == 10, str(big.allowed))

    low = rc.gate(ResourceSnapshot(ram_total_mb=8192, ram_avail_mb=3000, cpu_logical=4,
                                   disk_free_gb={"D:\\": 60}), 2048, 2)
    check("内存不足时拒绝启动", low.allowed == 0 and bool(low.reason), low.describe())

    print("== 3. 模拟器命令拼装 ==")
    (tmp / "sdk").mkdir(exist_ok=True)
    fake_emu = tmp / "sdk" / "emulator.exe"
    fake_emu.write_bytes(b"MZ")
    fake_sdk = sdk_mod.SdkInfo(root=str(tmp / "sdk"), emulator=str(fake_emu),
                               adb=str(tmp / "adb.exe"))
    proc = EmulatorProcess(fake_sdk, EmulatorOptions(name="MR_test", port=5556, ram_mb=2048,
                                                     cores=2, http_proxy="http://10.0.2.2:45678"),
                           avd_home=str(tmp / "avd"), log_path=str(tmp / "emu.log"))
    cmd = proc.command()
    joined = " ".join(cmd)
    check("使用 -avd 指定设备", "-avd MR_test" in joined, joined)
    check("设置宿主机网关代理", "-http-proxy http://10.0.2.2:45678" in joined)
    check("无窗口运行（画面走 screencap）", "-no-window" in cmd)
    check("指定内存与核数", "-memory 2048" in joined and "-cores 2" in joined)
    check("端口与串号一致", proc.options.serial == "emulator-5556", proc.options.serial)

    print("== 4. 设备生命周期与删除确认 ==")
    manager = VirtualDeviceManager(repo, DummyLeases(), str(tmp))
    data_dir = tmp / "runtime" / "android" / "devices" / "MR_unit_01"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "userdata-qemu.img").write_bytes(b"fake-disk")
    device_id = repo.create_virtual_device({
        "name": "MR_unit_01", "backend": "avd", "avd_name": "MR_unit_01",
        "state": "CREATED", "data_dir": str(data_dir)})
    try:
        manager.delete(device_id, confirmed=False)
        check("未确认删除被拒绝", False, "竟然执行了删除")
    except DeviceError:
        check("未确认删除被拒绝", True)
    check("设备仍在", manager.device(device_id)["state"] == "CREATED")

    try:
        manager.start(device_id)
        check("缺少 SDK 时启动失败", False, "竟然启动成功")
    except DeviceError as exc:
        check("缺少 SDK 时启动失败并说明原因", "SDK" in str(exc) or "环境" in str(exc), str(exc)[:80])
    row = manager.device(device_id)
    check("失败后状态为 ERROR 且有错误信息", row["state"] == "ERROR" and bool(row["last_error"]),
          row["state"])

    marked = manager.request_delete(device_id)
    check("待删除只是标记，不删数据", marked["state"] == "PENDING_DELETE"
          and Path(marked["data_dir"]).exists(), marked["state"])
    deleted = manager.delete(device_id, confirmed=True)
    check("确认后才变成已删除", deleted["state"] == "DELETED" and deleted["deleted_at"])
    check("设备不在默认列表里", all(d["id"] != device_id for d in manager.devices()))

    kept_id = repo.create_virtual_device({"name": "MR_unit_02", "state": "STOPPED",
                                          "avd_name": "MR_unit_02"})
    manager.keep(kept_id, "测试结束保留")
    kept = manager.device(kept_id)
    check("保留操作不会删除设备", kept["state"] == "STOPPED" and kept["keep_reason"] == "测试结束保留")

    db.close()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
