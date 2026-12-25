"""Android 设备网络锁定：把"系统 HTTP 代理"升级为可验证的「全设备流量管控」。

为什么需要它
- ``settings put global http_proxy`` 只影响遵循系统代理的 App；部分 App/库会直连，
  UDP、QUIC、DNS、IPv6 也不走 HTTP 代理。仅靠系统代理无法宣称"全设备走代理"。
- 本项目不伪造设备身份，只解决"网络从哪出去、能不能绕过"。

实现（无需安装任何 App）
1. ``adb reverse tcp:<port> tcp:<port>``：把设备内 ``127.0.0.1:<port>`` 映射到
   Windows 宿主机上 EXE 的租约网关（解决模拟器里 localhost ≠ 宿主机的问题）。
2. 设备内 ``iptables`` / ``ip6tables`` 建一条 ``MR_LOCK`` 链并挂到 OUTPUT：
   只放行回环与本机端口，其余 TCP/UDP/ICMP 全部 REJECT。
   -> 遵守系统代理的流量经 loopback 进网关；不遵守的流量被拒绝（失败即断开，
      **不存在直连兜底**）。
3. 代理配置改成 ``127.0.0.1:<port>``（配合 reverse），而不是 10.0.2.2。

能力边界（必须如实告知）
- 需要 root（Google APIs 镜像 ``adb root`` 可用；Play 商店镜像不可用）。
- 非 HTTP(S) 的 TCP/UDP 流量会被**阻断**而不是被代理转发：本方案不做透明转发，
  因此"所有 App 都走代理"只在"遵循系统代理的 HTTP(S) 流量"范围内成立，
  其余流量的结论是"不能直连"，不是"已经代理"。
- 权限不足时降级为 ``http_proxy_only``，界面必须标红，不能宣称安全通过。
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

from app.devices.adb import AdbClient, AdbError

logger = logging.getLogger(__name__)

CHAIN4 = "MR_LOCK"
CHAIN6 = "MR6_LOCK"
LOCK_PORT_DEFAULT = 0

MODE_LOCK = "netlock"            # 设备内 iptables 白名单（失败即断网）
MODE_PROXY_ONLY = "http_proxy_only"  # 仅系统代理（可能被绕过，必须标红）


class NetLockError(RuntimeError):
    pass


class AndroidNetLock:
    """对单台模拟器做 reverse 映射 + 输出白名单 + 数据面取证。"""

    def __init__(self, adb: AdbClient, repo=None) -> None:
        self.adb = adb
        self.repo = repo

    # ------------------------------------------------------------ 基础能力
    def is_root(self, serial: str) -> bool:
        try:
            out = self.adb.shell(serial, "id", timeout=10)
        except AdbError:
            return False
        return "uid=0" in out

    def ensure_root(self, serial: str, timeout: float = 25.0) -> bool:
        """尝试 adb root；成功返回 True。会重启 adbd，需要等设备回连。"""
        if self.is_root(serial):
            return True
        try:
            self.adb._run(["root"], serial=serial, timeout=20)  # noqa: SLF001
        except AdbError as exc:
            logger.info("adb root 失败：%s", exc)
            return False
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(2)
            if self.is_root(serial):
                return True
        return False

    # ------------------------------------------------------------ 端口映射
    def ensure_reverse(self, serial: str, port: int) -> bool:
        """把设备 127.0.0.1:port 映射到宿主机同端口；已存在则复用。"""
        try:
            listing = self.adb._run(["reverse", "--list"], serial=serial, timeout=15).stdout  # noqa: SLF001
            if f"tcp:{int(port)}" in (listing or ""):
                return True
            self.adb._run(["reverse", f"tcp:{int(port)}", f"tcp:{int(port)}"],
                          serial=serial, timeout=20)  # noqa: SLF001
            listing = self.adb._run(["reverse", "--list"], serial=serial, timeout=15).stdout  # noqa: SLF001
            return f"tcp:{int(port)}" in (listing or "")
        except AdbError as exc:
            logger.warning("adb reverse 建立失败：%s", exc)
            return False

    def remove_reverse(self, serial: str, port: int) -> None:
        try:
            self.adb._run(["reverse", "--remove", f"tcp:{int(port)}"], serial=serial, timeout=15)  # noqa: SLF001
        except AdbError:
            pass

    # ------------------------------------------------------------ 规则
    def apply_lock(self, serial: str, port: int = 0) -> dict[str, Any]:
        """安装 OUTPUT 白名单。返回 {ok, ipv6, detail}。"""
        detail: list[str] = []
        # 先清掉同名链，保证重复执行幂等
        self._run_quiet(serial, ["iptables", "-w", "-F", CHAIN4])
        self._run_quiet(serial, ["iptables", "-w", "-N", CHAIN4])
        rules4 = [
            ["-A", CHAIN4, "-o", "lo", "-j", "ACCEPT"],
            ["-A", CHAIN4, "-d", "127.0.0.1/32", "-j", "ACCEPT"],
            ["-A", CHAIN4, "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"],
            ["-A", CHAIN4, "-j", "REJECT", "--reject-with", "icmp-port-unreachable"],
        ]
        ok4 = self._append_rules(serial, "iptables", rules4, detail)
        jumped = self._ensure_jump(serial, "iptables", CHAIN4, detail)
        if ok4 and jumped:
            # 删除可能重复的旧跳转，只保留一条
            self._dedupe_jump(serial, "iptables", CHAIN4)

        ok6 = False
        try:
            self._run_quiet(serial, ["ip6tables", "-w", "-F", CHAIN6])
            self._run_quiet(serial, ["ip6tables", "-w", "-N", CHAIN6])
            rules6 = [
                ["-A", CHAIN6, "-o", "lo", "-j", "ACCEPT"],
                ["-A", CHAIN6, "-j", "REJECT"],
            ]
            ok6 = self._append_rules(serial, "ip6tables", rules6, detail)
            if ok6:
                self._ensure_jump(serial, "ip6tables", CHAIN6, detail)
                self._dedupe_jump(serial, "ip6tables", CHAIN6)
        except Exception as exc:  # noqa: BLE001
            detail.append(f"ip6tables 失败：{exc}")

        status = self.lock_status(serial)
        ok = bool(status.get("ipv4"))
        if not ok:
            detail.append("iptables 规则未生效")
        return {"ok": ok, "ipv6": bool(status.get("ipv6")), "detail": "；".join(detail) or "已生效",
                "chain": CHAIN4, "jump": bool(status.get("ipv4"))}

    def remove_lock(self, serial: str) -> None:
        for table, chain in (("iptables", CHAIN4), ("ip6tables", CHAIN6)):
            try:
                self._run_quiet(serial, [table, "-w", "-D", "OUTPUT", "-j", chain])
                self._run_quiet(serial, [table, "-w", "-F", chain])
                self._run_quiet(serial, [table, "-w", "-X", chain])
            except Exception:  # noqa: BLE001
                logger.debug("清理 %s/%s 失败", table, chain, exc_info=True)

    def lock_status(self, serial: str) -> dict[str, Any]:
        """读取实际规则，确认链真的挂在 OUTPUT 上（不是只建了链）。"""
        result: dict[str, Any] = {"ipv4": False, "ipv6": False, "detail": ""}
        try:
            out4 = self.adb.shell(serial, "iptables", "-w", "-S", "OUTPUT", timeout=15)
            result["ipv4"] = f"-j {CHAIN4}" in (out4 or "")
            if result["ipv4"]:
                chain = self.adb.shell(serial, "iptables", "-w", "-S", CHAIN4, timeout=15)
                result["ipv4_reject"] = "REJECT" in (chain or "")
                result["ipv4_rules"] = len([ln for ln in (chain or "").splitlines() if ln.startswith("-A")])
        except AdbError as exc:
            result["detail"] = str(exc)
        try:
            out6 = self.adb.shell(serial, "ip6tables", "-w", "-S", "OUTPUT", timeout=15)
            result["ipv6"] = f"-j {CHAIN6}" in (out6 or "")
        except AdbError:
            result["ipv6"] = False
        return result

    # ------------------------------------------------------------ 代理配置
    def apply_proxy(self, serial: str, port: int) -> None:
        """把系统代理指向 reverse 后的 loopback 端口。"""
        host = "127.0.0.1"
        self.adb.put_global(serial, "http_proxy", f"{host}:{int(port)}")
        self.adb.put_global(serial, "global_http_proxy_host", host)
        self.adb.put_global(serial, "global_http_proxy_port", str(int(port)))
        # 关掉私有 DNS / 强制门户探测，避免它们产生非代理流量（在锁定模式下本来也会被拒）
        self._run_quiet(serial, ["settings", "put", "global", "private_dns_mode", "off"])
        self._run_quiet(serial, ["settings", "put", "global", "captive_portal_mode", "0"])

    def clear_proxy(self, serial: str) -> None:
        self._run_quiet(serial, ["settings", "put", "global", "http_proxy", ":0"])

    # ------------------------------------------------------------ 数据面取证
    def verify_proxy_egress(self, serial: str, port: int, url: str,
                            timeout: int = 25) -> dict[str, Any]:
        """在设备内显式走代理访问出口端点，拿到设备视角的出口 IP。"""
        proxy = f"http://127.0.0.1:{int(port)}"
        attempts = (
            ["curl", "-sS", "--max-time", "10", "-x", proxy, url],
            ["curl", "-sS", "--max-time", "10", "--proxy", proxy, url],
            ["wget", "-q", "-O", "-", "-e", f"use_proxy=yes", "-e", f"http_proxy={proxy}", url],
        )
        last = ""
        for cmd in attempts:
            try:
                text = self.adb.shell(serial, *cmd, timeout=timeout)
            except AdbError as exc:
                last = str(exc)
                continue
            from app.geoip.echo import parse_ip

            found, _ver = parse_ip(text or "")
            if found:
                return {"ok": True, "ip": found, "method": " ".join(cmd[:2]), "detail": ""}
            if text and "not found" not in text.lower() and "inaccessible" not in text.lower():
                last = text.strip()[:200]
        return {"ok": False, "ip": "", "method": "", "detail": last or "设备内没有可用的 curl/wget"}

    def verify_direct_blocked(self, serial: str, hosts: tuple[str, ...] = ("8.8.8.8", "1.1.1.1"),
                              timeout: int = 20) -> dict[str, Any]:
        """不带代理直接访问，必须失败；成功即说明存在直连出口。"""
        reachable: list[str] = []
        errors: list[str] = []
        for host in hosts:
            try:
                out = self.adb.shell(serial, "ping", "-c", "1", "-W", "2", host, timeout=timeout)
            except AdbError as exc:
                errors.append(str(exc))
                continue
            # ping 成功会包含 "1 packets transmitted, 1 received" 或 "1 received"
            if re.search(r"1 (packets )?received", out or "") and "100% packet loss" not in (out or ""):
                reachable.append(host)
        dns_blocked = True
        dns_detail = ""
        try:
            out = self.adb.shell(serial, "ping", "-c", "1", "-W", "2", "example.com", timeout=timeout)
            if re.search(r"1 (packets )?received", out or "") and "100% packet loss" not in (out or ""):
                dns_blocked = False
                dns_detail = "域名可解析且可连通"
            elif "unknown host" in (out or "").lower() or "bad address" in (out or "").lower():
                dns_detail = "域名解析被阻断"
        except AdbError as exc:
            dns_detail = str(exc)
        return {
            "direct_blocked": not reachable,
            "reachable_hosts": reachable,
            "dns_blocked": dns_blocked,
            "detail": ("可直连：" + "、".join(reachable)) if reachable else (dns_detail or "直连不通"),
            "errors": errors,
        }

    # ------------------------------------------------------------ 内部
    def _append_rules(self, serial: str, table: str, rules: list[list[str]], detail: list[str]) -> bool:
        ok = True
        for rule in rules:
            out = self._run_quiet(serial, [table, "-w", *rule])
            if out is None:
                ok = False
                detail.append(f"{table} {' '.join(rule)} 失败")
        return ok

    def _ensure_jump(self, serial: str, table: str, chain: str, detail: list[str]) -> bool:
        check = self._run_quiet(serial, [table, "-w", "-C", "OUTPUT", "-j", chain], capture=True)
        if check is not None and check[0] == 0:
            return True
        added = self._run_quiet(serial, [table, "-w", "-I", "OUTPUT", "1", "-j", chain], capture=True)
        if added is None or added[0] != 0:
            detail.append(f"{table} 挂载 {chain} 失败：{(added[1] if added else '')[:120]}")
            return False
        return True

    def _dedupe_jump(self, serial: str, table: str, chain: str) -> None:
        try:
            out = self.adb.shell(serial, table, "-w", "-S", "OUTPUT", timeout=15)
        except AdbError:
            return
        count = sum(1 for line in (out or "").splitlines() if f"-j {chain}" in line)
        for _ in range(max(0, count - 1)):
            self._run_quiet(serial, [table, "-w", "-D", "OUTPUT", "-j", chain])

    def _run_quiet(self, serial: str, args: list[str], capture: bool = False):
        try:
            proc = self.adb._run([str(a) for a in args], serial=serial, timeout=20)  # noqa: SLF001
        except AdbError as exc:
            logger.debug("命令失败 %s: %s", args[0], exc)
            return None if not capture else (1, str(exc))
        if capture:
            return (proc.returncode, (proc.stdout or "") + (proc.stderr or ""))
        return "" if proc.returncode == 0 else None
