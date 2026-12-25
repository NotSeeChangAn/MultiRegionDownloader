"""下载任务接入租约的端到端测试（本机文件服务器 + 本机上游代理，不访问外网）。

验证：
- 任务通过租约的代理出口真实下载并校验大小
- 任务记录 proxy_lease_id，结束后租约被释放
- 节点不可用时任务不会静默直连，而是暂停/失败并给出原因

运行： .\.venv\Scripts\python.exe tests\test_download_lease.py
"""
from __future__ import annotations

import hashlib
import http.server
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402
from app.downloader.manager import DownloadManager  # noqa: E402
from app.netguard.lease import LeaseManager  # noqa: E402
from app.proxy.model import ProxyNode  # noqa: E402
from tests.test_netguard_gateway import _UpstreamServer, _UpstreamHandler  # noqa: E402

FAILS: list[str] = []
PAYLOAD = bytes(range(256)) * 800   # 204800 字节


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


class _FileHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    hits = 0

    def do_GET(self):  # noqa: N802
        type(self).hits += 1
        if self.path.startswith("/file.bin"):
            body = PAYLOAD
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Accept-Ranges", "none")
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b"not found"
            self.send_response(404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass


class _FileServer(http.server.socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class FakeGeo:
    def lookup(self, ip):
        from app.geoip.model import GeoInfo

        return GeoInfo(ip=ip, country="中国", province="安徽省", city="阜阳市",
                       precision="city", source="fake")


class FakeVerifier:
    def __init__(self):
        self.fail = False

    def verify_node(self, node, query=None, timeout=None, check_leak=None):
        from app.core.verify import Verification

        if self.fail:
            return Verification(False, error="模拟节点不可用")
        return Verification(True, exit_ip="10.5.5.5", latency_ms=5,
                            geo=FakeGeo().lookup("10.5.5.5"), ip_version=4,
                            direct_baseline=True, leak_checked=True)

    def verify_for_task(self, task, node):
        return self.verify_node(node)


def add_node(repo, port: int) -> int:
    node = ProxyNode(name="本地上游代理", host="127.0.0.1", port=port, protocol="http")
    node.status = "available"
    node.exit_ip = "10.5.5.5"
    node.geo_country = "中国"
    node.geo_province = "安徽省"
    node.geo_city = "阜阳市"
    node.geo_precision = "city"
    return repo.add_node(node)


def wait_state(repo, task_id: int, states: tuple[str, ...], timeout: float = 60) -> str:
    end = time.time() + timeout
    while time.time() < end:
        task = repo.get_task(task_id) or {}
        if task.get("state") in states:
            return task["state"]
        time.sleep(0.2)
    return (repo.get_task(task_id) or {}).get("state", "?")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="dl-lease-"))
    db = Database(tmp / "app.db")
    repo = Repository(db)
    repo.set_setting("allow_private_targets", True)
    repo.set_setting("auto_resume_on_start", False)
    repo.set_setting("max_concurrent_tasks", 2)

    files = _FileServer(("127.0.0.1", 0), _FileHandler)
    f_port = files.server_address[1]
    threading.Thread(target=files.serve_forever, daemon=True).start()
    upstream = _UpstreamServer(("127.0.0.1", 0), _UpstreamHandler)
    u_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()

    verifier = FakeVerifier()
    leases = LeaseManager(repo, verifier)
    node_id = add_node(repo, u_port)
    manager = DownloadManager(repo, verifier, leases=leases)

    print("== 1. 通过租约真实下载 ==")
    task_id = repo.create_task({
        "url": f"http://127.0.0.1:{f_port}/file.bin",
        "filename": "file.bin",
        "save_dir": str(tmp / "out"),
        "proxy_node_id": node_id,
        "threads": 1,
    })
    manager.start_task(task_id)
    state = wait_state(repo, task_id, ("completed", "failed", "paused", "cancelled"))
    task = repo.get_task(task_id) or {}
    check("任务完成", state == "completed", f"state={state} error={task.get('error')}")
    target = Path(tmp / "out" / "file.bin")
    ok = target.exists() and target.read_bytes() == PAYLOAD
    check("文件内容与期望一致", ok, f"{target.stat().st_size if target.exists() else 0} 字节")
    check("任务记录了代理租约", bool(task.get("proxy_lease_id")), str(task.get("proxy_lease_id")))
    lease_id = task.get("proxy_lease_id") or ""
    deadline = time.time() + 8
    lease_row = repo.get_lease(lease_id)
    while time.time() < deadline and (lease_row is None or lease_row["state"] == "active"):
        time.sleep(0.2)
        lease_row = repo.get_lease(lease_id)
    check("租约已释放", lease_row is not None and lease_row["state"] == "released",
          str(lease_row and lease_row["state"]))
    check("请求确实打到目标服务器", _FileHandler.hits >= 1, str(_FileHandler.hits))

    print("== 2. 节点验证失败 → 任务暂停，不直连 ==")
    hits_before = _FileHandler.hits
    verifier.fail = True
    task2 = repo.create_task({
        "url": f"http://127.0.0.1:{f_port}/file2.bin",
        "filename": "file2.bin",
        "save_dir": str(tmp / "out2"),
        "proxy_node_id": node_id,
        "threads": 1,
    })
    manager.start_task(task2)
    state2 = wait_state(repo, task2, ("completed", "failed", "paused"))
    row2 = repo.get_task(task2) or {}
    check("任务被暂停而不是完成", state2 in ("paused", "failed"), f"state={state2}")
    check("给出了失败原因", bool(row2.get("error")), str(row2.get("error")))
    check("没有直连目标服务器", _FileHandler.hits == hits_before, str(_FileHandler.hits))

    print("== 3. 节点标记不可用 → 任务暂停并说明原因 ==")
    verifier.fail = False
    node = repo.get_node(node_id)
    node.status = "unavailable"
    repo.update_node(node, reset_result=True)
    task3 = repo.create_task({
        "url": f"http://127.0.0.1:{f_port}/file3.bin",
        "filename": "file3.bin",
        "save_dir": str(tmp / "out3"),
        "proxy_node_id": node_id,
        "threads": 1,
    })
    manager.start_task(task3)
    state3 = wait_state(repo, task3, ("paused", "failed", "completed"), timeout=20)
    row3 = repo.get_task(task3) or {}
    check("不可用节点不会启动下载", state3 in ("paused", "failed"), f"state={state3}")
    check("失败原因明确指向代理", "代理" in str(row3.get("error")), str(row3.get("error")))

    manager.shutdown(2.0)
    files.shutdown()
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
