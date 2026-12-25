"""NetGuard：统一的网络策略与泄漏体检。

定位：把"这条流量到底从哪个出口出去、有没有绕过、DNS/IPv6/请求头是否泄漏"
这类问题收敛到一处判断，下载、浏览器、Android 设备共用同一套结论格式。

重要边界：
- 能验证的（代理配置、实际出口 IP、请求头泄漏）就给证据。
- 只能评估不能保证的（DNS、IPv6）明确标 warning/unknown，绝不写成"安全通过"。
- Android 的"系统 HTTP 代理"不等于全设备流量代理，必须结合设备内取证结论。
"""
from __future__ import annotations

import json
import logging
import socket
import time
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

LEVEL_SAFE = "safe"
LEVEL_WARNING = "warning"
LEVEL_BLOCKED = "blocked"
LEVEL_UNKNOWN = "unknown"

LEVEL_TEXT = {
    LEVEL_SAFE: "通过",
    LEVEL_WARNING: "有风险",
    LEVEL_BLOCKED: "阻断",
    LEVEL_UNKNOWN: "无法确认",
}


@dataclass
class Finding:
    key: str
    title: str
    level: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.title, "level": self.level, "detail": self.detail}


@dataclass
class Verdict:
    scope: str
    level: str = LEVEL_UNKNOWN
    findings: list[Finding] = field(default_factory=list)
    exit_ip: str = ""
    checked_at: str = ""

    def add(self, key: str, title: str, level: str, detail: str = "") -> None:
        self.findings.append(Finding(key, title, level, detail))

    def finalize(self) -> "Verdict":
        levels = {f.level for f in self.findings}
        if LEVEL_BLOCKED in levels:
            self.level = LEVEL_BLOCKED
        elif LEVEL_WARNING in levels:
            self.level = LEVEL_WARNING
        elif levels == {LEVEL_SAFE}:
            self.level = LEVEL_SAFE
        else:
            self.level = LEVEL_UNKNOWN
        self.checked_at = time.strftime("%Y-%m-%d %H:%M:%S")
        return self

    @property
    def level_text(self) -> str:
        return LEVEL_TEXT.get(self.level, self.level)

    def summary(self) -> str:
        lines = [f"[{self.level_text}] {self.scope}"]
        for f in self.findings:
            lines.append(f"· {f.title}：{LEVEL_TEXT.get(f.level, f.level)}" + (f" — {f.detail}" if f.detail else ""))
        if self.exit_ip:
            lines.append(f"出口 IP：{self.exit_ip}")
        return "\n".join(lines)


class NetGuard:
    def __init__(self, repo, verifier=None, audit=None) -> None:
        self.repo = repo
        self.verifier = verifier
        self.audit = audit

    # ------------------------------------------------------------ 代理链路
    def assess_proxy(self, proxy_url: str, exit_ip: str = "", node_id: int | None = None,
                     timeout: float = 8.0, deep: bool = True) -> Verdict:
        """对一条代理链路做 DNS / IPv6 / 请求头 / 实际出口的体检。"""
        from app.geoip import echo

        verdict = Verdict(scope=f"代理链路 {_mask(proxy_url)}")
        verdict.exit_ip = exit_ip
        if not proxy_url:
            verdict.add("proxy", "代理配置", LEVEL_BLOCKED, "没有可用代理，禁止直连")
            return verdict.finalize()

        # 1) 实际出口 IP（真正发请求，不看配置）
        ip = ""
        try:
            result = echo.probe_exit_ip(proxy_url, endpoints=echo.build_endpoints(
                self.repo.get_setting("echo_endpoints", "") or None), timeout=timeout)
            if isinstance(result, dict):
                ip = result.get("ip") or ""
                if ip:
                    verdict.add("exit", "实际出口 IP", LEVEL_SAFE, ip)
                else:
                    verdict.add("exit", "实际出口 IP", LEVEL_UNKNOWN,
                                result.get("error") or "未取得出口 IP")
            else:
                verdict.add("exit", "实际出口 IP", LEVEL_UNKNOWN, "探测返回格式异常")
        except Exception as exc:  # noqa: BLE001
            verdict.add("exit", "实际出口 IP", LEVEL_UNKNOWN, f"检测失败：{exc}")
        if ip and exit_ip and ip != exit_ip:
            verdict.add("exit_mismatch", "出口与租约不一致", LEVEL_WARNING,
                        f"实测 {ip}，租约记录 {exit_ip}（可能节点漂移或共享出口）")

        # 2) 请求头泄漏
        if deep:
            try:
                leaks, failures = echo.check_leak_headers_detail(
                    proxy_url, endpoints=echo.build_leak_endpoints(
                        self.repo.get_setting("leak_check_endpoints", "") or None))
                if leaks:
                    verdict.add("headers", "请求头泄漏", LEVEL_WARNING, "、".join(leaks))
                elif failures:
                    verdict.add("headers", "请求头泄漏", LEVEL_UNKNOWN,
                                "检测端点不可用：" + "；".join(failures)[:160])
                else:
                    verdict.add("headers", "请求头泄漏", LEVEL_SAFE, "未发现本机地址类请求头")
            except Exception as exc:  # noqa: BLE001
                verdict.add("headers", "请求头泄漏", LEVEL_UNKNOWN, str(exc))

        # 3) DNS 解析位置（结构判断，不做虚假保证）
        scheme = proxy_url.split("://", 1)[0].lower()
        if scheme.startswith("socks"):
            verdict.add("dns", "DNS 解析位置", LEVEL_SAFE,
                        "SOCKS5 远程解析域名（socks5h 语义），本机不发起 DNS")
        elif scheme in ("http", "https"):
            verdict.add("dns", "DNS 解析位置", LEVEL_WARNING,
                        "HTTP 代理使用 CONNECT/绝对 URI 转发域名，由上游解析；"
                        "浏览器自身预解析可能在本机发起 DNS，已默认关闭预取")
        else:
            verdict.add("dns", "DNS 解析位置", LEVEL_UNKNOWN, f"未知代理协议：{scheme}")

        # 4) IPv6 能力（存在直连能力本身不是泄漏，但必须提示）
        v6 = self.ipv6_reachable()
        if v6.get("ok"):
            verdict.add("ipv6", "IPv6 直连能力", LEVEL_WARNING,
                        "本机存在可用的 IPv6 出口；代理为 IPv4 时，未强制代理的流量可能走 IPv6 直连")
        else:
            verdict.add("ipv6", "IPv6 直连能力", LEVEL_SAFE, v6.get("detail", "未检测到 IPv6 直连"))
        return verdict.finalize()

    def ipv6_reachable(self, host: str = "ipv6.google.com", port: int = 443,
                       timeout: float = 3.0) -> dict[str, Any]:
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET6, socket.SOCK_STREAM)
        except OSError as exc:
            return {"ok": False, "detail": f"无 IPv6 DNS 记录：{exc}"}
        for family, socktype, proto, _canon, addr in infos[:2]:
            sock = socket.socket(family, socktype, proto)
            sock.settimeout(timeout)
            try:
                sock.connect(addr)
                return {"ok": True, "detail": f"可连接 {addr[0]}"}
            except OSError:
                continue
            finally:
                sock.close()
        return {"ok": False, "detail": "IPv6 地址不可达"}

    # ------------------------------------------------------------ Android
    def assess_android(self, device: dict[str, Any], probe: dict[str, Any] | None = None) -> Verdict:
        """Android 设备网络结论：严格区分"系统代理已配置"与"数据面确实走代理"。"""
        verdict = Verdict(scope=f"Android 设备 {device.get('name', device.get('id', '?'))}")
        mode = device.get("proxy_mode") or self.repo.get_setting("device_proxy_mode", "http_proxy")
        verdict.add("mode", "代理模式" if not device.get("net_mode") else "网络模式",
                    LEVEL_SAFE if device.get("net_mode") == "netlock" else LEVEL_WARNING,
                    "设备内 OUTPUT 白名单（非代理流量拒绝）" if device.get("net_mode") == "netlock"
                    else f"仅系统 HTTP 代理（部分 App/协议可绕过）；模式：{device.get('net_mode') or mode}")
        if not device.get("http_proxy_url"):
            verdict.add("proxy", "代理配置", LEVEL_BLOCKED, "设备未绑定代理")
        else:
            verdict.add("proxy", "代理配置", LEVEL_SAFE, str(device["http_proxy_url"]))
        probe = probe or {}
        if not probe:
            raw = device.get("last_probe_json")
            if raw:
                try:
                    probe = json.loads(raw)
                except (TypeError, ValueError):
                    probe = {}
        if not probe:
            verdict.add("dataplane", "设备数据面出口", LEVEL_UNKNOWN, "尚未做设备内取证")
        elif probe.get("verdict") == "ok":
            verdict.add("dataplane", "设备数据面出口", LEVEL_SAFE, probe.get("verdict_text", ""))
        elif probe.get("verdict") in ("leak", "mismatch"):
            verdict.add("dataplane", "设备数据面出口", LEVEL_BLOCKED, probe.get("verdict_text", ""))
        else:
            verdict.add("dataplane", "设备数据面出口", LEVEL_UNKNOWN,
                        probe.get("error") or probe.get("verdict_text") or "无法确认")
        if device.get("net_mode") == "netlock" and int(device.get("net_locked") or 0):
            verdict.add("coverage", "全设备流量覆盖", LEVEL_SAFE,
                        "设备内 OUTPUT 白名单生效：HTTP(S) 经 EXE 网关代理；"
                        "不遵循代理的 TCP/UDP/DNS/IPv6 流量被拒绝（不做透明转发，也不直连）")
        else:
            verdict.add("coverage", "全设备流量覆盖", LEVEL_WARNING,
                        "仅有系统 HTTP 代理：UDP、QUIC、DNS、IPv6 或不遵循代理的 App 可能绕过；"
                        "如需保证，请启用 netlock 模式（需可 root 的 Google APIs 镜像）")
        return verdict.finalize()

    # ------------------------------------------------------------ 下载 / 浏览器
    def assess_download(self, task: dict[str, Any], lease: dict[str, Any] | None = None) -> Verdict:
        verdict = Verdict(scope=f"下载任务 #{task.get('id', '?')}")
        lease = lease or {}
        if not lease:
            verdict.add("lease", "代理租约", LEVEL_BLOCKED, "任务没有代理租约，禁止下载")
        elif lease.get("state") != "active":
            verdict.add("lease", "代理租约", LEVEL_BLOCKED, f"租约状态：{lease.get('state')}")
        else:
            verdict.add("lease", "代理租约", LEVEL_SAFE, f"{lease.get('node_id')} / {lease.get('exit_ip') or '未验证'}")
        if task.get("verify_error"):
            verdict.add("verify", "任务验证", LEVEL_BLOCKED, str(task["verify_error"]))
        return verdict.finalize()

    def record(self, verdict: Verdict, owner_type: str, owner_id: str) -> None:
        if not self.audit:
            return
        try:
            self.audit({"ts": verdict.checked_at or time.strftime("%Y-%m-%d %H:%M:%S"),
                        "owner_type": owner_type, "owner_id": str(owner_id),
                        "host": "", "port": None, "node_id": None, "lease_id": None,
                        "generation": None, "allowed": 1 if verdict.level == LEVEL_SAFE else 0,
                        "reason": f"netguard:{verdict.level}:" + ";".join(f.key for f in verdict.findings),
                        "bytes_up": 0, "bytes_down": 0, "duration_ms": 0})
        except Exception:  # noqa: BLE001
            logger.debug("写入 NetGuard 审计失败", exc_info=True)


def _mask(url: str) -> str:
    if "@" in url:
        scheme, rest = url.split("://", 1) if "://" in url else ("", url)
        creds, host = rest.split("@", 1)
        user = creds.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}" if scheme else f"{user}:***@{host}"
    return url
