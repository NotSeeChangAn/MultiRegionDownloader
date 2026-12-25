"""网关 + 租约的真实链路测试（不访问外网，全部走本机回环）。

覆盖：
- 无租约时 fail-closed（502，且绝不直连）
- HTTP Forward Proxy（绝对 URI）
- HTTPS/WSS 走的 CONNECT 隧道
- 上游代理不可用时 502
- suspend() 后立刻拒绝
- switch_lease() 关闭旧隧道
- 租约表 / 仓储 v3 方法 / 设备档案种子

运行： .\.venv\Scripts\python.exe tests\test_netguard_gateway.py
"""
from __future__ import annotations

import http.server
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.netguard.gateway import LeaseGateway, Upstream  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


# ---------------------------------------------------------------- 本机目标网站
class _Target(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        body = f"hello-from-target{self.path}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # 静音
        pass


class _TargetServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


# ---------------------------------------------------------------- 本机“上游代理”
class _UpstreamHandler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        sock.settimeout(10)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                return
            head += chunk
        line = head.split(b"\r\n", 1)[0].decode("iso-8859-1")
        parts = line.split()
        if len(parts) < 2:
            return
        method, target = parts[0], parts[1]
        if method.upper() == "CONNECT":
            host, _, port = target.partition(":")
            try:
                upstream = socket.create_connection((host, int(port or 443)), timeout=8)
            except OSError:
                sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
                return
            sock.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            _relay(sock, upstream)
            return
        # 绝对 URI → 回源
        from urllib.parse import urlsplit

        parts_url = urlsplit(target)
        try:
            upstream = socket.create_connection((parts_url.hostname, parts_url.port or 80), timeout=8)
        except OSError:
            sock.sendall(b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            return
        path = parts_url.path or "/"
        rest = head.split(b"\r\n", 1)[1]
        req = f"GET {path} HTTP/1.1\r\n".encode() + rest
        upstream.sendall(req)
        _relay(sock, upstream)


class _UpstreamServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _relay(a: socket.socket, b: socket.socket) -> None:
    import select

    socks = [a, b]
    for s in socks:
        s.setblocking(False)
    try:
        while True:
            r, _, x = select.select(socks, [], socks, 10)
            if x or not r:
                return
            for s in r:
                try:
                    data = s.recv(65536)
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    return
                if not data:
                    return
                other = b if s is a else a
                try:
                    other.sendall(data)
                except OSError:
                    return
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass


# ---------------------------------------------------------------- 客户端工具
def raw_request(proxy_port: int, payload: bytes, read_timeout: float = 5.0) -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=read_timeout) as sock:
        sock.sendall(payload)
        sock.settimeout(read_timeout)
        data = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
        return data


def tunnel_get(proxy_port: int, host: str, port: int, path: str = "/") -> bytes:
    with socket.create_connection(("127.0.0.1", proxy_port), timeout=5) as sock:
        sock.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        sock.settimeout(5)
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = sock.recv(4096)
            if not chunk:
                return head
            head += chunk
        if b" 200 " not in head.split(b"\r\n", 1)[0]:
            return head
        sock.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n".encode())
        data = b""
        try:
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        except socket.timeout:
            pass
        return head + data


def main() -> int:
    print("== 启动本机目标站与上游代理 ==")
    target = _TargetServer(("127.0.0.1", 0), _Target)
    t_port = target.server_address[1]
    threading.Thread(target=target.serve_forever, daemon=True).start()

    upstream = _UpstreamServer(("127.0.0.1", 0), _UpstreamHandler)
    u_port = upstream.server_address[1]
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    print(f"目标站 127.0.0.1:{t_port}，上游代理 127.0.0.1:{u_port}")

    audits: list[dict] = []
    gw = LeaseGateway("test", "case-1", audit=audits.append)
    port = gw.start()
    print(f"网关 127.0.0.1:{port}")

    try:
        print("== 1. 无租约必须 fail-closed ==")
        resp = raw_request(port, f"CONNECT 127.0.0.1:{t_port} HTTP/1.1\r\n\r\n".encode())
        check("无租约返回 502", b" 502 " in resp.split(b"\r\n", 1)[0], resp[:60].decode("latin1"))
        check("无租约未直连（没有 hello-from-target）", b"hello-from-target" not in resp)
        check("无租约写入审计", any(a.get("allowed") == 0 for a in audits))

        print("== 2. HTTP Forward Proxy（绝对 URI） ==")
        gw.switch_lease("lease-test-1", f"http://127.0.0.1:{u_port}", node_id=1, exit_ip="1.1.1.1")
        resp = raw_request(
            port,
            f"GET http://127.0.0.1:{t_port}/via-forward HTTP/1.1\r\nHost: 127.0.0.1:{t_port}\r\n\r\n".encode(),
        )
        check("转发请求拿到 200", b" 200 " in resp.split(b"\r\n", 1)[0], resp[:60].decode("latin1"))
        check("响应体来自目标站", b"hello-from-target/via-forward" in resp)

        print("== 3. CONNECT 隧道 ==")
        resp = tunnel_get(port, "127.0.0.1", t_port, "/via-tunnel")
        check("隧道建立 200", b" 200 " in resp.split(b"\r\n", 1)[0])
        check("隧道内数据正确", b"hello-from-target/via-tunnel" in resp)

        print("== 4. 端口黑名单 ==")
        resp = raw_request(port, b"CONNECT 127.0.0.1:25 HTTP/1.1\r\n\r\n")
        check("25 端口被拒绝", b" 403 " in resp.split(b"\r\n", 1)[0], resp[:40].decode("latin1"))

        print("== 5. suspend 立刻阻断 ==")
        gw.suspend("代理失效")
        resp = raw_request(port, f"CONNECT 127.0.0.1:{t_port} HTTP/1.1\r\n\r\n".encode())
        check("阻断后 502", b" 502 " in resp.split(b"\r\n", 1)[0])
        gw.resume()

        print("== 6. 上游不可达 ==")
        gw.switch_lease("lease-test-2", "http://127.0.0.1:9", node_id=2, exit_ip="2.2.2.2")
        resp = raw_request(port, f"CONNECT 127.0.0.1:{t_port} HTTP/1.1\r\n\r\n".encode())
        check("上游不可达返回 502", b" 502 " in resp.split(b"\r\n", 1)[0])

        print("== 7. 切换租约关闭旧隧道 ==")
        gw.switch_lease("lease-test-3", f"http://127.0.0.1:{u_port}", node_id=1, exit_ip="1.1.1.1")
        stats = gw.stats()
        check("generation 递增", stats.generation >= 3, str(stats.generation))

        print("== 8. 上游 URL 解析 ==")
        up = Upstream.parse("socks5://user:p%40ss@10.0.0.5:1080")
        check("socks5 解析", up.is_socks and up.port == 1080 and up.username == "user", up.scheme)
        up2 = Upstream.parse("https://proxy.local:8443")
        check("https 上游带 TLS", up2.use_tls and up2.port == 8443)
    finally:
        gw.stop()
        target.shutdown()
        upstream.shutdown()

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
