"""网络审计写入器：网关/设备/下载的连接级记录，批量落库，避免阻塞代理线程。"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

logger = logging.getLogger(__name__)


class AuditWriter:
    def __init__(self, repo, *, batch: int = 50, interval: float = 2.0,
                 max_queue: int = 20000) -> None:
        self.repo = repo
        self.batch = max(1, batch)
        self.interval = max(0.2, interval)
        self._queue: "queue.Queue[dict[str, Any]]" = queue.Queue(maxsize=max_queue)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._dropped = 0
        self._written = 0

    # ------------------------------------------------------------ 生命周期
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="net-audit", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=timeout)
            self._thread = None
        self.flush()

    # ------------------------------------------------------------ 写入
    def submit(self, row: dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(row)
        except queue.Full:
            self._dropped += 1
            if self._dropped % 100 == 1:
                logger.warning("网络审计队列已满，累计丢弃 %d 条", self._dropped)

    def flush(self) -> int:
        rows: list[dict[str, Any]] = []
        while len(rows) < self.batch * 4:
            try:
                rows.append(self._queue.get_nowait())
            except queue.Empty:
                break
        if not rows:
            return 0
        try:
            self.repo.add_audit_rows(rows)
            self._written += len(rows)
        except Exception:
            logger.exception("写入网络审计失败（%d 条）", len(rows))
        return len(rows)

    def _loop(self) -> None:
        while not self._stop.is_set():
            time.sleep(self.interval)
            self.flush()
        self.flush()

    # ------------------------------------------------------------ 统计
    def stats(self) -> dict[str, int]:
        return {"queued": self._queue.qsize(), "written": self._written, "dropped": self._dropped}
