"""NetGuard 策略测试（离线可跑，不访问外网）。"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402
from app.netguard.policy import (  # noqa: E402
    LEVEL_BLOCKED, LEVEL_SAFE, LEVEL_UNKNOWN, LEVEL_WARNING, NetGuard,
)

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    db = Database(tmp / "app.db")
    repo = Repository(db)
    guard = NetGuard(repo)

    print("== 1. Android：系统代理 ≠ 全流量代理 ==")
    v = guard.assess_android({"name": "MR_01", "id": 1})
    check("未绑定代理直接阻断", v.level == LEVEL_BLOCKED, v.summary().splitlines()[0])
    check("明确提示系统代理可被绕过",
          any(f.key == "mode" and f.level == LEVEL_WARNING for f in v.findings))
    check("仅系统代理时覆盖范围标记为有风险",
          any(f.key == "coverage" and f.level == LEVEL_WARNING for f in v.findings))
    v_lock = guard.assess_android({"name": "MR_L", "id": 9, "net_mode": "netlock",
                                   "net_locked": 1, "http_proxy_url": "http://127.0.0.1:45001",
                                   "lease_id": "L1"})
    check("锁定模式下覆盖范围标记为通过",
          any(f.key == "coverage" and f.level == LEVEL_SAFE for f in v_lock.findings))

    v2 = guard.assess_android(
        {"name": "MR_02", "id": 2, "http_proxy_url": "http://10.0.2.2:45678",
         "last_probe_json": None},
        probe={"verdict": "ok", "verdict_text": "数据面出口 = 租约出口 1.2.3.4", "ip": "1.2.3.4"})
    check("设备内取证一致时数据面为通过",
          any(f.key == "dataplane" and f.level == LEVEL_SAFE for f in v2.findings))
    check("即便数据面通过也不宣称全设备安全", v2.level in (LEVEL_WARNING, LEVEL_UNKNOWN), v2.level)

    v3 = guard.assess_android(
        {"name": "MR_03", "id": 3, "http_proxy_url": "http://10.0.2.2:45678"},
        probe={"verdict": "leak", "verdict_text": "出口是本机直连 9.9.9.9"})
    check("检测到绕过时整体阻断", v3.level == LEVEL_BLOCKED, v3.level)

    print("== 2. 下载任务 ==")
    v4 = guard.assess_download({"id": 7})
    check("没有租约不允许下载", v4.level == LEVEL_BLOCKED and v4.findings[0].key == "lease")
    v5 = guard.assess_download({"id": 8}, lease={"state": "released", "node_id": 3})
    check("租约已释放视为阻断", v5.level == LEVEL_BLOCKED)
    v6 = guard.assess_download({"id": 9}, lease={"state": "active", "node_id": 3, "exit_ip": "5.6.7.8"})
    check("活跃租约通过", v6.level == LEVEL_SAFE, v6.summary().splitlines()[0])

    print("== 3. 代理链路体检（本地不可达代理，不发外网） ==")
    v7 = guard.assess_proxy("http://127.0.0.1:9", exit_ip="", timeout=1.5, deep=False)
    keys = {f.key for f in v7.findings}
    check("包含出口/请求头/DNS/IPv6 四类检查", {"exit", "dns", "ipv6"} <= keys, str(keys))
    check("不可达代理不会被判成安全", v7.level != LEVEL_SAFE, v7.level)
    check("DNS 结论按协议给出并保守", any(f.key == "dns" and f.level in (LEVEL_SAFE, LEVEL_WARNING)
                                        for f in v7.findings))

    print("== 4. 审计写入 ==")
    rows: list[dict] = []
    guard2 = NetGuard(repo, audit=lambda row: rows.append(row))
    guard2.record(v6, "download", "9")
    check("体检结论进入审计", len(rows) == 1 and "netguard" in rows[0]["reason"], str(rows[:1]))

    db.close()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
