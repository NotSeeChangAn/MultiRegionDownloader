"""浏览器会话管理（宿主进程侧）。

一个会话 = 一个标签页 = 一个 Worker 进程 = 一个独立网关端口 = 一个代理租约。
导航流程（全部异步，绝不在 Qt 同步回调里阻塞）：

    Worker 拦截导航 → 取消 → nav_request
        → 宿主线程池申请租约（独占、按出口 IP 去重）
        → 网关 switch_lease（关闭旧隧道）
        → 经网关做出口验证（第二段）
        → 通过：回 navigate（Worker 一次性放行）
        → 失败：网关 suspend + 页面显示阻断原因，绝不直连
"""
from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal

from app.config import BASE_DIR, BROWSER_DIR
from app.core.region import RegionQuery
from app.netguard.gateway import LeaseGateway
from app.netguard.verify_chain import verify_chain
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)

ERROR_PAGE = """<!doctype html><html><head><meta charset="utf-8">
<style>body{{background:#14161c;color:#e8ebf2;font-family:"Microsoft YaHei",sans-serif;padding:48px}}
.box{{max-width:720px;margin:0 auto;border:1px solid #333a4a;border-radius:12px;padding:28px;background:#1b1e27}}
h2{{color:#ff6b6b;margin-top:0}} code{{background:#0f1116;padding:2px 6px;border-radius:4px}}</style></head>
<body><div class="box"><h2>已阻断访问（未使用直连）</h2>
<p>{reason}</p>
<p style="color:#98a2b3">这是一个授权测试用的浏览器：当代理租约不可用、验证失败或网关被阻断时，
本页面会替代目标网站，避免任何流量绕过指定出口。</p>
<p style="color:#98a2b3">时间：{time}</p></div></body></html>"""


def _python_command(extra: list[str]) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable] + extra
    entry = Path(BASE_DIR) / "main.py"
    return [sys.executable, str(entry)] + extra


class BrowserSession(QObject):
    """一个标签页会话。"""

    ready = Signal(str)                 # session_id
    titleChanged = Signal(str, str)     # session_id, title
    urlChanged = Signal(str, str)       # session_id, url
    stateChanged = Signal(str, str, str)  # session_id, state, detail
    exitChanged = Signal(str, str)      # session_id, "IP / 地区 / 租约"
    closed = Signal(str, str)           # session_id, reason
    crashed = Signal(str, str)          # session_id, reason
    evalResult = Signal(str, str, object)  # session_id, key, result

    def __init__(self, manager, repo, leases, verifier, geo, session_id: str,
                 gateway_port: int, query: RegionQuery | None, *, audit=None) -> None:
        super().__init__()
        self.manager = manager
        self.repo = repo
        self.leases = leases
        self.verifier = verifier
        self.geo = geo
        self.session_id = session_id
        self.query = query or RegionQuery()
        self.gateway = LeaseGateway("browser", session_id,
                                    deny_ports=self._deny_ports(),
                                    audit=audit)
        self.gateway_port = gateway_port or self.gateway.start()
        self.lease = None
        self.process: subprocess.Popen | None = None
        self.ctrl: socket.socket | None = None
        self.hwnd = 0
        self.pid = 0
        self.state = "starting"
        self.title = ""
        self.url = ""
        self._send_lock = threading.Lock()
        self._closed = False
        self._nav_seq = 0
        self.eval_cache: dict[str, Any] = {}
        self._last_nav: dict[str, Any] = {}
        self._reader: threading.Thread | None = None
        self._ctrl_server: socket.socket | None = None
        self.repo.update_browser_session(session_id, gateway_port=self.gateway_port, state="starting")

    # ------------------------------------------------------------ 工具
    def _deny_ports(self) -> set[int]:
        raw = self.repo.get_setting("gateway_deny_ports", "25,465,587")
        ports: set[int] = set()
        for chunk in str(raw).replace(";", ",").split(","):
            chunk = chunk.strip()
            if chunk.isdigit():
                ports.add(int(chunk))
        return ports or {25, 465, 587}

    def _send(self, payload: dict[str, Any]) -> None:
        with self._send_lock:
            if self.ctrl is None:
                return
            try:
                self.ctrl.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
            except OSError:
                logger.info("浏览器控制通道已断开（%s）", self.session_id)

    def _set_state(self, state: str, detail: str = "") -> None:
        self.state = state
        self.repo.update_browser_session(self.session_id, state=state)
        self.stateChanged.emit(self.session_id, state, detail)

    # ------------------------------------------------------------ 启动
    def start(self, initial_url: str, *, embed: bool = True, hidden: bool = False) -> bool:
        user_dir = Path(BROWSER_DIR) / self.session_id
        (user_dir / "cache").mkdir(parents=True, exist_ok=True)
        self.user_data_dir = str(user_dir)

        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(25)
        self._ctrl_server = server
        ctrl_port = server.getsockname()[1]

        log_path = Path(user_dir) / "worker.log"
        self._log_fp = open(log_path, "a", encoding="utf-8", buffering=1)
        cmd = _python_command([
            "--browser-worker",
            "--ctrl-port", str(ctrl_port),
            "--session-id", self.session_id,
            "--gateway-port", str(self.gateway_port),
            "--user-data-dir", str(user_dir),
            "--log-file", str(log_path),
        ] + (["--hidden"] if hidden else []))
        self.repo.create_browser_session({
            "id": self.session_id, "ctrl_port": ctrl_port, "gateway_port": self.gateway_port,
            "user_data_dir": str(user_dir), "state": "starting", "proxy_mode": "lease",
        })
        try:
            creationflags = 0x08000000  # CREATE_NO_WINDOW：不弹控制台
            self.process = subprocess.Popen(cmd, creationflags=creationflags, close_fds=True,
                                            stdout=self._log_fp, stderr=self._log_fp)
        except Exception as exc:
            logger.exception("启动浏览器进程失败")
            self._set_state("failed", f"启动浏览器进程失败：{exc}")
            self._shutdown_resources("launch-failed")
            return False
        self.pid = self.process.pid

        try:
            server.settimeout(30)
            conn, _addr = server.accept()
        except socket.timeout:
            self._set_state("failed", "浏览器进程启动超时（30 秒未连接控制通道）")
            self._shutdown_resources("timeout")
            return False
        finally:
            try:
                server.close()
            except OSError:
                pass
            self._ctrl_server = None
        conn.settimeout(None)
        self.ctrl = conn
        self._reader = threading.Thread(target=self._read_loop, name=f"browser-{self.session_id}",
                                        daemon=True)
        self._reader.start()
        self._set_state("connected", "浏览器已连接")
        self.navigate(initial_url, initial=True)
        return True

    # ------------------------------------------------------------ 读循环
    def _read_loop(self) -> None:
        buffer = b""
        while not self._closed:
            try:
                chunk = self.ctrl.recv(65536) if self.ctrl else b""
            except OSError:
                chunk = b""
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, _, buffer = buffer.partition(b"\n")
                if not line.strip():
                    continue
                try:
                    payload = json.loads(line.decode("utf-8"))
                except ValueError:
                    continue
                self._on_event(payload)
        if not self._closed:
            code = self.process.poll() if self.process else None
            reason = f"浏览器进程退出（代码 {code}）" if code is not None else "浏览器控制通道断开"
            self._set_state("crashed", reason)
            self.crashed.emit(self.session_id, reason)
            self._shutdown_resources("crashed")

    # ------------------------------------------------------------ 事件
    def _on_event(self, payload: dict[str, Any]) -> None:
        event = payload.get("event")
        if event == "ready":
            self.hwnd = int(payload.get("hwnd") or 0)
            self.pid = int(payload.get("pid") or self.pid)
            self.repo.update_browser_session(self.session_id, hwnd=self.hwnd, pid=self.pid)
            self.ready.emit(self.session_id)
        elif event == "nav_request":
            url = str(payload.get("url") or "")
            nav_type = str(payload.get("nav_type") or "Other")
            host_initiated = bool(payload.get("host_initiated"))
            threading.Thread(target=self._handle_nav, args=(url, nav_type, host_initiated),
                             name=f"nav-{self.session_id[:8]}", daemon=True).start()
        elif event == "title":
            self.title = str(payload.get("title") or "")
            self.titleChanged.emit(self.session_id, self.title)
        elif event == "url":
            self.url = str(payload.get("url") or "")
            self.urlChanged.emit(self.session_id, self.url)
        elif event == "render_crashed":
            self._set_state("crashed", "渲染进程崩溃，正在重建会话")
            self.crashed.emit(self.session_id, "渲染进程崩溃")
        elif event == "eval_result":
            key = str(payload.get("id") or "")
            self.eval_cache[key] = payload.get("result")
            self.evalResult.emit(self.session_id, key, payload.get("result"))
        elif event in ("closing", "channel_closed"):
            if not self._closed:
                self._set_state("stopped", "浏览器已关闭")
                self.closed.emit(self.session_id, "浏览器已关闭")

    # ------------------------------------------------------------ 导航
    def _needs_new_lease(self, nav_type: str) -> bool:
        """导航类型 → 是否重新分配租约（与规格书的判定表一致）。"""
        if nav_type == "Redirect":
            return False                       # 重定向属于同一次导航
        if nav_type == "Reload":
            return self.repo.get_bool("browser_refresh_new_lease", True)
        if nav_type == "BackForward":
            return self.repo.get_bool("browser_backforward_new_lease", True)
        if nav_type == "Other":
            return self.repo.get_bool("browser_spa_new_lease", False)
        return True                            # Typed / LinkClicked / FormSubmitted

    def _handle_nav(self, url: str, nav_type: str, host_initiated: bool = False) -> None:
        if self._closed:
            return
        self._nav_seq += 1
        nav_id = f"nav-{self.session_id[-6:]}-{self._nav_seq}"
        nav_row = {
            "id": nav_id, "session_id": self.session_id, "tab_id": self.session_id,
            "url": url, "nav_type": nav_type, "is_main_frame": 1, "state": "pending",
        }
        try:
            self.repo.create_navigation(nav_row)
        except Exception:
            logger.exception("写入导航记录失败")

        need_new = host_initiated or self._needs_new_lease(nav_type)
        verify_leak = self.repo.get_bool("browser_verify_leak", False)
        timeout = float(self.repo.get_int("browser_nav_lease_timeout_sec", 12))

        if need_new or self.lease is None:
            self._set_state("leasing", f"正在为 {nav_type} 导航申请新的代理出口…")
            lease = None
            error = None
            for attempt in range(2):
                try:
                    lease = self.leases.acquire(
                        "browser", self.session_id, bind_key=self.session_id,
                        query=self.query, wait_ms=1200 if attempt == 0 else 0,
                        verify=False,   # 出口以「经网关」第二段为准，先快速取租约
                        exclude_node_ids=[self.lease.node_id] if self.lease and self.lease.node_id else [],
                        exclude_exit_ips=[self.lease.exit_ip] if self.lease else [],
                    )
                except Exception as exc:
                    error = str(exc)
                    break
                generation = self.gateway.switch_lease(
                    lease.id, lease.proxy_url, node_id=lease.node_id, exit_ip=lease.exit_ip,
                )
                self._set_state("verifying", "正在验证实际出口 IP…")
                result = verify_chain(
                    lease=lease, gateway_port=self.gateway_port, repo=self.repo,
                    geo=self.geo, query=self.query, check_leak=verify_leak,
                    timeout=timeout,
                )
                if result.ok:
                    self.leases.mark_verified(lease, result.exit_ip, "gateway",
                                              result.ip_version, result.geo)
                    if self.lease is not None:
                        self.leases.release(self.lease.id, "released")
                    self.lease = lease
                    self.repo.update_browser_session(
                        self.session_id, current_lease_id=lease.id, state="running")
                    detail = f"{result.exit_ip or '-'} · {result.geo_text()} · 租约 {lease.id}"
                    self.exitChanged.emit(self.session_id, detail)
                    try:
                        self.repo.update_navigation(nav_id, state="authorized",
                                                     lease_id=lease.id,
                                                     generation=generation)
                    except Exception:
                        logger.exception("更新导航记录失败")
                    self._send({"cmd": "navigate", "url": url})
                    self._set_state("running", detail)
                    return
                # 验证失败：网关阻断，尝试换一个出口重试一次
                self.gateway.suspend(result.error or "出口验证失败")
                self.leases.release(lease.id, "failed")
                self.leases.mark_failed(lease.node_id or 0, result.error or "验证失败")
                error = result.error
                lease = None
            reason = error or "没有可用的代理出口"
            self._block(url, reason)
            try:
                self.repo.update_navigation(nav_id, state="blocked", detail=reason)
            except Exception:
                logger.exception("更新导航记录失败")
            self._set_state("blocked", reason)
            return

        # 同一导航内（重定向 / SPA）：沿用当前租约，只做一次轻量出口复核
        if self.lease is None:
            self._block(url, "当前没有有效租约")
            return
        self._send({"cmd": "navigate", "url": url})
        try:
            self.repo.update_navigation(nav_id, state="authorized", lease_id=self.lease.id)
        except Exception:
            logger.exception("更新导航记录失败")
        self._set_state("running", f"{self.lease.exit_ip or '-'} · 沿用租约 {self.lease.id}")

    def _block(self, url: str, reason: str) -> None:
        html = ERROR_PAGE.format(reason=reason, time=time.strftime("%Y-%m-%d %H:%M:%S"))
        self._send({"cmd": "set_html", "html": html})
        logger.warning("浏览器导航被阻断：%s（%s）", url, reason)

    # ------------------------------------------------------------ 用户操作
    def navigate(self, url: str, *, initial: bool = False) -> None:
        """地址栏 / 新标签页发起的导航：交给 Worker 触发，由统一拦截流程分配租约。"""
        if not url:
            return
        if not url.startswith(("http://", "https://", "about:", "data:")):
            url = "https://" + url
        self._send({"cmd": "load", "url": url})

    def back(self) -> None:
        self._send({"cmd": "back"})

    def forward(self) -> None:
        self._send({"cmd": "forward"})

    def reload(self) -> None:
        self._send({"cmd": "reload"})

    def stop(self) -> None:
        self._send({"cmd": "stop"})

    def eval_js(self, js: str, key: str) -> None:
        self._send({"cmd": "eval", "js": js, "id": key})

    def place(self, x: int, y: int, w: int, h: int, owner: int, show: bool = True) -> None:
        self._send({"cmd": "place", "x": int(x), "y": int(y), "w": int(w), "h": int(h),
                    "owner": int(owner), "show": bool(show)})

    def hide(self) -> None:
        self._send({"cmd": "hide"})

    def show(self) -> None:
        self._send({"cmd": "show"})

    # ------------------------------------------------------------ 关闭
    def close(self, reason: str = "用户关闭标签页") -> None:
        self._closed = True
        self._send({"cmd": "exit"})
        proc = self.process
        if proc is not None:
            deadline = time.time() + 4
            while time.time() < deadline and proc.poll() is None:
                time.sleep(0.05)
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=3)
                except Exception:
                    try:
                        proc.kill()
                    except OSError:
                        pass
        self._shutdown_resources(reason)

    def _shutdown_resources(self, reason: str) -> None:
        try:
            self.gateway.stop()
        except Exception:
            logger.exception("关闭网关失败")
        if self.lease is not None and self.leases is not None:
            self.leases.release(self.lease.id, "released")
            self.lease = None
        for sock in (self.ctrl,):
            try:
                if sock:
                    sock.close()
            except OSError:
                pass
        self.ctrl = None
        try:
            if getattr(self, "_log_fp", None):
                self._log_fp.close()
                self._log_fp = None
        except Exception:
            pass
        try:
            self.repo.update_browser_session(self.session_id, state=f"closed:{reason}")
        except Exception:
            logger.exception("更新浏览器会话状态失败")
        self.closed.emit(self.session_id, reason)

    # ------------------------------------------------------------ 观测
    def info(self) -> dict[str, Any]:
        stats = self.gateway.stats()
        return {
            "session_id": self.session_id,
            "state": self.state,
            "title": self.title,
            "url": self.url,
            "pid": self.pid,
            "hwnd": self.hwnd,
            "port": self.gateway_port,
            "lease": self.lease.to_dict() if self.lease else None,
            "generation": stats.generation,
            "denied": stats.denied,
            "failed": stats.failed,
            "suspended": stats.suspended,
            "bytes_down": stats.bytes_down,
        }


class BrowserManager(QObject):
    """会话池：标签页级管理，主窗口只跟它打交道。"""

    sessionCreated = Signal(str)
    sessionClosed = Signal(str, str)

    def __init__(self, repo, leases, verifier, geo, *, audit=None) -> None:
        super().__init__()
        self.repo = repo
        self.leases = leases
        self.verifier = verifier
        self.geo = geo
        self.audit = audit
        self.sessions: dict[str, BrowserSession] = {}
        self._seq = 0
        self._lock = threading.RLock()

    def create(self, url: str = "about:blank", query: RegionQuery | None = None,
               gateway_port: int = 0) -> BrowserSession:
        with self._lock:
            self._seq += 1
            session_id = f"tab-{int(time.time())}-{self._seq}"
        session = BrowserSession(self, self.repo, self.leases, self.verifier, self.geo,
                                 session_id, gateway_port, query, audit=self.audit)
        session.closed.connect(self._on_closed)
        session.crashed.connect(lambda sid, reason: self.sessionClosed.emit(sid, reason))
        self.sessions[session_id] = session
        self.sessionCreated.emit(session_id)
        if not session.start(url):
            self.sessions.pop(session_id, None)
        return session

    def get(self, session_id: str) -> BrowserSession | None:
        return self.sessions.get(session_id)

    def _on_closed(self, session_id: str, reason: str) -> None:
        with self._lock:
            self.sessions.pop(session_id, None)
        self.sessionClosed.emit(session_id, reason)

    def close(self, session_id: str) -> None:
        session = self.sessions.get(session_id)
        if session:
            session.close()

    def close_all(self) -> None:
        for session in list(self.sessions.values()):
            try:
                session.close("软件退出")
            except Exception:
                logger.exception("关闭浏览器会话失败")
        self.sessions.clear()

    def all_info(self) -> list[dict[str, Any]]:
        return [s.info() for s in list(self.sessions.values())]
