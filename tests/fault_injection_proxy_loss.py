"""故障注入测试（仅用于验证下载引擎的容错行为，非真实代理验收）。

做法：
1. 本机起一个支持 Range 的 HTTP 文件服务（8MB 测试文件）；
2. 本机起一个可随时掐断的 HTTP 正向代理；
3. 用测试替身（FakeVerifier）跳过「出口 IP 验证」，直接把任务指到该代理；
4. 传输到约 1.5MB 时强制关闭代理，观察任务是否暂停、是否出现直连回退。

这只验证「代理中途失效 → 暂停、不直连」的引擎逻辑；
真实代理的出口 IP 验证由 tests/real_download_1.py 等用例覆盖。
"""
from __future__ import annotations

import http.client
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, r"D:\IP下载工具")

from app.core.region import MatchResult
from app.core.verify import Verification
from app.database.repository import Repository
from app.database.db import Database
from app.downloader.engine import DownloadWorker
from app.geoip.model import GeoInfo
from app.proxy.model import ProxyNode

TOTAL = 8 * 1024 * 1024
DATA = bytes((i * 37 + 11) % 256 for i in range(TOTAL))
LIMIT = 1536 * 1024


class FileHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        rng = self.headers.get("Range")
        start, end = 0, TOTAL - 1
        if rng and rng.startswith("bytes="):
            part = rng.split("=", 1)[1].split("-")
            start = int(part[0] or 0)
            if len(part) > 1 and part[1]:
                end = min(int(part[1]), TOTAL - 1)
        body = DATA[start:end + 1]
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"fault-test-etag"')
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{TOTAL}")
        self.end_headers()
        self.wfile.write(body)


class ProxyHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    relayed = 0
    lock = threading.Lock()
    killed = threading.Event()

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.killed.is_set():
            self.close_connection = True
            return
        target = urlsplit(self.path)
        conn = http.client.HTTPConnection(target.hostname, target.port, timeout=10)
        headers = {k: v for k, v in self.headers.items() if k.lower() != "proxy-connection"}
        path = target.path + (f"?{target.query}" if target.query else "")
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        self.send_response(resp.status)
        for key, value in resp.getheaders():
            if key.lower() in ("transfer-encoding", "connection", "keep-alive"):
                continue
            self.send_header(key, value)
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            while True:
                chunk = resp.read(8192)
                if not chunk:
                    break
                self.wfile.write(chunk)
                with self.lock:
                    ProxyHandler.relayed += len(chunk)
                    over = ProxyHandler.relayed > LIMIT
                if over:
                    self.kill()
                    break
        except Exception:
            pass
        finally:
            conn.close()
            self.close_connection = True

    def kill(self):
        if not self.killed.is_set():
            ProxyHandler.killed.set()
            threading.Thread(target=self.server.shutdown, daemon=True).start()


class FakeVerifier:
    def verify_for_task(self, task, node):
        return Verification(
            ok=True,
            exit_ip="203.0.113.9",
            latency_ms=12,
            geo=GeoInfo(ip="203.0.113.9", country="测试国", province="测试省", city="测试市",
                        precision="city", source="fault-injection"),
            region=MatchResult(True, "测试替身", "city", "city", "测试国/测试省/测试市"),
        )


def main() -> int:
    file_server = ThreadingHTTPServer(("127.0.0.1", 0), FileHandler)
    proxy_server = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    threading.Thread(target=file_server.serve_forever, daemon=True).start()
    threading.Thread(target=proxy_server.serve_forever, daemon=True).start()
    file_port = file_server.server_address[1]
    proxy_port = proxy_server.server_address[1]

    repo = Repository(Database(Path(os.environ["TEMP"]) / "fault_test.db"))
    task_id = repo.create_task({
        "url": f"http://127.0.0.1:{file_port}/big.bin",
        "filename": "fault.bin",
        "save_dir": str(Path(os.environ["TEMP"]) / "fault_dl"),
        "proxy_node_id": None,
        "threads": 4,
        "max_retries": 1,
        "max_speed_kbps": 200,
        "verify_mode": "size",
    })
    node = ProxyNode(id=None, name="故障注入代理", host="127.0.0.1", port=proxy_port,
                     protocol="http", status="available")
    worker = DownloadWorker(task_id, repo, FakeVerifier(), node, allow_private=True)
    worker.start()

    deadline = time.time() + 120
    while time.time() < deadline:
        task = repo.get_task(task_id)
        if task["state"] in ("completed", "failed", "paused", "cancelled"):
            break
        time.sleep(1)

    task = repo.get_task(task_id)
    final = Path(task["save_dir"]) / task["filename"]
    print("state:", task["state"])
    print("downloaded:", task["downloaded_bytes"], "/", task["total_bytes"])
    print("error:", task["error"])
    print("proxy killed:", ProxyHandler.killed.is_set())
    print("final file exists:", final.exists())
    print("part exists:", Path(str(final) + ".part").exists())

    ok = (task["state"] == "paused"
          and ProxyHandler.killed.is_set()
          and task["downloaded_bytes"] < TOTAL
          and not final.exists()
          and task["error"])
    print("RESULT:", "PASS" if ok else "FAIL")
    file_server.shutdown()
    proxy_server.shutdown()
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
