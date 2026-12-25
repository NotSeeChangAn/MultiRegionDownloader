"""本地租约网关：把「客户端连接」映射到「当前代理租约」的真实出口。

能力
- HTTP Forward Proxy（绝对 URI 请求）
- HTTPS / WSS：``CONNECT`` 隧道
- WebSocket：``Upgrade`` 请求透传（含 101 之后的双向字节流）
- 上游：``http`` / ``https``（TLS 到代理）/ ``socks5``（含认证）
- 代理认证：Basic（HTTP）与用户名密码（SOCKS5）
- 切换租约：``switch_lease()`` 后新连接走新上游，旧隧道被关闭
- 故障阻断：无有效租约 / 上游不可达 → 502，**不存在直连兜底**
- 审计：每条连接的 host/port/lease/字节数回调给上层

只监听 127.0.0.1，不对外暴露。
"""
from __future__ import annotations

import base64
import logging
import select
import socket
import socketserver
import ssl
import threading
import time
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

MAX_HEAD = 64 * 1024
BUFSIZE = 64 * 1024
CONNECT_TIMEOUT = 12.0
IDLE_TIMEOUT = 300.0


class GatewayError(RuntimeError):
    pass


@dataclass
class Upstream:
    scheme: str                 # http / https / socks5
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    @property
    def is_socks(self) -> bool:
        return self.scheme.startswith("socks")

    @property
    def use_tls(self) -> bool:
        return self.scheme == "https"

    @classmethod
    def parse(cls, url: str) -> "Upstream":
        parts = urlsplit(url.strip())
        scheme = (parts.scheme or "http").lower()
        if scheme not in ("http", "https", "socks5", "socks5h"):
            raise GatewayError(f"不支持的上游代理协议：{scheme}")
        if not parts.hostname:
            raise GatewayError("上游代理地址为空")
        return cls(
            scheme="socks5" if scheme.startswith("socks") else scheme,
            host=parts.hostname,
            port=int(parts.port or (1080 if scheme.startswith("socks") else 8080)),
            username=parts.username,
            password=parts.password,
        )


@dataclass
class LeaseSnapshot:
    """一次连接建立时对租约做的快照（之后切换不影响已建立连接）。"""

    lease_id: str | None
    node_id: int | None
    exit_ip: str | None
    upstream: Upstream
    generation: int


@dataclass
class GatewayStats:
    accepted: int = 0
    denied: int = 0
    failed: int = 0
    active: int = 0
    bytes_up: int = 0
    bytes_down: int = 0
    generation: int = 0
    suspended: str | None = None
    lease_id: str | None = None
    last_error: str | None = None


AuditCallback = Callable[[dict], None]


@dataclass
class _Tracker:
    sockets: set[socket.socket] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, sock: socket.socket) -> None:
        with self.lock:
            self.sockets.add(sock)

    def discard(self, sock: socket.socket) -> None:
        with self.lock:
            self.sockets.discard(sock)

    def close_all(self) -> int:
        with self.lock:
            victims = list(self.sockets)
            self.sockets.clear()
        for sock in victims:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        return len(victims)


class LeaseGateway:
    """一个实例监听一个端口，服务一个浏览器会话 / 一台设备 / 一个探测用途。"""

    def __init__(
        self,
        owner_type: str,
        owner_id: str,
        *,
        deny_ports: set[int] | None = None,
        max_conns: int = 512,
        audit: AuditCallback | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
    ) -> None:
        self.owner_type = owner_type
        self.owner_id = str(owner_id)
        self.deny_ports = deny_ports if deny_ports is not None else {25, 465, 587}
        self.max_conns = max_conns
        self.audit = audit
        self._requested_host = host
        self._requested_port = port
        self._snapshot: LeaseSnapshot | None = None
        self._suspended: str | None = None
        self._generation = 0
        self._tracker = _Tracker()
        self._lock = threading.RLock()
        self._stats = GatewayStats()
        self._server: socketserver.ThreadingTCPServer | None = None
        self._thread: threading.Thread | None = None
        self._closed = False

    # ------------------------------------------------------------ 生命周期
    def start(self) -> int:
        gateway = self

        class Handler(_ProxyHandler):
            def __init__(self, request, client_address, server):
                self.gateway = gateway
                super().__init__(request, client_address, server)

        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self._server = Server((self._requested_host, self._requested_port), Handler)
        self.port = int(self._server.server_address[1])
        self._thread = threading.Thread(target=self._server.serve_forever, name=f"gateway-{self.port}", daemon=True)
        self._thread.start()
        logger.info("网关已启动 %s:%s（owner=%s/%s）", self._requested_host, self.port,
                    self.owner_type, self.owner_id)
        return self.port

    def stop(self) -> None:
        self._closed = True
        self._tracker.close_all()
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:
                logger.exception("关闭网关失败")
            self._server = None
        logger.info("网关已关闭 %s（owner=%s/%s）", getattr(self, "port", "-"),
                    self.owner_type, self.owner_id)

    # ------------------------------------------------------------ 租约切换
    def switch_lease(self, lease_id: str, proxy_url: str, *, node_id: int | None = None,
                     exit_ip: str | None = None, kill_tunnels: bool = True) -> int:
        upstream = Upstream.parse(proxy_url)
        with self._lock:
            self._generation += 1
            self._snapshot = LeaseSnapshot(
                lease_id=lease_id, node_id=node_id, exit_ip=exit_ip,
                upstream=upstream, generation=self._generation,
            )
            self._suspended = None
            self._stats.generation = self._generation
            self._stats.lease_id = lease_id
            generation = self._generation
        if kill_tunnels:
            closed = self._tracker.close_all()
            if closed:
                logger.info("租约切换，已关闭 %d 条旧隧道（gateway:%s）", closed, self.port)
        return generation

    def suspend(self, reason: str) -> None:
        with self._lock:
            self._suspended = reason or "已阻断"
        self._tracker.close_all()
        logger.warning("网关已阻断：%s（owner=%s/%s）", reason, self.owner_type, self.owner_id)

    def resume(self) -> None:
        with self._lock:
            self._suspended = None

    @property
    def suspended(self) -> str | None:
        return self._suspended

    def snapshot(self) -> LeaseSnapshot | None:
        return self._snapshot

    def stats(self) -> GatewayStats:
        with self._lock:
            self._stats.active = len(self._tracker.sockets)
            self._stats.suspended = self._suspended
            return GatewayStats(**self._stats.__dict__)

    # ------------------------------------------------------------ 内部记账
    def _record(self, result: str, host: str, port: int, up: int, down: int,
                started: float, reason: str | None = None, generation: int | None = None) -> None:
        snap = self._snapshot
        with self._lock:
            self._stats.bytes_up += up
            self._stats.bytes_down += down
            if result == "ok":
                pass
            elif result == "deny":
                self._stats.denied += 1
            elif result == "fail":
                self._stats.failed += 1
        if self.audit:
            try:
                self.audit({
                    "owner_type": self.owner_type,
                    "owner_id": self.owner_id,
                    "host": host,
                    "port": port,
                    "node_id": snap.node_id if snap else None,
                    "lease_id": snap.lease_id if snap else None,
                    "generation": generation if generation is not None else (snap.generation if snap else None),
                    "allowed": 0 if result in ("deny", "fail") else 1,
                    "reason": reason or result,
                    "bytes_up": up,
                    "bytes_down": down,
                    "duration_ms": int((time.perf_counter() - started) * 1000),
                })
            except Exception:
                logger.exception("网关审计写入失败")


class _ProxyHandler(socketserver.BaseRequestHandler):
    gateway: LeaseGateway

    # ------------------------------------------------------------ 主流程
    def handle(self) -> None:  # noqa: C901
        client: socket.socket = self.request
        client.settimeout(CONNECT_TIMEOUT)
        started = time.perf_counter()
        host, port = "-", 0
        up_bytes = down_bytes = 0
        result, reason = "fail", "unknown"
        generation = None
        try:
            head = self._read_head(client)
            if not head:
                result, reason = "deny", "空请求"
                return
            first_line, headers = self._parse_head(head)
            if not first_line:
                result, reason = "deny", "非法请求行"
                return
            parts = first_line.split()
            if len(parts) < 2:
                result, reason = "deny", "非法请求行"
                return
            method, target = parts[0].upper(), parts[1]

            snap = self.gateway.snapshot()
            suspended = self.gateway.suspended
            if suspended:
                result, reason = "deny", f"已阻断：{suspended}"
                self._send_error(client, 502, f"网关已阻断：{suspended}")
                return
            if snap is None:
                result, reason = "deny", "无有效代理租约"
                self._send_error(client, 502, "当前没有有效代理租约，已拒绝（不会直连）")
                return
            generation = snap.generation

            if method == "CONNECT":
                host, port = self._split_host_port(target, 443)
                if not self._port_allowed(port):
                    result, reason = "deny", f"目标端口 {port} 被禁止"
                    self._send_error(client, 403, f"目标端口 {port} 被禁止")
                    return
                up_bytes += len(head)
                ok, tun_up, tun_down = self._open_tunnel(client, host, port, snap, headers)
                if ok:
                    up_bytes += tun_up
                    down_bytes += tun_down
                    result, reason = "ok", "tunnel"
                else:
                    result, reason = "fail", "上游隧道建立失败"
                return

            # 普通 HTTP Forward Proxy：目标必须是绝对 URI
            if not target.lower().startswith("http://"):
                result, reason = "deny", "非代理请求（缺少绝对 URI）"
                self._send_error(client, 400, "本端口是代理端口，请把浏览器代理指向 127.0.0.1 后访问 http(s) 网站")
                return
            parts_url = urlsplit(target)
            host = parts_url.hostname or ""
            port = int(parts_url.port or 80)
            if not self._port_allowed(port):
                result, reason = "deny", f"目标端口 {port} 被禁止"
                self._send_error(client, 403, f"目标端口 {port} 被禁止")
                return
            path = parts_url.path or "/"
            if parts_url.query:
                path += "?" + parts_url.query
            ok, up_bytes, down_bytes = self._forward_http(client, method, host, port, path, headers, snap)
            result, reason = ("ok", "http") if ok else ("fail", "上游请求失败")
            return
        except socket.timeout:
            result, reason = "fail", "超时"
        except Exception:
            logger.exception("网关处理请求异常")
            result, reason = "fail", "内部异常"
        finally:
            try:
                client.settimeout(2.0)
                client.close()
            except OSError:
                pass
            self.gateway._record(result, host, port, up_bytes, down_bytes, started, reason, generation)

    # ------------------------------------------------------------ 工具
    def _read_head(self, sock: socket.socket) -> bytes:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                return data
            data += chunk
            if len(data) > MAX_HEAD:
                raise GatewayError("请求头过大")
        return data

    @staticmethod
    def _parse_head(head: bytes) -> tuple[str, list[tuple[str, str]]]:
        try:
            text = head.decode("iso-8859-1")
        except UnicodeDecodeError:
            return "", []
        lines = text.split("\r\n")
        first = lines[0] if lines else ""
        headers: list[tuple[str, str]] = []
        for line in lines[1:]:
            if not line:
                break
            if ":" in line:
                name, _, value = line.partition(":")
                headers.append((name.strip(), value.strip()))
        return first, headers

    @staticmethod
    def _split_host_port(target: str, default_port: int) -> tuple[str, int]:
        target = target.strip()
        if target.startswith("["):  # [::1]:443
            host, _, rest = target[1:].partition("]")
            port = int(rest.lstrip(":") or default_port)
            return host, port
        if target.count(":") == 1:
            host, _, port_text = target.partition(":")
            return host, int(port_text or default_port)
        return target, default_port

    def _port_allowed(self, port: int) -> bool:
        return port not in self.gateway.deny_ports

    @staticmethod
    def _send_error(sock: socket.socket, code: int, message: str) -> None:
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}.get(code, "Error")
        body = message.encode("utf-8")
        head = (
            f"HTTP/1.1 {code} {reason}\r\n"
            "Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        try:
            sock.sendall(head + body)
        except OSError:
            pass

    # ------------------------------------------------------------ 建立上游连接
    def _connect_upstream(self, upstream: Upstream) -> socket.socket:
        sock = socket.create_connection((upstream.host, upstream.port), timeout=CONNECT_TIMEOUT)
        if upstream.use_tls:
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=upstream.host)
        return sock

    def _open_tunnel(self, client: socket.socket, host: str, port: int,
                     snap: LeaseSnapshot, headers: list[tuple[str, str]]) -> tuple[bool, int, int]:
        upstream = snap.upstream
        try:
            sock = self._connect_upstream(upstream)
        except Exception as exc:
            logger.info("连接上游失败 %s:%s：%s", upstream.host, upstream.port, exc)
            self._send_error(client, 502, f"上游代理不可达：{exc}")
            return False, 0, 0

        try:
            if upstream.is_socks:
                self._socks5_handshake(sock, upstream, host, port)
            else:
                self._http_connect(sock, upstream, host, port)
        except Exception as exc:
            logger.info("上游隧道建立失败 %s → %s:%s：%s", upstream.host, host, port, exc)
            try:
                sock.close()
            except OSError:
                pass
            self._send_error(client, 502, f"上游代理拒绝连接：{exc}")
            return False, 0, 0

        try:
            client.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        except OSError:
            sock.close()
            return False, 0, 0
        client.settimeout(None)
        sock.settimeout(None)
        self.gateway._tracker.add(client)
        self.gateway._tracker.add(sock)
        up, down = self._relay_pair(client, sock)
        self.gateway._tracker.discard(client)
        self.gateway._tracker.discard(sock)
        return True, up, down

    def _http_connect(self, sock: socket.socket, upstream: Upstream, host: str, port: int) -> None:
        lines = [f"CONNECT {host}:{port} HTTP/1.1", f"Host: {host}:{port}"]
        if upstream.username:
            token = base64.b64encode(
                f"{upstream.username}:{upstream.password or ''}".encode("utf-8")
            ).decode("ascii")
            lines.append(f"Proxy-Authorization: Basic {token}")
        lines.append("Proxy-Connection: keep-alive")
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                raise GatewayError("上游关闭连接")
            response += chunk
            if len(response) > MAX_HEAD:
                raise GatewayError("上游响应头过大")
        status_line = response.split(b"\r\n", 1)[0].decode("iso-8859-1", "replace")
        parts = status_line.split()
        code = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if code != 200:
            raise GatewayError(f"上游返回 {status_line}")

    def _socks5_handshake(self, sock: socket.socket, upstream: Upstream, host: str, port: int) -> None:
        methods = b"\x00\x02" if upstream.username else b"\x00"
        sock.sendall(b"\x05" + bytes([len(methods)]) + methods)
        reply = self._recv_exact(sock, 2)
        if reply[0] != 5:
            raise GatewayError("SOCKS5 版本不符")
        method = reply[1]
        if method == 0x02:
            user = (upstream.username or "").encode("utf-8")
            pwd = (upstream.password or "").encode("utf-8")
            sock.sendall(b"\x01" + bytes([len(user)]) + user + bytes([len(pwd)]) + pwd)
            auth_reply = self._recv_exact(sock, 2)
            if auth_reply[1] != 0:
                raise GatewayError("SOCKS5 认证失败")
        elif method != 0x00:
            raise GatewayError(f"SOCKS5 不接受认证方式 {method}")

        host_bytes = host.encode("idna") if not self._is_ip(host) else host.encode("ascii")
        request = b"\x05\x01\x00\x03" + bytes([len(host_bytes)]) + host_bytes + int(port).to_bytes(2, "big")
        sock.sendall(request)
        head = self._recv_exact(sock, 4)
        if head[1] != 0:
            raise GatewayError(f"SOCKS5 连接失败（代码 {head[1]}）")
        atyp = head[3]
        if atyp == 0x01:
            self._recv_exact(sock, 4 + 2)
        elif atyp == 0x04:
            self._recv_exact(sock, 16 + 2)
        elif atyp == 0x03:
            length = self._recv_exact(sock, 1)[0]
            self._recv_exact(sock, length + 2)
        else:
            raise GatewayError("SOCKS5 返回未知地址类型")

    @staticmethod
    def _is_ip(text: str) -> bool:
        try:
            socket.inet_pton(socket.AF_INET, text)
            return True
        except OSError:
            pass
        try:
            socket.inet_pton(socket.AF_INET6, text)
            return True
        except OSError:
            return False

    @staticmethod
    def _recv_exact(sock: socket.socket, size: int) -> bytes:
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise GatewayError("上游连接中断")
            data += chunk
        return data

    # ------------------------------------------------------------ 转发普通 HTTP
    def _forward_http(self, client: socket.socket, method: str, host: str, port: int,
                      path: str, headers: list[tuple[str, str]],
                      snap: LeaseSnapshot) -> tuple[bool, int, int]:
        upstream = snap.upstream
        try:
            sock = self._connect_upstream(upstream)
        except Exception as exc:
            self._send_error(client, 502, f"上游代理不可达：{exc}")
            return False, 0, 0

        is_upgrade = any(n.lower() == "upgrade" for n, _ in headers)
        out: list[str] = []
        if upstream.is_socks:
            try:
                self._socks5_handshake(sock, upstream, host, port)
            except Exception as exc:
                sock.close()
                self._send_error(client, 502, f"上游代理拒绝连接：{exc}")
                return False, 0, 0
            request_target = path
        else:
            # 走上游 HTTP 代理时保留绝对 URI 形式
            request_target = f"http://{host}{':' + str(port) if port != 80 else ''}{path}"
            out.append(f"Proxy-Authorization: Basic " + base64.b64encode(
                f"{upstream.username}:{upstream.password or ''}".encode("utf-8")
            ).decode("ascii") if upstream.username else "")

        lines = [f"{method} {request_target} HTTP/1.1"]
        skip = {"proxy-authorization", "proxy-connection", "connection", "keep-alive"}
        for name, value in headers:
            if name.lower() in skip:
                continue
            lines.append(f"{name}: {value}")
        if not is_upgrade:
            lines.append("Connection: close")
        elif not any(n.lower() == "connection" for n, _ in headers):
            lines.append("Connection: Upgrade")
        for extra in out:
            if extra:
                lines.append(extra)
        payload = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1")
        try:
            sock.sendall(payload)
        except OSError as exc:
            sock.close()
            self._send_error(client, 502, f"发送请求失败：{exc}")
            return False, len(payload), 0

        client.settimeout(None)
        sock.settimeout(None)
        self.gateway._tracker.add(client)
        self.gateway._tracker.add(sock)
        up, down = self._relay_pair(client, sock)
        self.gateway._tracker.discard(client)
        self.gateway._tracker.discard(sock)
        return True, len(payload) + up, down

    # ------------------------------------------------------------ 双向转发
    def _relay_pair(self, a: socket.socket, b: socket.socket) -> tuple[int, int]:
        """在 a 与 b 之间双向搬运字节，返回 (a→b 字节, b→a 字节)。

        半关闭按方向传递（``shutdown(SHUT_WR)``），因此 HTTP/1.1 的「请求发完就关写端」
        也能拿到完整响应；长时间无数据即视为空闲断开。
        """
        up = down = 0
        open_socks = [a, b]
        try:
            while open_socks:
                readable, _, errored = select.select(open_socks, [], open_socks, IDLE_TIMEOUT)
                if errored and not readable:
                    break
                if not readable:
                    break  # 空闲超时
                for sock in readable:
                    try:
                        data = sock.recv(BUFSIZE)
                    except OSError:
                        data = b""
                    other = b if sock is a else a
                    if not data:
                        open_socks.remove(sock)
                        try:
                            other.shutdown(socket.SHUT_WR)
                        except OSError:
                            pass
                        continue
                    try:
                        other.sendall(data)
                    except OSError:
                        return up, down
                    if sock is a:
                        up += len(data)
                    else:
                        down += len(data)
        finally:
            for sock in (a, b):
                try:
                    sock.close()
                except OSError:
                    pass
        return up, down
