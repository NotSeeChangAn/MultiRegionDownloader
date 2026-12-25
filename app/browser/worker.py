"""浏览器 Worker 进程：一个进程 = 一个标签页 = 一个独立代理会话。

为什么必须独立进程
    PySide6 6.12 的 ``QWebEngineProfile`` 没有 ``setProxy``，Qt WebEngine 的代理只能
    在进程级别设置（``QNetworkProxy.setApplicationProxy`` / Chromium ``--proxy-server``）。
    因此要做到「多标签页各自走不同出口」，只能每个标签页起一个进程。

导航控制（严格异步）
    页面发起的每次顶层导航都会被 ``acceptNavigationRequest`` **同步取消**，
    然后通过控制通道请宿主进程分配租约 → 切换网关 → 宿主回 ``navigate`` 命令，
    本进程用一次性许可重新导航。绝不在同步回调里等待网络。

控制通道：TCP + NDJSON（一行一个 JSON）。
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import socket
import struct
import sys
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 控制通道
class Bridge:
    """与宿主进程通信；发送线程安全，接收在独立线程里读行。"""

    def __init__(self, sock: socket.socket, on_command) -> None:
        self.sock = sock
        self.on_command = on_command
        self._lock = threading.Lock()
        self._closed = False

    def send(self, payload: dict[str, Any]) -> None:
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            if self._closed:
                return
            try:
                self.sock.sendall(line)
            except OSError:
                self._closed = True

    def read_loop(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = self.sock.recv(65536)
            except OSError:
                break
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
                try:
                    self.on_command(payload)
                except Exception:
                    logger.exception("处理宿主命令失败：%s", payload)
        self._closed = True


# ---------------------------------------------------------------- 浏览器
def run_worker_from_argv(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--browser-worker", action="store_true")
    parser.add_argument("--ctrl-port", type=int, default=0)
    parser.add_argument("--session-id", default="")
    parser.add_argument("--gateway-port", type=int, default=0)
    parser.add_argument("--user-data-dir", default="")
    parser.add_argument("--title", default="内置浏览器")
    parser.add_argument("--width", type=int, default=1200)
    parser.add_argument("--height", type=int, default=820)
    parser.add_argument("--hidden", action="store_true")
    parser.add_argument("--log-file", default="")
    args, _unknown = parser.parse_known_args(argv)

    if args.log_file:
        logging.basicConfig(filename=args.log_file, level=logging.INFO,
                            format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    else:
        logging.basicConfig(level=logging.INFO)

    # 原生崩溃（Chromium/驱动层）也要留下证据
    try:
        import faulthandler

        crash_path = os.path.join(args.user_data_dir or ".", "crash.log")
        os.makedirs(args.user_data_dir or ".", exist_ok=True)
        _crash_file = open(crash_path, "a", encoding="utf-8")
        faulthandler.enable(_crash_file)
    except Exception:
        _crash_file = None

    if not args.gateway_port or not args.user_data_dir:
        print("browser-worker 缺少 --gateway-port / --user-data-dir", file=sys.stderr)
        return 2

    # 关键：必须在 QApplication 之前固定 Chromium 的代理与用户目录
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = " ".join([
        f"--proxy-server=http://127.0.0.1:{args.gateway_port}",
        "--proxy-bypass-list=<-loopback>",   # 连 localhost 也走代理，避免绕过
        "--disable-features=Translate,MediaRouter",
        "--no-first-run",
        "--disable-background-networking",
    ])
    os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "0"

    from PySide6.QtCore import QUrl, Qt, QTimer
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtNetwork import QNetworkProxy
    from PySide6.QtWidgets import QApplication, QMainWindow
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
    from PySide6.QtWebEngineWidgets import QWebEngineView

    QGuiApplication.setAttribute(Qt.AA_ShareOpenGLContexts, True)
    app = QApplication(sys.argv[:1])

    # 进程级代理（Chromium 命令行的补充，保证 Qt 自身的网络请求也走网关）
    proxy = QNetworkProxy(QNetworkProxy.HttpProxy, "127.0.0.1", int(args.gateway_port))
    QNetworkProxy.setApplicationProxy(proxy)

    # ---- 连接宿主控制通道
    sock = socket.create_connection(("127.0.0.1", args.ctrl_port), timeout=10)
    sock.settimeout(None)

    state = {
        "allowed_urls": set(),
        "approved_once": None,
        "closing": False,
        "gateway_port": args.gateway_port,
    }

    class Page(QWebEnginePage):
        def __init__(self, profile, parent=None):
            super().__init__(profile, parent)
            self.bridge: Bridge | None = None

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):  # noqa: N802
            if not is_main_frame:
                return True
            text = url.toString()
            if text.startswith(("data:", "about:blank", "chrome-error:")):
                return True
            if text in state["allowed_urls"]:
                state["allowed_urls"].discard(text)
                return True
            host_initiated = bool(state.get("host_initiated"))
            state["host_initiated"] = False
            try:
                if self.bridge is not None:
                    self.bridge.send({
                        "event": "nav_request",
                        "url": text,
                        "nav_type": _nav_type_name(nav_type),
                        "main_frame": True,
                        "host_initiated": host_initiated,
                    })
            except Exception:
                logger.exception("上报导航拦截失败")
            return False  # 取消，等宿主授权后重新导航

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(args.title)
            self.resize(args.width, args.height)
            self.view = QWebEngineView(self)
            self.setCentralWidget(self.view)
            self.hwnd = 0

        def showEvent(self, event):  # noqa: N802
            super().showEvent(event)
            self.hwnd = int(self.winId())

    profile = QWebEngineProfile("session", app)
    profile.setPersistentStoragePath(str(args.user_data_dir))
    profile.setCachePath(os.path.join(str(args.user_data_dir), "cache"))
    profile.setPersistentCookiesPolicy(QWebEngineProfile.ForcePersistentCookies)
    profile.setHttpCacheType(QWebEngineProfile.DiskHttpCache)
    profile.setHttpCacheMaximumSize(256 * 1024 * 1024)

    page = Page(profile, app)
    window = Window()
    window.view.setPage(page)
    if args.hidden:
        window.setAttribute(Qt.WA_DontShowOnScreen, True)
    window.show()
    if args.hidden:
        window.hide()

    def send(payload: dict[str, Any]) -> None:
        bridge.send(payload)

    def do_navigate(url: str) -> None:
        state["allowed_urls"].add(url)
        state["host_initiated"] = False
        page.setUrl(QUrl(url))

    def host_load(url: str) -> None:
        """宿主发起的导航：不预先放行，让它走统一的拦截 → 授权流程。"""
        state["host_initiated"] = True
        page.setUrl(QUrl(url))

    def _place_window(payload: dict[str, Any]) -> None:
        """把窗口摆到宿主给的屏幕坐标；Windows 下同时把它绑成宿主窗口的附属窗口。"""
        x = int(payload.get("x", 0))
        y = int(payload.get("y", 0))
        w = max(200, int(payload.get("w", args.width)))
        h = max(150, int(payload.get("h", args.height)))
        owner = int(payload.get("owner") or 0)
        try:
            import ctypes

            user32 = ctypes.windll.user32
            hwnd = int(window.winId())
            if owner:
                user32.SetWindowLongPtrW(hwnd, -8, owner)  # GWL_HWNDPARENT
            user32.SetWindowPos(hwnd, 0, x, y, w, h,
                                0x0004 | 0x0010 | 0x0040)  # NOZORDER|NOACTIVATE|SHOWWINDOW
        except Exception:
            window.move(x, y)
            window.resize(w, h)
        if payload.get("show", True):
            window.show()

    def on_command(payload: dict[str, Any]) -> None:
        """在 GUI 线程里执行（Qt 控件不允许跨线程操作）。"""
        cmd = payload.get("cmd")
        if cmd == "navigate":
            do_navigate(str(payload.get("url") or "about:blank"))
            if payload.get("hide_window"):
                window.hide()
        elif cmd == "load":
            host_load(str(payload.get("url") or "about:blank"))
        elif cmd == "back":
            window.view.back()
        elif cmd == "forward":
            window.view.forward()
        elif cmd == "reload":
            url = page.url().toString()
            if url and url not in ("about:blank",):
                do_navigate(url)
            else:
                window.view.reload()
        elif cmd == "stop":
            page.triggerAction(QWebEnginePage.Stop)
        elif cmd in ("resize", "place"):
            _place_window(payload)
        elif cmd == "show":
            window.show()
            window.raise_()
        elif cmd == "hide":
            window.hide()
        elif cmd == "eval":
            js = str(payload.get("js") or "")
            rid = payload.get("id")

            def _callback(result, _rid=rid):
                send({"event": "eval_result", "id": _rid, "result": result})

            page.runJavaScript(js, 0, _callback)
        elif cmd == "set_html":
            page.setHtml(str(payload.get("html") or ""))
        elif cmd == "title":
            window.setWindowTitle(str(payload.get("title") or args.title))
        elif cmd == "exit":
            state["closing"] = True
            QTimer.singleShot(0, app.quit)

    import queue as _queue

    commands: "_queue.Queue[dict]" = _queue.Queue()

    def enqueue(payload: dict[str, Any]) -> None:
        """控制通道线程 → GUI 线程的唯一入口。"""
        commands.put(payload)

    bridge = Bridge(sock, enqueue)
    page.bridge = bridge
    # ---- 事件 → 宿主
    page.loadStarted.connect(lambda: send({"event": "load_started", "url": page.url().toString()}))
    page.loadFinished.connect(
        lambda ok: send({"event": "load_finished", "ok": bool(ok), "url": page.url().toString()})
    )
    page.titleChanged.connect(lambda t: send({"event": "title", "title": t}))
    page.urlChanged.connect(lambda u: send({"event": "url", "url": u.toString()}))
    try:
        page.renderProcessTerminated.connect(
            lambda status, code: send({"event": "render_crashed", "status": int(status), "code": int(code)})
        )
    except Exception:
        logger.info("当前 Qt 版本无 renderProcessTerminated 信号")

    threading.Thread(target=bridge.read_loop, name="ctrl-reader", daemon=True).start()

    def drain_commands() -> None:
        while True:
            try:
                payload = commands.get_nowait()
            except _queue.Empty:
                break
            try:
                on_command(payload)
            except Exception:
                logger.exception("执行命令失败：%s", payload)

    command_timer = QTimer()
    command_timer.timeout.connect(drain_commands)
    command_timer.start(20)

    def announce() -> None:
        send({
            "event": "ready",
            "pid": os.getpid(),
            "hwnd": int(window.winId()),
            "gateway_port": args.gateway_port,
            "session_id": args.session_id,
        })

    QTimer.singleShot(120, announce)
    QTimer.singleShot(300, lambda: send({"event": "alive"}))

    def tick() -> None:
        if state["closing"]:
            return
    timer = QTimer()
    timer.timeout.connect(tick)
    timer.start(5000)

    def on_about_to_quit() -> None:
        send({"event": "closing"})
        try:
            bridge.sock.close()
        except OSError:
            pass

    app.aboutToQuit.connect(on_about_to_quit)
    code = app.exec()
    try:
        sock.close()
    except OSError:
        pass
    return int(code)


_NAV_TYPES = {
    "NavigationTypeLinkClicked": "LinkClicked",
    "NavigationTypeTyped": "Typed",
    "NavigationTypeFormSubmitted": "FormSubmitted",
    "NavigationTypeBackForward": "BackForward",
    "NavigationTypeReload": "Reload",
    "NavigationTypeOther": "Other",
    "NavigationTypeRedirect": "Redirect",
}


def _nav_type_name(nav_type) -> str:
    text = str(nav_type)
    for key, value in _NAV_TYPES.items():
        if key in text:
            return value
    return "Other"
