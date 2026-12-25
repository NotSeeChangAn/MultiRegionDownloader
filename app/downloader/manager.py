"""下载任务调度器：并发上限、排队、暂停/继续/取消/删除、异常恢复。"""
from __future__ import annotations

import logging
import threading
import time

from app.config import (
    TASK_CANCELLED,
    TASK_FAILED,
    TASK_PAUSED,
    TASK_PENDING,
    TASK_RUNNING,
)
from app.core.verify import ExitVerifier
from app.database.repository import Repository
from app.downloader.engine import DownloadWorker
from app.utils.events import TOPIC_TASK_STATE, TOPIC_TASK_UPDATED, bus
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class DownloadManager:
    def __init__(self, repo: Repository, verifier: ExitVerifier, leases=None) -> None:
        self.repo = repo
        self.verifier = verifier
        self.leases = leases
        self._workers: dict[int, DownloadWorker] = {}
        self._task_leases: dict[int, object] = {}
        self._queue: list[int] = []
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._closed = False
        self._scheduler = threading.Thread(target=self._loop, name="download-scheduler", daemon=True)
        self._scheduler.start()

    # ------------------------------------------------------------ 调度循环
    def _loop(self) -> None:
        while True:
            with self._cond:
                if self._closed:
                    return
                self._cond.wait(timeout=1.0)
                for task_id, worker in list(self._workers.items()):
                    if not worker.is_alive():
                        self._workers.pop(task_id, None)
                        self._release_lease(task_id)
                limit = max(1, self.repo.get_int("max_concurrent_tasks", 3))
                while self._queue and len(self._workers) < limit and not self._closed:
                    task_id = self._queue.pop(0)
                    if task_id in self._workers:
                        continue
                    self._spawn(task_id)
                self._cond.notify_all()

    def _spawn(self, task_id: int) -> None:
        task = self.repo.get_task(task_id)
        if not task:
            return
        node = self.repo.get_node(task.get("proxy_node_id")) if task.get("proxy_node_id") else None
        if node is None:
            self.repo.update_task(
                task_id, state=TASK_FAILED,
                error="任务未绑定有效代理节点（节点可能已被删除），请重新选择节点",
                finished_at=now_iso(),
            )
            bus.emit(TOPIC_TASK_STATE, {"task_id": task_id, "state": TASK_FAILED,
                                        "error": "未绑定有效代理节点"})
            bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id})
            return
        try:
            lease = self._acquire_lease(task_id, node)
        except Exception as exc:
            self.repo.update_task(
                task_id, state=TASK_PAUSED,
                error=f"无法为该任务获取独占代理租约：{exc}",
                speed_bps=0,
            )
            bus.emit(TOPIC_TASK_STATE, {"task_id": task_id, "state": TASK_PAUSED,
                                        "error": str(exc)})
            bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id})
            return
        try:
            worker = DownloadWorker(
                task_id, self.repo, self.verifier, node,
                allow_private=self.repo.get_bool("allow_private_targets", False),
                lease=lease,
            )
        except Exception as exc:
            logger.exception("创建下载线程失败")
            self._release_lease(task_id)
            self.repo.update_task(task_id, state=TASK_FAILED, error=str(exc), finished_at=now_iso())
            return
        self._workers[task_id] = worker
        worker.start()
        logger.info("已启动任务 %s（租约 %s）", task_id, getattr(lease, "id", "-"))

    # ------------------------------------------------------------ 租约
    def _acquire_lease(self, task_id: int, node):
        """为任务申请独占租约：只允许使用任务绑定的那个节点，避免静默换节点。"""
        if self.leases is None:
            return None
        from app.core.region import RegionQuery

        task = self.repo.get_task(task_id) or {}
        query = RegionQuery(
            country=task.get("req_country"), province=task.get("req_province"),
            city=task.get("req_city"), district=task.get("req_district"),
        )
        lease = self.leases.acquire(
            "download", str(task_id), bind_key=f"task:{task_id}", query=query,
            only_node_id=node.id, verify=True, wait_ms=0,
        )
        with self._lock:
            self._task_leases[task_id] = lease
        try:
            self.repo.update_task(task_id, proxy_lease_id=lease.id)
        except Exception:
            logger.exception("写入任务租约编号失败")
        return lease

    def _release_lease(self, task_id: int) -> None:
        with self._lock:
            lease = self._task_leases.pop(task_id, None)
        if lease is not None and self.leases is not None:
            self.leases.release(lease.id)
            logger.info("任务 %s 释放租约 %s", task_id, lease.id)

    # ------------------------------------------------------------ 操作
    def start_task(self, task_id: int) -> None:
        task = self.repo.get_task(task_id)
        if not task:
            return
        with self._cond:
            if task_id in self._workers or task_id in self._queue:
                return
            self.repo.update_task(task_id, state=TASK_PENDING, error=None)
            self._queue.append(task_id)
            self._cond.notify_all()
        bus.emit(TOPIC_TASK_STATE, {"task_id": task_id, "state": TASK_PENDING})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id})

    def resume_task(self, task_id: int) -> None:
        self.start_task(task_id)

    def pause_task(self, task_id: int) -> None:
        with self._cond:
            if task_id in self._queue:
                self._queue.remove(task_id)
                self.repo.update_task(task_id, state=TASK_PAUSED, error="已暂停", speed_bps=0)
                bus.emit(TOPIC_TASK_STATE, {"task_id": task_id, "state": TASK_PAUSED})
                bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id})
                return
            worker = self._workers.get(task_id)
        if worker:
            worker.request_pause("已暂停")

    def cancel_task(self, task_id: int) -> None:
        with self._cond:
            if task_id in self._queue:
                self._queue.remove(task_id)
                self.repo.update_task(
                    task_id, state=TASK_CANCELLED, error="用户取消", speed_bps=0,
                    finished_at=now_iso(), downloaded_bytes=0,
                )
                bus.emit(TOPIC_TASK_STATE, {"task_id": task_id, "state": TASK_CANCELLED})
                bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id})
                return
            worker = self._workers.get(task_id)
        if worker:
            worker.request_cancel()
        else:
            self.repo.update_task(task_id, state=TASK_CANCELLED, error="用户取消", finished_at=now_iso())

    def retry_task(self, task_id: int) -> None:
        """重新下载：清空进度与分段记录，从头开始。"""
        with self._cond:
            if task_id in self._workers:
                self._workers[task_id].request_cancel()
                time.sleep(0.1)
            self._queue = [t for t in self._queue if t != task_id]
        self.repo.update_task(
            task_id,
            state=TASK_PENDING,
            downloaded_bytes=0,
            total_bytes=0,
            speed_bps=0,
            error=None,
            segments_json=None,
            part_path=None,
            finished_at=None,
            started_at=None,
            retry_count=int((self.repo.get_task(task_id) or {}).get("retry_count") or 0) + 1,
        )
        self.start_task(task_id)

    def delete_task(self, task_id: int) -> None:
        with self._cond:
            if task_id in self._queue:
                self._queue.remove(task_id)
            worker = self._workers.pop(task_id, None)
        if worker:
            worker.request_cancel()
        task = self.repo.get_task(task_id)
        if task and task.get("part_path"):
            from pathlib import Path

            part = Path(task["part_path"])
            try:
                if part.exists():
                    part.unlink()
            except OSError:
                logger.warning("删除临时文件失败：%s", part)
        self.repo.delete_task(task_id)
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": task_id, "deleted": True})

    def active_count(self) -> int:
        with self._lock:
            return len(self._workers)

    def queued_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def total_speed(self) -> float:
        with self._lock:
            workers = list(self._workers.values())
        return float(sum(getattr(w, "_speed", 0.0) for w in workers))

    def is_active(self, task_id: int) -> bool:
        with self._lock:
            return task_id in self._workers or task_id in self._queue

    def active_node_names(self) -> list[str]:
        with self._lock:
            workers = list(self._workers.values())
        names = [worker.node.name for worker in workers if worker.is_alive()]
        return names

    # ------------------------------------------------------------ 生命周期
    def auto_resume(self) -> int:
        """启动时自动恢复上次未完成的任务（可关闭）。"""
        if not self.repo.get_bool("auto_resume_on_start", True):
            return 0
        count = 0
        for task in self.repo.list_tasks(include_finished=False):
            if task["state"] == TASK_PAUSED and (task.get("segments_json") or task.get("part_path")):
                self.start_task(task["id"])
                count += 1
        return count

    def shutdown(self, timeout: float = 5.0) -> None:
        with self._cond:
            self._closed = True
            workers = list(self._workers.values())
            self._cond.notify_all()
        for worker in workers:
            worker.request_pause("软件退出，任务已暂停，下次启动可继续")
        deadline = time.time() + timeout
        for worker in workers:
            remaining = max(0.1, deadline - time.time())
            worker.join(timeout=remaining)
        with self._lock:
            pending = list(self._task_leases)
        for task_id in pending:
            self._release_lease(task_id)
        logger.info("下载调度器已停止")
