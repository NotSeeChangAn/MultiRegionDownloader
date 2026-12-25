"""代理节点连通性 / 真实出口 IP 检测（支持并发批量检测）。"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Callable, Iterable

from app.core.region import RegionQuery, match_geo
from app.core.verify import ExitVerifier, Verification
from app.database.repository import Repository
from app.proxy.model import ProxyNode, TestResult
from app.utils.events import TOPIC_NODE_UPDATED, bus
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int, ProxyNode, Verification], None]


@dataclass
class BatchStats:
    total: int = 0
    ok: int = 0
    failed: int = 0
    transparent: int = 0
    elapsed: float = 0.0


class ProxyTester:
    def __init__(self, repo: Repository, verifier: ExitVerifier) -> None:
        self.repo = repo
        self.verifier = verifier
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def reset(self) -> None:
        self._stop.clear()

    def test_node(self, node: ProxyNode, query: RegionQuery | None = None,
                  persist: bool = True, timeout: float | None = None) -> Verification:
        result = self.verifier.verify_node(node, query, timeout=timeout)
        if result.ok:
            logger.info(
                "节点可用 %s，出口 IP %s（%s），延迟 %sms%s",
                node.display_url(), result.exit_ip, result.geo_text(), result.latency_ms,
                "，疑似透明代理" if result.transparent else "",
            )
        else:
            logger.info("节点不可用 %s：%s", node.display_url(), result.error)

        if persist and node.id:
            self.repo.save_test_result(
                node.id,
                TestResult(
                    ok=result.ok,
                    exit_ip=result.exit_ip,
                    latency_ms=result.latency_ms,
                    error=result.error or result.warning,
                    transparent=result.transparent,
                    leak_headers=result.leak_headers,
                    geo=result.geo,
                    checked_at=now_iso(),
                ),
            )
            bus.emit(TOPIC_NODE_UPDATED, {"node_id": node.id})
        return result

    def test_many(self, nodes: Iterable[ProxyNode], concurrency: int | None = None,
                  progress: ProgressCallback | None = None,
                  query: RegionQuery | None = None) -> BatchStats:
        node_list = list(nodes)
        concurrency = max(1, concurrency or self.repo.get_int("proxy_test_concurrency", 16))
        stats = BatchStats(total=len(node_list))
        started = time.perf_counter()
        done = 0
        lock = threading.Lock()

        def worker(node: ProxyNode) -> Verification:
            if self._stop.is_set():
                return Verification(False, error="已取消")
            return self.test_node(node, query)

        with ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="proxy-test") as pool:
            futures = {pool.submit(worker, node): node for node in node_list}
            # 按「完成顺序」回收结果：某个节点慢不会拖住整体进度回调
            for future in as_completed(futures):
                node = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # 单个节点异常不影响批次
                    logger.exception("节点检测异常：%s", node.display_url())
                    result = Verification(False, error=str(exc))
                with lock:
                    done += 1
                    if result.ok:
                        stats.ok += 1
                        if result.transparent:
                            stats.transparent += 1
                    else:
                        stats.failed += 1
                    if progress:
                        progress(done, stats.total, node, result)
        stats.elapsed = time.perf_counter() - started
        logger.info(
            "批量检测完成：共 %d，可用 %d，失败 %d，疑似透明 %d，耗时 %.1fs",
            stats.total, stats.ok, stats.failed, stats.transparent, stats.elapsed,
        )
        bus.emit(TOPIC_NODE_UPDATED, {"batch": True})
        return stats
