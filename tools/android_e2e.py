"""Android 实机模拟器验收脚本（T-26~T-34 / P6 六项测试）。

前提（缺一不可，缺了脚本会如实返回 BLOCKED，不会假装通过）：
1. Android SDK（platform-tools / emulator / system-images;android-34;google_apis;x86_64）
2. WHPX 或 AEHD 硬件加速可用（BIOS 虚拟化 + Windows「虚拟机监控程序平台」）
3. 数据库里有可用的代理节点（脚本会复制真实库到临时目录，不动 data\\app.db）

用法：
    .\\.venv\\Scripts\\python.exe tools\\android_e2e.py
    .\\.venv\\Scripts\\python.exe tools\\android_e2e.py --apk a.apk --apk b.apk
    .\\.venv\\Scripts\\python.exe tools\\android_e2e.py --keep    # 保留测试设备，便于人工查看

输出：
    docs\\Android实机测试报告.md    （每次覆盖，逐项 PASS/FAIL/BLOCKED/SKIP + 证据）
    docs\\android_e2e_result.json   （原始结果，便于比对）
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.services import Services  # noqa: E402

RESULTS: list[dict] = []


def record(test: str, status: str, detail: str, evidence: dict | None = None) -> None:
    RESULTS.append({"test": test, "status": status, "detail": detail,
                    "evidence": evidence or {}, "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
    color = {"PASS": "PASS", "FAIL": "FAIL", "BLOCKED": "BLOCK", "SKIP": "SKIP"}.get(status, status)
    print(f"[{color}] {test} — {detail}")


def prepare_db() -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="mrd-e2e-"))
    src = ROOT / "data" / "app.db"
    if src.exists():
        shutil.copy2(src, tmp / "app.db")
    return tmp / "app.db"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apk", action="append", default=[], help="第三方 APK 路径，可重复")
    parser.add_argument("--keep", action="store_true", help="结束后保留设备（默认删除测试设备）")
    args = parser.parse_args()

    db_path = prepare_db()
    services = Services(db_path=db_path)
    manager = services.virtual_devices
    if manager is None:
        record("环境", "BLOCKED", "虚拟设备管理器未初始化")
        return finish(services)

    info = manager.sdk(refresh=True)
    accel = manager.acceleration()
    if not info.ready:
        detail = "Android SDK 未就绪：" + info.summary()
        if not accel.get("ok"):
            detail += "；硬件加速不可用：" + str(accel.get("detail", ""))[:200]
        record("环境", "BLOCKED", detail)
        return finish(services)
    if not accel.get("ok"):
        record("环境", "BLOCKED", "硬件加速不可用（需 BIOS 虚拟化 + Windows 虚拟机监控程序平台）："
                                 + str(accel.get("detail", ""))[:300])
        return finish(services)

    profiles = manager.profiles()
    if not profiles:
        record("环境", "BLOCKED", "没有设备模板")
        return finish(services)
    profile = profiles[0]

    device_ids: list[int] = []
    try:
        # ---------------- 测试一：基本代理连接 ----------------
        try:
            started = time.time()
            device_ids = manager.create(profile["id"], 1, "e2e", start=False)
            device_id = device_ids[0]
            manager.start(device_id)
            status = manager.verify_network(device_id, record=True)
            probe = status.get("probe") or {}
            ok = probe.get("verdict") == "ok"
            record("测试一：基本代理连接", "PASS" if ok else "FAIL",
                   probe.get("verdict_text", ""),
                   {"device_id": device_id, "net_mode": status.get("mode"),
                    "proxy_ip": probe.get("proxy_ip"), "direct_blocked": probe.get("direct_blocked"),
                    "seconds": round(time.time() - started, 1)})
        except Exception as exc:  # noqa: BLE001
            record("测试一：基本代理连接", "FAIL", f"启动/验证失败：{exc}")
            return finish(services, device_ids, args.keep)

        device_id = device_ids[0]

        # ---------------- 测试二：第三方 App ----------------
        if not args.apk:
            record("测试二：第三方 App 网络", "SKIP", "未提供 --apk，无法验证第三方应用流量")
        else:
            installed = []
            for apk in args.apk:
                if not Path(apk).exists():
                    record("测试二：第三方 App 网络", "SKIP", f"APK 不存在：{apk}")
                    continue
                ok, text = manager.install_apk(device_id, apk)
                installed.append((apk, ok, text[:120]))
            record("测试二：第三方 App 网络", "SKIP" if not installed else "FAIL",
                   "已安装 APK，但网关目前不做进程/UID 归因：无法证明每个 App 的流量都走了代理。"
                   "可证明的是：设备内非代理流量被阻断（见测试四），因此 App 不存在直连出口。"
                   if installed else "没有成功安装 APK",
                   {"installed": installed})

        # ---------------- 测试三：代理失效断网 ----------------
        lease_id = manager.device(device_id).get("lease_id")
        services.repo.update_lease(lease_id, state="released") if lease_id else None
        time.sleep(25)  # 等看护线程（默认 20s）判定
        status = manager.network_status(device_id)
        suspended = status.get("suspended") or (status.get("gateway") or {}).get("suspended")
        probe = status.get("last_probe") or {}
        record("测试三：代理失效断网", "PASS" if suspended else "FAIL",
               f"租约置为 released 后网关状态：{suspended or '未阻断'}",
               {"lease_id": lease_id, "gateway_suspended": suspended,
                "direct_blocked": probe.get("direct_blocked")})
        # 恢复：换新代理并复验
        try:
            manager.rotate_proxy(device_id)
            status2 = manager.verify_network(device_id, record=True)
            record("测试三·恢复", "PASS" if status2.get("probe", {}).get("verdict") == "ok" else "FAIL",
                   status2.get("verdict_text", ""))
        except Exception as exc:  # noqa: BLE001
            record("测试三·恢复", "FAIL", f"恢复失败：{exc}")

        # ---------------- 测试四：DNS 与 IPv6 ----------------
        status = manager.verify_network(device_id, record=True)
        probe = status.get("probe") or {}
        lock_ok = bool(status.get("locked"))
        record("测试四：DNS/IPv6 无直连", "PASS" if probe.get("direct_blocked") and lock_ok else "FAIL",
               f"直连阻断={probe.get('direct_blocked')} DNS阻断={probe.get('dns_blocked')} 锁定={lock_ok}",
               {"probe": probe, "findings": status.get("findings")})

        # ---------------- 测试五：多设备隔离 ----------------
        try:
            second = manager.create(profile["id"], 1, "e2e2", start=False)[0]
            device_ids.append(second)
            manager.start(second)
            s1 = manager.verify_network(device_id, record=True)
            s2 = manager.verify_network(second, record=True)
            ip1 = (s1.get("probe") or {}).get("proxy_ip")
            ip2 = (s2.get("probe") or {}).get("proxy_ip")
            isolated = bool(ip1 and ip2 and ip1 != ip2)
            record("测试五：多设备隔离", "PASS" if isolated else "FAIL",
                   f"两台出口 {ip1} / {ip2}（不同={isolated}）",
                   {"ip1": ip1, "ip2": ip2})
            manager.stop(second)
            after = manager.network_status(device_id)
            record("测试五·单台停止不影响另一台", "PASS" if not after.get("suspended") else "FAIL",
                   f"第一台状态：{after.get('verdict_text')}")
        except Exception as exc:  # noqa: BLE001
            record("测试五：多设备隔离", "FAIL", f"失败：{exc}")

        # ---------------- 测试六：重启与数据持久化 ----------------
        try:
            data_dir = Path(manager.device(device_id).get("data_dir") or "")
            manager.stop(device_id)
            existed = data_dir.exists()
            row = manager.device(device_id)
            record("测试六：停止后数据保留", "PASS" if existed and row.get("state") == "STOPPED" else "FAIL",
                   f"数据目录存在={existed} 状态={row.get('state')}")
            manager.start(device_id)
            s3 = manager.verify_network(device_id, record=True)
            record("测试六·恢复后重新验证", "PASS" if (s3.get("probe") or {}).get("verdict") == "ok" else "FAIL",
                   s3.get("verdict_text", ""))
        except Exception as exc:  # noqa: BLE001
            record("测试六：重启与数据持久化", "FAIL", f"失败：{exc}")

    finally:
        if not args.keep:
            for device_id in device_ids:
                try:
                    manager.request_delete(device_id)
                    manager.delete(device_id, confirmed=True)
                except Exception:  # noqa: BLE001
                    pass

    return finish(services, device_ids, args.keep)


def finish(services: Services, device_ids: list[int] | None = None, keep: bool = False) -> int:
    docs = ROOT / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    passed = sum(1 for r in RESULTS if r["status"] == "PASS")
    failed = sum(1 for r in RESULTS if r["status"] == "FAIL")
    blocked = sum(1 for r in RESULTS if r["status"] == "BLOCKED")
    skipped = sum(1 for r in RESULTS if r["status"] == "SKIP")

    lines = ["# Android 实机模拟器测试报告", "",
             f"- 生成时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"- 结果：PASS {passed} / FAIL {failed} / BLOCKED {blocked} / SKIP {skipped}",
             "- 说明：本报告只记录真实执行结果；SDK/加速缺失时对应项为 BLOCKED，不代表通过。",
             "", "| 测试项 | 结果 | 说明 |", "| --- | --- | --- |"]
    for item in RESULTS:
        lines.append(f"| {item['test']} | {item['status']} | {item['detail'].replace('|', '/')} |")
    lines += ["", "## 证据明细", "", "```json",
              json.dumps(RESULTS, ensure_ascii=False, indent=2), "```", ""]
    (docs / "Android实机测试报告.md").write_text("\n".join(lines), encoding="utf-8")
    (docs / "android_e2e_result.json").write_text(
        json.dumps(RESULTS, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        services.shutdown(3)
    except Exception:  # noqa: BLE001
        pass
    print(f"\n报告已写入 docs\\Android实机测试报告.md（PASS {passed} / FAIL {failed} / "
          f"BLOCKED {blocked} / SKIP {skipped}）")
    if failed or blocked:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
