"""租约管理器测试：独占去重、冷却、释放、池、仓储 v3 方法（临时库，不碰真实数据）。

运行： .\.venv\Scripts\python.exe tests\test_lease_manager.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core.region import RegionQuery  # noqa: E402
from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402
from app.netguard.lease import LeaseManager, LeaseUnavailable  # noqa: E402
from app.proxy.model import ProxyNode  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


class FakeGeo:
    def lookup(self, ip):
        from app.geoip.model import GeoInfo

        mapping = {
            "10.0.0.1": ("中国", "安徽省", "阜阳市", "临泉县"),
            "10.0.0.2": ("中国", "安徽省", "阜阳市", "颍上县"),
            "10.0.0.3": ("中国", "安徽省", "阜阳市", "颍州区"),
        }
        country, province, city, district = mapping.get(ip, ("未知", None, None, None))
        return GeoInfo(ip=ip, country=country, province=province, city=city,
                       district=district, precision="district" if district else "country",
                       source="fake")


class FakeVerifier:
    """把 host 映射成固定的出口 IP，并可注入失败。"""

    def __init__(self):
        self.fail_hosts: set[str] = set()
        self.calls: list[str] = []
        self.geo = FakeGeo()

    def verify_node(self, node, query=None, timeout=None, check_leak=None):
        from app.core.verify import Verification

        self.calls.append(node.host)
        if node.host in self.fail_hosts:
            return Verification(False, error="模拟失败")
        ip = {"n1": "10.0.0.1", "n2": "10.0.0.1", "n3": "10.0.0.2", "n4": "10.0.0.3"}.get(node.host)
        if ip is None:
            return Verification(False, error="未知节点")
        geo = self.geo.lookup(ip)
        return Verification(True, exit_ip=ip, latency_ms=10, geo=geo, ip_version=4,
                            direct_baseline=True, leak_checked=True)


def add_node(repo, host: str, port: int, *, protocol="http", latency=None):
    node = ProxyNode(name=host, host=host, port=port, protocol=protocol, latency_ms=latency)
    node.status = "available"
    node.exit_ip = {"n1": "10.0.0.1", "n2": "10.0.0.1", "n3": "10.0.0.2", "n4": "10.0.0.3"}.get(host)
    node.geo_country = "中国"
    node.geo_province = "安徽省"
    node.geo_city = "阜阳市"
    node.geo_precision = "city"
    return repo.add_node(node)


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="lease-test-"))
    db = Database(tmp / "app.db")
    repo = Repository(db)
    verifier = FakeVerifier()
    leases = LeaseManager(repo, verifier)

    ids = {
        "n1": add_node(repo, "n1", 8001, latency=50),
        "n2": add_node(repo, "n2", 8002, latency=10),
        "n3": add_node(repo, "n3", 8003, latency=30),
        "n4": add_node(repo, "n4", 8004, latency=40),
    }

    print("== 1. 基本分配与租约入库 ==")
    lease = leases.acquire("test", "a", verify=True, wait_ms=0)
    check("拿到租约", lease is not None and lease.state == "active")
    check("优先低延迟节点", lease.node_id == ids["n2"], f"node_id={lease.node_id}")
    row = repo.get_lease(lease.id)
    check("租约写入数据库且为 active", row is not None and row["state"] == "active")
    check("记录出口 IP", row["exit_ip"] == "10.0.0.1", str(row["exit_ip"]))

    print("== 2. 按实际出口 IP 去重（不同节点同出口不能同时占用） ==")
    lease2 = leases.acquire("test", "b", verify=True, wait_ms=0)
    check("第二个租约换了出口", lease2.exit_ip != lease.exit_ip, f"{lease.exit_ip} vs {lease2.exit_ip}")
    check("没有复用同出口节点 n1", lease2.node_id != ids["n1"])
    check("活跃出口去重计数正确", repo.count_active_exit_ip("10.0.0.1") == 1,
          str(repo.count_active_exit_ip("10.0.0.1")))

    print("== 3. 释放后可再次分配 ==")
    leases.release(lease.id)
    leases.release(lease2.id)
    check("release 后状态为 released", repo.get_lease(lease.id)["state"] == "released")
    again = leases.acquire("test", "c", verify=True, wait_ms=0)
    check("释放后能重新拿到租约", again is not None)
    leases.release(again.id)

    print("== 4. 节点验证失败 → 冷却 → LeaseUnavailable ==")
    verifier.fail_hosts = {"n1", "n2", "n3", "n4"}
    try:
        leases.acquire("test", "d", verify=True, wait_ms=0)
        check("全部失败时应抛异常", False)
    except LeaseUnavailable as exc:
        check("全部失败时抛 LeaseUnavailable", True, str(exc)[:40])
    check("失败节点进入冷却", len(leases.cooldown_snapshot()) >= 1)

    print("== 5. only_node_id 严格绑定 ==")
    verifier.fail_hosts = set()
    leases.clear_cooldown()
    lease4 = leases.acquire("download", "t1", only_node_id=ids["n4"], verify=True, wait_ms=0)
    check("只使用指定节点", lease4.node_id == ids["n4"], str(lease4.node_id))
    leases.release(lease4.id)

    print("== 6. 区域筛选（区县级要求精度不足必须拒绝） ==")
    q = RegionQuery(country="中国", province="安徽省", city="阜阳市", district="临泉县")
    try:
        leases.acquire("test", "e", query=q, verify=True, wait_ms=0)
        check("区县要求应被拒绝（节点只有市级精度）", False)
    except LeaseUnavailable:
        check("区县要求被正确拒绝", True)

    print("== 7. 释放所有者全部租约 ==")
    leases.acquire("test", "f", verify=True, wait_ms=0)
    leases.acquire("test", "f", verify=True, wait_ms=0)
    n = leases.release_owner("test", "f")
    check("按所有者释放", n >= 1, f"released={n}")
    check("释放后无该所有者活跃租约",
          all(str(r["owner_id"]) != "f" for r in repo.list_leases(state="active")))

    print("== 8. 仓库 v3：供应商 / 设备 / 审计 ==")
    pid = repo.upsert_provider({"name": "测试供应商", "kind": "list",
                                "list_url": "https://example.com/list.txt"})
    check("供应商写入", repo.get_provider(pid)["name"] == "测试供应商")
    repo.mark_provider_fetch(pid, 12)
    check("供应商拉取计数", repo.get_provider(pid)["last_fetch_count"] == 12)

    dev_id = repo.create_virtual_device({"name": "avd-test", "avd_name": "avd_test",
                                         "state": "CREATED", "data_dir": str(tmp / "avd")})
    dev = repo.get_virtual_device(dev_id)
    check("虚拟设备创建", dev["state"] == "CREATED")
    repo.update_virtual_device(dev_id, state="RUNNING", port=5554)
    check("虚拟设备状态更新", repo.get_virtual_device(dev_id)["state"] == "RUNNING")
    check("设备计数不含已删除", repo.count_virtual_devices() == 1)
    repo.update_virtual_device(dev_id, state="DELETED")
    check("已删除设备不计入", repo.count_virtual_devices() == 0)
    check("默认设备模板已种子化", len(repo.list_device_profiles()) >= 3)

    repo.add_audit_rows([{"owner_type": "test", "owner_id": "x", "host": "a.com", "port": 443,
                          "allowed": 1, "reason": "tunnel"}])
    check("审计写入", len(repo.list_audit()) >= 1)

    print("== 9. 过期租约回收 ==")
    expired = repo.create_lease({"owner_type": "test", "owner_id": "old", "state": "active",
                                 "node_id": 999, "exit_ip": "9.9.9.9",
                                 "created_at": "2020-01-01T00:00:00"})
    n = leases.sweep()
    check("过期租约被回收", repo.get_lease(expired)["state"] == "expired", f"swept={n}")

    db.close()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
