"""下载引擎：单任务工作线程。

每个任务独立绑定一个代理节点：
- 下载前做真实出口 IP 验证（不通过则暂停，绝不直连）；
- 分段多线程 + 断点续传（服务器不支持 Range 时自动降级为单流普通下载）；
- 下载中定期检测代理健康，代理中断立即暂停；
- 完成后做大小 / SHA-256 校验，并写入下载历史。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from app.config import (
    TASK_CANCELLED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_PAUSED,
    TASK_RUNNING,
    TASK_VERIFYING,
)
from app.core.verify import ExitVerifier
from app.database.repository import Repository
from app.downloader.transport import (
    TransportError,
    build_client,
    close_quietly,
    open_stream,
    probe_resource,
)
from app.proxy.model import ProxyNode
from app.security.url_guard import SecurityError
from app.utils.events import (
    TOPIC_TASK_LOG,
    TOPIC_TASK_PROGRESS,
    TOPIC_TASK_STATE,
    TOPIC_TASK_UPDATED,
    bus,
)
from app.utils.helpers import humanize_error, now_iso, safe_filename, unique_path

logger = logging.getLogger(__name__)

CHUNK_SIZE = 65536        # 64 KB（流式读取块大小）
MIN_SEGMENT_SIZE = 1024 * 1024  # 小于 1MB 不值得分段
MAX_SEGMENTS = 16


class RangeUnsupported(Exception):
    """服务器不再按 Range 返回数据。"""


class RateLimiter:
    """令牌桶限速（字节/秒），0 表示不限速。"""

    def __init__(self, bytes_per_sec: float = 0) -> None:
        self.rate = float(bytes_per_sec or 0)
        self._lock = threading.Lock()
        self._allowance = self.rate
        self._last = time.monotonic()

    def throttle(self, amount: int, should_stop=None) -> bool:
        if self.rate <= 0:
            return True
        with self._lock:
            now = time.monotonic()
            self._allowance = min(self.rate * 2, self._allowance + (now - self._last) * self.rate)
            self._last = now
            if amount <= self._allowance:
                self._allowance -= amount
                return True
            need = amount - self._allowance
            wait = need / self.rate
            self._allowance = 0
            self._last = now + wait
        deadline = time.monotonic() + wait
        while True:
            if should_stop is not None and should_stop():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            time.sleep(min(0.1, remaining))


@dataclass
class Segment:
    start: int
    end: int              # 含 end；-1 表示未知长度
    done: int = 0

    @property
    def length(self) -> int:
        return max(0, self.end - self.start + 1) if self.end >= 0 else -1

    @property
    def remaining(self) -> int:
        return self.length - self.done if self.end >= 0 else -1

    def to_dict(self) -> dict[str, int]:
        return {"start": self.start, "end": self.end, "done": self.done}

    @classmethod
    def from_dict(cls, data: dict) -> "Segment":
        return cls(int(data["start"]), int(data["end"]), int(data.get("done", 0)))


class DownloadWorker(threading.Thread):
    def __init__(
        self,
        task_id: int,
        repo: Repository,
        verifier: ExitVerifier,
        node: ProxyNode,
        allow_private: bool = False,
        lease=None,
    ) -> None:
        super().__init__(name=f"task-{task_id}", daemon=True)
        self.task_id = task_id
        self.repo = repo
        self.verifier = verifier
        self.node = node
        self.allow_private = allow_private
        self.lease = lease
        self.task: dict[str, Any] = repo.get_task(task_id) or {}

        # 有租约时以租约的实际出口为准（租约可能换到别的节点），否则沿用任务绑定节点
        self.proxy_url = getattr(lease, "proxy_url", None) or node.proxy_url()
        self._pause_req = threading.Event()
        self._cancel_req = threading.Event()
        self._abort = threading.Event()
        self._lock = threading.RLock()
        self._segments: list[Segment] = []
        self._total = int(self.task.get("total_bytes") or 0)
        self._done = int(self.task.get("downloaded_bytes") or 0)
        self._speed = 0.0
        self._error: str | None = None
        self._final_path: Path | None = None
        self._part_path: Path | None = None
        self._ranges = False
        self._started_at: float = 0.0
        self._stop_progress = threading.Event()
        self._proxy_ok = True
        self._range_lost = False
        self._downloaded_after = 0
        self._etag: str | None = None
        self._rate = RateLimiter(int(self.task.get("max_speed_kbps") or 0) * 1024)

    # ============================================================ 外部控制
    def request_pause(self, reason: str | None = None) -> None:
        with self._lock:
            if reason and not self._error:
                self._error = reason
            self._pause_req.set()

    def request_cancel(self) -> None:
        self._cancel_req.set()
        self._pause_req.set()

    @property
    def is_paused(self) -> bool:
        return self._pause_req.is_set() and not self._cancel_req.is_set()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_req.is_set()

    # ============================================================ 主流程
    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # 兜底，避免线程静默死亡
            logger.exception("任务 %s 异常终止", self.task_id)
            self._error = humanize_error(exc)
            self._finish_failed()

    def _run(self) -> None:
        task = self.task
        if not task:
            return
        logger.info("任务 %s 启动：%s（代理 %s）", self.task_id, task["url"], self.node.display_url())

        # ---------- 1. 下载前验证 ----------
        self._set_state(TASK_VERIFYING)
        verification = self.verifier.verify_for_task(task, self.node)
        if self._cancel_req.is_set():
            self._finish_cancelled()
            return
        if not verification.ok:
            self._error = verification.error or "出口 IP 验证失败"
            self._log(f"下载前验证未通过：{self._error}", "error")
            self._finish_paused(self._error)
            return

        self._log(
            f"出口 IP 验证通过：{verification.exit_ip}（{verification.geo_text()}，"
            f"精度 {verification.region.precision_label if verification.region else '未指定地区'}）"
        )
        if verification.warning:
            self._log(verification.warning, "warning")
        self.task["exit_ip"] = verification.exit_ip
        self.task["geo_summary"] = verification.geo_text()
        self.repo.update_task(
            self.task_id,
            exit_ip=verification.exit_ip,
            geo_summary=verification.geo_text(),
        )

        # ---------- 2. 探测目标 ----------
        try:
            probe = self._probe_with_retry()
        except Exception as exc:
            self._error = humanize_error(exc)
            self._log(f"下载地址探测失败：{self._error}", "error")
            self._finish_paused(self._error)
            return
        if probe is None:
            return

        self._total = int(probe["total_bytes"] or 0)
        self._ranges = bool(probe["accepts_ranges"])
        self._etag = probe.get("etag")
        self._log(
            f"目标探测完成：大小 {self._total} 字节，"
            f"{'支持' if self._ranges else '不支持'}断点续传，最终地址 {probe['final_url']}"
        )
        self.repo.update_task(
            self.task_id,
            total_bytes=self._total,
            supports_range=1 if self._ranges else 0,
            etag=probe.get("etag"),
            last_modified=probe.get("last_modified"),
        )

        # ---------- 3. 准备文件与分段 ----------
        self._prepare_paths()
        if not self._restore_or_plan_segments():
            return

        # ---------- 4. 下载 ----------
        self._set_state(TASK_RUNNING)
        self._started_at = time.time()
        self.repo.update_task(self.task_id, started_at=now_iso())
        if not self.task.get("started_at"):
            self.task["started_at"] = now_iso()

        monitor = threading.Thread(target=self._monitor_loop, name=f"monitor-{self.task_id}", daemon=True)
        monitor.start()
        self._health_thread = threading.Thread(
            target=self._health_loop, name=f"health-{self.task_id}", daemon=True
        )
        self._health_thread.start()

        downgraded = False
        while True:
            self._launch_segments()
            if self._range_lost and not downgraded and not self._pause_req.is_set() and not self._abort.is_set():
                downgraded = True
                self._log("服务器未按 Range 返回数据，自动降级为普通单流下载（从头开始）", "warning")
                self._reset_to_single()
                continue
            break

        self._stop_progress.set()
        monitor.join(timeout=2)
        self._persist_progress(force=True)

        if self._cancel_req.is_set():
            self._finish_cancelled()
            return
        if self._pause_req.is_set():
            self._persist_segments()
            self._finish_paused(self._error or "任务已暂停")
            return
        if self._abort.is_set() and self._error:
            self._persist_segments()
            self._finish_paused(self._error)
            return

        self._finalize()

    # ---------------------------------------------------------- 探测
    def _probe_with_retry(self) -> dict | None:
        retries = max(1, int(self.task.get("max_retries") or 0))
        last_error: Exception | None = None
        for attempt in range(1, retries + 1):
            if self._pause_req.is_set():
                return None
            try:
                with build_client(self.proxy_url, timeout=20) as client:
                    return probe_resource(client, self.task["url"], self.allow_private)
            except SecurityError as exc:
                raise TransportError(f"目标地址不安全：{exc}") from exc
            except (httpx.HTTPError, TransportError) as exc:
                last_error = exc
                self._log(f"探测失败（第 {attempt}/{retries} 次）：{humanize_error(exc)}", "warning")
                if attempt < retries:
                    time.sleep(min(2 * attempt, 6))
        if last_error is not None:
            raise last_error
        return None

    # ---------------------------------------------------------- 路径与分段
    def _prepare_paths(self) -> None:
        save_dir = Path(self.task["save_dir"])
        save_dir.mkdir(parents=True, exist_ok=True)
        filename = safe_filename(self.task["filename"])
        self._final_path = save_dir / filename
        self._part_path = Path(str(self._final_path) + ".part")
        self.repo.update_task(self.task_id, part_path=str(self._part_path))

    def _restore_or_plan_segments(self) -> bool:
        assert self._part_path is not None
        saved = None
        if self.task.get("segments_json") and self._part_path.exists():
            try:
                saved = json.loads(self.task["segments_json"])
            except json.JSONDecodeError:
                saved = None
        if saved and saved.get("total") == self._total and saved.get("ranges") == self._ranges \
                and saved.get("etag") == self._etag:
            segments = [Segment.from_dict(s) for s in saved.get("segments", [])]
            if segments and all(0 <= s.done <= s.length for s in segments):
                self._segments = segments
                self._log(f"恢复断点：已完成 {sum(s.done for s in segments)} / {self._total} 字节", "info")
                self._open_part_file(create=False)
                return True

        threads = max(1, min(int(self.task.get("threads") or 1), MAX_SEGMENTS))
        if self._ranges and self._total >= MIN_SEGMENT_SIZE and threads > 1:
            chunk = self._total // threads
            segments = []
            for i in range(threads):
                start = i * chunk
                end = self._total - 1 if i == threads - 1 else start + chunk - 1
                segments.append(Segment(start, end))
            self._segments = segments
            self._log(f"启用 {threads} 线程分段下载", "info")
        else:
            self._segments = [Segment(0, self._total - 1 if self._total else -1)]
            if not self._ranges:
                self._log("服务器不支持 Range，使用普通单流下载", "warning")
        self._open_part_file(create=True)
        self._persist_segments()
        return True

    def _open_part_file(self, create: bool) -> None:
        assert self._part_path is not None
        if create:
            with open(self._part_path, "wb") as fh:
                if self._total:
                    try:
                        fh.truncate(self._total)
                    except OSError:
                        pass
        else:
            if not self._part_path.exists():
                with open(self._part_path, "wb") as fh:
                    if self._total:
                        fh.truncate(self._total)

    def _reset_to_single(self) -> None:
        self._ranges = False
        self._segments = [Segment(0, self._total - 1 if self._total else -1)]
        self._done = 0
        self._range_lost = False
        self._abort.clear()
        self._error = None
        self._open_part_file(create=True)
        self._persist_segments()

    # ---------------------------------------------------------- 分段下载
    def _launch_segments(self) -> None:
        errors: list[str] = []
        error_lock = threading.Lock()

        def wrapper(segment: Segment) -> None:
            try:
                self._download_segment(segment)
            except RangeUnsupported:
                self._range_lost = True
                self._abort.set()
            except Exception as exc:
                message = humanize_error(exc)
                with error_lock:
                    errors.append(message)
                self._log(f"分段下载失败：{message}", "error")
                self._abort.set()

        threads: list[threading.Thread] = []
        for index, segment in enumerate(self._segments):
            if segment.remaining == 0:
                continue
            th = threading.Thread(
                target=wrapper, args=(segment,), name=f"seg-{self.task_id}-{index}", daemon=True
            )
            threads.append(th)
            th.start()
        for th in threads:
            th.join()

        if errors and not self._pause_req.is_set():
            self._error = errors[0]

    def _download_segment(self, segment: Segment) -> None:
        assert self._part_path is not None
        retries = max(1, int(self.task.get("max_retries") or 0))
        attempt = 0
        rate = self._rate

        while segment.remaining != 0 and not self._abort.is_set() and not self._pause_req.is_set():
            attempt += 1
            offset = segment.start + segment.done
            headers = {"Accept-Encoding": "identity"}
            if self._ranges:
                end = segment.end if segment.end >= 0 else ""
                headers["Range"] = f"bytes={offset}-{end}"
                if self._etag:
                    headers["If-Range"] = self._etag

            client = build_client(self.proxy_url, timeout=20, read_timeout=15)
            context = None
            try:
                if self._pause_req.is_set() or self._abort.is_set():
                    return
                context, response, final_url = open_stream(
                    client, self.task["url"], headers, self.allow_private
                )
                try:
                    if self._ranges:
                        if response.status_code == 416:
                            # 服务器认为范围无效：可能文件已变化
                            raise TransportError("服务器返回 416（请求范围无效）")
                        if response.status_code == 200:
                            if segment.start == 0 and segment.done == 0:
                                self._log("服务器忽略 Range，改用单流写入", "warning")
                                self._stream_body(response, segment, None, client, rate, ignore_range=True)
                                return
                            raise RangeUnsupported()
                        if response.status_code != 206:
                            raise TransportError(f"分段请求返回 HTTP {response.status_code}")
                        self._stream_body(response, segment, segment.remaining, client, rate)
                    else:
                        if response.status_code not in (200, 206):
                            raise TransportError(f"下载请求返回 HTTP {response.status_code}")
                        self._stream_body(response, segment, None, client, rate)
                finally:
                    if context is not None:
                        try:
                            context.__exit__(None, None, None)
                        except Exception:
                            pass
                    close_quietly(response)
            except (httpx.HTTPError, TransportError, OSError) as exc:
                if self._pause_req.is_set() or self._cancel_req.is_set():
                    return
                if isinstance(exc, RangeUnsupported):
                    raise
                message = humanize_error(exc)
                self._log(
                    f"第 {attempt}/{retries} 次下载失败（{offset} 字节处）：{message}", "warning"
                )
                if attempt >= retries:
                    raise TransportError(message) from exc
                time.sleep(min(1.5 * attempt, 8))
            finally:
                client.close()
            if segment.remaining == 0:
                return
            if not self._ranges and segment.end < 0:
                return

    def _stream_body(
        self,
        response: httpx.Response,
        segment: Segment,
        expected: int | None,
        client: httpx.Client,
        rate: RateLimiter,
        ignore_range: bool = False,
    ) -> None:
        assert self._part_path is not None
        written = 0
        with open(self._part_path, "r+b") as fh:
            fh.seek(segment.start + segment.done)
            for chunk in response.iter_bytes(CHUNK_SIZE):
                if not chunk:
                    continue
                if self._pause_req.is_set() or self._cancel_req.is_set() or self._abort.is_set():
                    fh.flush()
                    return
                if not rate.throttle(
                    len(chunk),
                    should_stop=lambda: self._pause_req.is_set() or self._cancel_req.is_set() or self._abort.is_set(),
                ):
                    fh.flush()
                    return
                fh.write(chunk)
                written += len(chunk)
                with self._lock:
                    segment.done += len(chunk)
                    if self._total == 0:
                        self._total = segment.done
                if expected is not None and written >= expected:
                    break
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        if expected is not None and written < expected and not self._pause_req.is_set():
            # 连接提前结束：交给重试逻辑
            raise TransportError(f"数据不完整（期望 {expected}，实际 {written}）")

    # ---------------------------------------------------------- 监控
    def _monitor_loop(self) -> None:
        last_bytes = self._snapshot_done()
        last_time = time.monotonic()
        last_persist = 0.0
        while not self._stop_progress.is_set():
            time.sleep(0.8)
            if self._stop_progress.is_set():
                break
            done = self._snapshot_done()
            now = time.monotonic()
            delta = done - last_bytes
            elapsed = max(0.001, now - last_time)
            speed = delta / elapsed if delta >= 0 else 0.0
            last_bytes, last_time = done, now
            with self._lock:
                self._speed = speed
                self._done = done
            self._emit_progress(speed)
            if now - last_persist > 3:
                self._persist_progress()
                last_persist = now

    def _health_loop(self) -> None:
        interval = max(10, self.repo.get_int("ip_check_interval_sec", 30))
        while not self._stop_progress.is_set():
            if self._stop_progress.wait(interval):
                break
            if self._pause_req.is_set() or self._cancel_req.is_set():
                continue
            try:
                from app.geoip.echo import probe_exit_ip

                probe = probe_exit_ip(self.proxy_url, timeout=8)
                if not probe.get("ok"):
                    self._proxy_ok = False
                    self.request_pause(f"下载过程中代理连接中断（{probe.get('error')}），已暂停任务")
                    self._abort.set()
                    return
                if probe.get("ip") != self.task.get("exit_ip") and self.task.get("exit_ip"):
                    self._log(
                        f"警告：出口 IP 发生变化（{self.task.get('exit_ip')} → {probe.get('ip')}），任务已暂停待复核",
                        "warning",
                    )
                    self.request_pause(
                        "下载过程中出口 IP 发生变化，为避免地区不符已暂停任务，请重新验证后继续"
                    )
                    self._abort.set()
                    return
            except Exception as exc:
                logger.debug("代理健康检查异常：%s", exc)

    def _snapshot_done(self) -> int:
        with self._lock:
            return sum(s.done for s in self._segments)

    def _emit_progress(self, speed: float) -> None:
        payload = {
            "task_id": self.task_id,
            "downloaded_bytes": self._done,
            "total_bytes": self._total,
            "speed_bps": speed,
            "state": TASK_RUNNING,
        }
        bus.emit(TOPIC_TASK_PROGRESS, payload)

    def _persist_progress(self, force: bool = False) -> None:
        try:
            with self._lock:
                done = sum(s.done for s in self._segments)
            self.repo.update_task(
                self.task_id,
                downloaded_bytes=int(done),
                total_bytes=int(self._total),
                speed_bps=float(self._speed),
            )
        except Exception:
            logger.exception("保存任务进度失败")

    def _persist_segments(self) -> None:
        try:
            payload = {
                "total": self._total,
                "ranges": self._ranges,
                "etag": self._etag,
                "segments": [s.to_dict() for s in self._segments],
            }
            self.repo.update_task(
                self.task_id,
                segments_json=json.dumps(payload),
                downloaded_bytes=int(sum(s.done for s in self._segments)),
                total_bytes=int(self._total),
                speed_bps=0,
            )
        except Exception:
            logger.exception("保存分段状态失败")

    # ---------------------------------------------------------- 收尾
    def _finalize(self) -> None:
        assert self._part_path is not None and self._final_path is not None
        actual_size = self._part_path.stat().st_size if self._part_path.exists() else 0
        expected = self._total

        if expected and actual_size < expected:
            self._error = f"文件大小不完整：期望 {expected} 字节，实际 {actual_size} 字节"
            self._finish_failed()
            return
        if expected and actual_size > expected:
            self._error = f"文件大小异常：期望 {expected} 字节，实际 {actual_size} 字节"
            self._finish_failed()
            return

        mode = (self.task.get("verify_mode") or "size").lower()
        expected_sha = (self.task.get("expected_sha256") or "").strip().lower()
        sha256 = None
        verify_result = "大小校验通过"
        if mode == "sha256" or expected_sha:
            self._set_state(TASK_RUNNING, message="正在校验 SHA-256")
            sha256 = self._compute_sha256(self._part_path)
            verify_result = f"SHA-256: {sha256}"
            if expected_sha:
                if sha256 != expected_sha:
                    self._error = f"SHA-256 校验不一致（期望 {expected_sha}，实际 {sha256}）"
                    self._finish_failed(sha256=sha256, verify_result=verify_result)
                    return
                verify_result = f"SHA-256 校验一致: {sha256}"

        destination = unique_path(self._final_path)
        try:
            os.replace(self._part_path, destination)
        except OSError:
            import shutil

            shutil.move(str(self._part_path), str(destination))
        self._final_path = destination

        elapsed = max(0.001, time.time() - self._started_at)
        avg_speed = actual_size / elapsed if self._started_at else 0
        self.repo.update_task(
            self.task_id,
            state=TASK_COMPLETED,
            downloaded_bytes=actual_size,
            total_bytes=expected or actual_size,
            speed_bps=0,
            error=None,
            finished_at=now_iso(),
            part_path=None,
            segments_json=None,
        )
        self._write_history("成功", verify_result, sha256, avg_speed, actual_size, str(destination))
        self._log(f"下载完成：{destination}（{actual_size} 字节）", "success")
        bus.emit(TOPIC_TASK_STATE, {"task_id": self.task_id, "state": TASK_COMPLETED})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": self.task_id})

    def _compute_sha256(self, path: Path) -> str:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    def _finish_paused(self, reason: str) -> None:
        self._persist_segments()
        self.repo.update_task(
            self.task_id,
            state=TASK_PAUSED,
            error=reason,
            speed_bps=0,
        )
        self._log(f"任务已暂停：{reason}", "warning")
        self._sync_session(TASK_PAUSED)
        bus.emit(TOPIC_TASK_STATE, {"task_id": self.task_id, "state": TASK_PAUSED, "error": reason})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": self.task_id})

    def _finish_failed(self, *, sha256: str | None = None, verify_result: str = "校验失败") -> None:
        self._persist_segments()
        self.repo.update_task(
            self.task_id,
            state=TASK_FAILED,
            error=self._error,
            speed_bps=0,
            finished_at=now_iso(),
        )
        part = self._part_path
        size = part.stat().st_size if part and part.exists() else 0
        elapsed = max(0.001, time.time() - self._started_at) if self._started_at else 1
        self._write_history(
            "失败", verify_result or (self._error or ""), sha256,
            size / elapsed if self._started_at else 0, size, str(part) if part else None,
        )
        self._log(f"下载失败：{self._error}", "error")
        bus.emit(TOPIC_TASK_STATE, {"task_id": self.task_id, "state": TASK_FAILED, "error": self._error})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": self.task_id})

    def _finish_cancelled(self) -> None:
        part = self._part_path
        if part and part.exists():
            try:
                part.unlink()
            except OSError:
                logger.warning("删除临时文件失败：%s", part)
        self.repo.update_task(
            self.task_id,
            state=TASK_CANCELLED,
            speed_bps=0,
            error="用户取消",
            downloaded_bytes=0,
            segments_json=None,
            finished_at=now_iso(),
            part_path=None,
        )
        started = self.task.get("started_at")
        self._write_history("已取消", "未完成", None, 0, 0, None, start_time=started)
        self._log("任务已取消", "warning")
        bus.emit(TOPIC_TASK_STATE, {"task_id": self.task_id, "state": TASK_CANCELLED})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": self.task_id})

    def _write_history(
        self,
        result: str,
        verify_result: str,
        sha256: str | None,
        avg_speed: float,
        size: int,
        save_path: str | None,
        start_time: str | None = None,
    ) -> None:
        try:
            task = self.repo.get_task(self.task_id) or self.task
            device = self.repo.get_device(task.get("device_id")) if task.get("device_id") else None
            self.repo.add_history({
                "task_id": self.task_id,
                "software_name": task.get("software_name") or Path(task.get("filename") or "").stem,
                "url": task.get("url"),
                "filename": task.get("filename"),
                "file_size": int(size or task.get("total_bytes") or 0),
                "start_time": start_time or task.get("started_at") or now_iso(),
                "end_time": now_iso(),
                "proxy_node_id": self.node.id,
                "proxy_label": self.node.display_url(),
                "exit_ip": task.get("exit_ip") or self.task.get("exit_ip"),
                "geo_summary": task.get("geo_summary") or self.task.get("geo_summary"),
                "device_id": task.get("device_id"),
                "device_name": (device or {}).get("name"),
                "session_id": task.get("session_id"),
                "install_state": task.get("install_state") or "none",
                "avg_speed_bps": float(avg_speed or 0),
                "result": result,
                "verify_result": verify_result,
                "sha256": sha256,
                "save_path": save_path,
                "req_region": " / ".join(
                    p for p in (task.get("req_country"), task.get("req_province"),
                                task.get("req_city"), task.get("req_district")) if p
                ) or None,
            })
            self._sync_session(result)
            bus.emit(TOPIC_TASK_UPDATED, {"history": True})
        except Exception:
            logger.exception("写入下载历史失败")

    # ---------------------------------------------------------- 辅助
    def _sync_session(self, download_state: str | None = None) -> None:
        """把任务状态、出口 IP、归属地同步到测试会话（用于统计与安装测试）。"""
        try:
            task = self.repo.get_task(self.task_id) or self.task
            session_id = task.get("session_id")
            if not session_id:
                return
            fields: dict[str, object] = {}
            if download_state:
                fields["download_state"] = download_state
            if task.get("exit_ip"):
                fields["exit_ip"] = task["exit_ip"]
            if task.get("geo_summary"):
                fields["geo_summary"] = task["geo_summary"]
            if fields:
                self.repo.update_session(session_id, **fields)
        except Exception:
            logger.exception("同步测试会话失败")

    def _set_state(self, state: str, message: str | None = None) -> None:
        self.repo.update_task(self.task_id, state=state)
        self._sync_session(state)
        bus.emit(TOPIC_TASK_STATE, {"task_id": self.task_id, "state": state, "message": message})
        bus.emit(TOPIC_TASK_UPDATED, {"task_id": self.task_id})

    def _log(self, message: str, level: str = "info") -> None:
        logger.info("[任务 %s] %s", self.task_id, message)
        bus.emit(TOPIC_TASK_LOG, {"task_id": self.task_id, "level": level, "message": message})
