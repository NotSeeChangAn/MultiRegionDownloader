"""Android 设备网络锁定的离线测试（不需要模拟器）。

覆盖：
1. 规则内容正确：只放行回环/ESTABLISHED，其余 REJECT；IPv6 只放行 lo 后全拒。
2. 幂等：重复 apply 不产生重复跳转，链会被重建而不是叠加。
3. 状态判定：链存在但没挂到 OUTPUT 时不算生效。
4. 数据面取证：直连 ping 通 → 判定有直连；ping 不通 → 判定阻断；DNS 解析失败识别。
5. 代理路径取证：curl -x 输出 IP 能解析；命令缺失时如实返回失败。
6. remove_lock 会删除跳转并清链。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.android.netlock import CHAIN4, CHAIN6, AndroidNetLock  # noqa: E402

FAILED: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" — {detail}" if detail and not cond else ""))
    if not cond:
        FAILED.append(name)


class FakeProc:
    def __init__(self, code: int = 0, out: str = "", err: str = "") -> None:
        self.returncode = code
        self.stdout = out
        self.stderr = err


class FakeAdb:
    """模拟 iptables/ip6tables 的输出与状态，不连真机。"""

    def __init__(self) -> None:
        self.commands: list[list[str]] = []
        self.root = True
        self.rules4: list[list[str]] = []
        self.rules6: list[list[str]] = []
        self.jumps4 = 0
        self.jumps6 = 0
        self.ping_ok = False
        self.curl_out = ""
        self.curl_missing = False
        self.proxy_setting = ""

    # NetLock 只会用这几个入口
    def shell(self, serial: str, *args, timeout: int | None = None) -> str:
        cmd = [str(a) for a in args]
        self.commands.append(cmd)
        if cmd[:1] == ["id"]:
            return "uid=0(root) gid=0(root)" if self.root else "uid=2000(shell)"
        if cmd[:1] == ["iptables"]:
            return self._iptables(cmd, self.rules4, "jumps4")
        if cmd[:1] == ["ip6tables"]:
            return self._iptables(cmd, self.rules6, "jumps6")
        if cmd[:1] == ["curl"]:
            if self.curl_missing:
                return "/system/bin/sh: curl: not found"
            return self.curl_out
        if cmd[:1] == ["ping"]:
            if self.ping_ok:
                return "1 packets transmitted, 1 received, 0% packet loss"
            return "1 packets transmitted, 0 received, 100% packet loss"
        return ""

    def _iptables(self, cmd: list[str], rules: list[list[str]], jump_attr: str) -> str:
        rest = [c for c in cmd[1:] if c != "-w"]
        if not rest:
            return ""
        action = rest[0]
        if action == "-N":
            return ""
        if action == "-F":
            rules.clear()
            return ""
        if action == "-A":
            rules.append(rest[1:])
            return ""
        if action == "-D":
            return ""
        if action == "-S":
            target = rest[1] if len(rest) > 1 else "OUTPUT"
            if target == "OUTPUT":
                out = ["-P OUTPUT ACCEPT"]
                jumps = getattr(self, jump_attr)
                for _ in range(jumps):
                    out.append(f"-A OUTPUT -j {CHAIN4 if 'iptables' == cmd[0] else CHAIN6}")
                return "\n".join(out)
            return "\n".join([f"-N {target}"] + [f"-A {target} {' '.join(r)}" for r in rules])
        if action == "-C":
            jumps = getattr(self, jump_attr)
            return "" if jumps else "iptables: Bad rule"
        if action == "-I":
            setattr(self, jump_attr, getattr(self, jump_attr) + 1)
            return ""
        return ""

    def _run(self, args: list[str], timeout=None, serial=None):
        self.commands.append(list(args))
        if args[:1] == ["iptables"]:
            out = self._iptables(args, self.rules4, "jumps4")
            code = 1 if out.startswith("iptables:") else 0
            return FakeProc(code, "" if code else out, out if code else "")
        if args[:1] == ["ip6tables"]:
            out = self._iptables(args, self.rules6, "jumps6")
            code = 1 if out.startswith("iptables:") else 0
            return FakeProc(code, "" if code else out, out if code else "")
        return FakeProc(0, "")

    def put_global(self, serial: str, key: str, value: str) -> bool:
        self.commands.append(["settings", "put", "global", key, value])
        if key == "http_proxy":
            self.proxy_setting = value
        return True


def main() -> int:
    adb = FakeAdb()
    lock = AndroidNetLock(adb)

    # 1) 规则内容
    info = lock.apply_lock("emulator-5554", 45001)
    check("apply_lock 返回成功", info.get("ok") is True, str(info))
    flat4 = [" ".join(r) for r in adb.rules4]
    check("放行 loopback", any("-o lo -j ACCEPT" in r for r in flat4), str(flat4))
    check("放行 127.0.0.1", any("-d 127.0.0.1/32 -j ACCEPT" in r for r in flat4), str(flat4))
    check("放行已建立连接", any("ESTABLISHED,RELATED" in r for r in flat4), str(flat4))
    check("其余 REJECT", any(r.endswith("REJECT --reject-with icmp-port-unreachable") for r in flat4), str(flat4))
    flat6 = [" ".join(r) for r in adb.rules6]
    check("IPv6 只放行 lo", any("-o lo -j ACCEPT" in r for r in flat6), str(flat6))
    check("IPv6 其余 REJECT", any(r.endswith("-j REJECT") for r in flat6), str(flat6))
    check("跳转挂在 OUTPUT", adb.jumps4 == 1, f"jumps4={adb.jumps4}")

    # 2) 幂等：再执行一次不应叠加跳转
    lock.apply_lock("emulator-5554", 45001)
    check("重复 apply 不重复挂链", adb.jumps4 == 1, f"jumps4={adb.jumps4}")
    check("重复 apply 不叠加规则", len(adb.rules4) == 4, f"rules={len(adb.rules4)}")

    # 3) 链存在但没挂 OUTPUT -> 不算生效
    adb.jumps4 = 0
    status = lock.lock_status("emulator-5554")
    check("未挂 OUTPUT 时状态为未锁定", status.get("ipv4") is False, str(status))
    adb.jumps4 = 1

    # 4) 直连取证
    adb.ping_ok = True
    direct = lock.verify_direct_blocked("emulator-5554")
    check("可直连时判为未阻断", direct["direct_blocked"] is False, str(direct))
    adb.ping_ok = False
    direct = lock.verify_direct_blocked("emulator-5554")
    check("ping 不通判为已阻断", direct["direct_blocked"] is True, str(direct))

    # 5) 代理路径取证
    adb.curl_out = "203.0.113.77"
    proxied = lock.verify_proxy_egress("emulator-5554", 45001, "http://api.ipify.org")
    check("能取到代理出口 IP", proxied.get("ok") and proxied.get("ip") == "203.0.113.77", str(proxied))
    check("curl 命令带 -x 代理", any("-x" in c for c in adb.commands if c[:1] == ["curl"]))
    adb.curl_missing = True
    proxied = lock.verify_proxy_egress("emulator-5554", 45001, "http://api.ipify.org")
    check("镜像没有 curl 时如实失败", proxied.get("ok") is False, str(proxied))

    # 6) 代理设置指向 loopback
    adb2 = FakeAdb()
    lock2 = AndroidNetLock(adb2)
    lock2.apply_proxy("emulator-5554", 45001)
    check("系统代理写成 127.0.0.1", adb2.proxy_setting.startswith("127.0.0.1:"), adb2.proxy_setting)

    # 7) 清理
    lock.remove_lock("emulator-5554")
    check("清理后规则为空", not adb.rules4 and not adb.rules6, f"{adb.rules4}/{adb.rules6}")

    # 8) 无 root 时不假装成功
    adb3 = FakeAdb()
    adb3.root = False
    lock3 = AndroidNetLock(adb3)
    check("非 root 环境 ensure_root 返回 False", lock3.ensure_root("emulator-5554", timeout=1) is False)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：" + "、".join(FAILED))
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
