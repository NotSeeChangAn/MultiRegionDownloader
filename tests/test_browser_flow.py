"""浏览器真实链路测试：Chromium 进程 → 本地网关 → 上游代理 → 本机目标站。

验证：
- 浏览器真的能加载页面（不是假界面）
- 每次顶层导航都会申请新租约（LinkClicked / 地址栏）
- 网关切换后旧隧道被关闭（generation 递增）
- 验证失败时页面被阻断为错误页，不会直连

全程只访问 127.0.0.1，不碰外网。
运行： .\.venv\Scripts\python.exe tests\test_browser_flow.py
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.browser import session as browser_session  # noqa: E402
from app.core.region import RegionQuery  # noqa: E402
from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402
from tests.test_netguard_gateway import _UpstreamServer, _UpstreamHandler  # noqa: E402
import http.server  # noqa: E402

HITS: list[str] = []


class _RecTarget(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        HITS.append(self.path)
        body = f"hello-from-target{self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class _RecServer(http.server.socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


class FakeLease:
    _seq = 0

    def __init__(self):
        FakeLease._seq += 1
        self.id = f"lease-fake-{FakeLease._seq}"
        self.node_id = 100 + FakeLease._seq
        self.exit_ip = f"10.9.0.{FakeLease._seq}"
        self.proxy_url = ""
        self.state = "active"

    def to_dict(self):
        return {"id": self.id, "exit_ip": self.exit_ip, "node_id": self.node_id}


class FakeLeases:
    def __init__(self):
        self.acquired: list[FakeLease] = []
        self.released: list[str] = []

    def acquire(self, *args, **kwargs):
        lease = FakeLease()
        self.acquired.append(lease)
        return lease

    def release(self, lease_id, state="released"):
        self.released.append(lease_id)

    def mark_verified(self, *args, **kwargs):
        pass

    def mark_failed(self, *args, **kwargs):
        pass


class FakeGeo:
    def lookup(self, ip):
        from app.geoip.model import GeoInfo

        return GeoInfo(ip=ip, country="中国", province="安徽省", city="阜阳市",
                       district=None, precision="city", source="fake")


def wait_for(app, predicate, timeout=45.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        app.processEvents()
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])

    target = _RecServer(("127.0.0.1", 0), _RecTarget)
    t_port = target.server_address[1]
    threading.Thread(target=target.serve_forever, daemon=True).start()
    upstream = _UpstreamServer(("127.0.0.1", 0), _UpstreamHandler)
    u_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()

    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="browser-test-"))
    db = Database(tmp / "app.db")
    repo = Repository(db)
    repo.set_setting("browser_nav_lease_timeout_sec", "8")
    leases = FakeLeases()

    # 用本地假上游替身：租约的 proxy_url 直接指向它；出口验证打桩（真实场景走 verify_chain）
    class LocalLeases(FakeLeases):
        def acquire(self, *args, **kwargs):
            lease = FakeLease()
            lease.proxy_url = f"http://127.0.0.1:{u_port}"
            self.acquired.append(lease)
            return lease

    leases = LocalLeases()

    class Result:
        ok = True
        exit_ip = "203.0.113.7"
        ip_version = 4
        geo = FakeGeo().lookup("203.0.113.7")
        error = None
        leak_headers: list[str] = []

        def geo_text(self):
            return self.geo.text()

    browser_session.verify_chain = lambda **kwargs: Result()

    session = browser_session.BrowserSession(
        None, repo, leases, None, FakeGeo(), "tab-test", 0, RegionQuery(),
    )
    events: list[tuple[str, str]] = []
    session.stateChanged.connect(lambda sid, state, detail: events.append((state, detail)))

    url1 = f"http://127.0.0.1:{t_port}/page1"
    started = session.start(url1, embed=False, hidden=True)
    check("浏览器进程启动", started, session.state)
    ok = wait_for(app, lambda: any(s == "running" for s, _ in events), timeout=60)
    check("首次导航拿到租约并进入 running", ok, str(events[-3:]))
    check("首次导航申请了租约", len(leases.acquired) == 1, str(len(leases.acquired)))
    check("页面 URL 命中 page1", "page1" in session.url, session.url)

    gen_before = session.gateway.stats().generation
    session.navigate(f"http://127.0.0.1:{t_port}/page2")
    ok2 = wait_for(app, lambda: "page2" in session.url, timeout=45)
    check("第二次导航加载 page2", ok2, session.url)
    check("第二次导航申请了新租约", len(leases.acquired) >= 2, str(len(leases.acquired)))
    check("网关 generation 递增（旧隧道被切换）",
          session.gateway.stats().generation > gen_before,
          f"{gen_before} → {session.gateway.stats().generation}")
    check("两次租约出口不同", leases.acquired[-1].exit_ip != leases.acquired[0].exit_ip,
          f"{leases.acquired[0].exit_ip} vs {leases.acquired[-1].exit_ip}")

    print("== 验证失败 → 阻断 ==")
    class BadResult:
        ok = False
        exit_ip = None
        ip_version = None
        geo = None
        error = "模拟两段出口不一致"
        leak_headers: list[str] = []

        def geo_text(self):
            return "未知"

    blocked_events: list[tuple[str, str]] = []
    session.stateChanged.connect(lambda sid, state, detail: blocked_events.append((state, detail)))
    browser_session.verify_chain = lambda **kwargs: BadResult()
    session.navigate(f"http://127.0.0.1:{t_port}/page3")
    ok3 = wait_for(app, lambda: any(s == "blocked" for s, _ in blocked_events), timeout=45)
    check("验证失败时进入 blocked", ok3, str(blocked_events[-2:]))
    check("网关处于阻断状态", session.gateway.suspended is not None,
          str(session.gateway.suspended))
    session.eval_js("document.body.innerText", "blocked-text")
    wait_for(app, lambda: session.eval_cache.get("blocked-text") is not None, timeout=10)
    check("page1 / page2 确实被真实访问过",
          "/page1" in HITS and "/page2" in HITS, str(HITS))
    check("阻断后目标站没有收到被阻断的请求", "/page3" not in HITS, str(HITS[-4:]))

    session.close("测试结束")
    check("关闭后释放租约", len(leases.released) >= 1, str(leases.released))
    target.shutdown()
    upstream.shutdown()
    db.close()

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
