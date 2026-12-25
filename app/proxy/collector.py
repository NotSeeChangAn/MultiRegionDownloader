"""公开代理源采集模块。

仅从公开、允许访问的代理列表仓库采集；采集到的条目只作为「候选」，
地区信息一律以实际出口 IP 的检测结果为准，绝不采信来源标签。
"""
from __future__ import annotations

import logging
import threading
from typing import Callable

import httpx

from app.config import PROTOCOLS, USER_AGENT
from app.database.repository import DuplicateNodeError, Repository
from app.proxy.model import ProxyNode
from app.proxy.parser import ParsedProxy, parse_many
from app.proxy.tester import ProxyTester
from app.utils.events import TOPIC_COLLECTOR, bus
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)

MAX_SOURCE_BYTES = 4 * 1024 * 1024


class ProxyCollector:
    def __init__(self, repo: Repository, tester: ProxyTester) -> None:
        self.repo = repo
        self.tester = tester
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------ 抓取
    def fetch_source(self, source: dict) -> tuple[list[ParsedProxy], str | None]:
        url = source["url"]
        hint = (source.get("protocol_hint") or "mixed").lower()
        default_protocol = hint if hint in PROTOCOLS else "http"
        try:
            with httpx.Client(
                timeout=httpx.Timeout(20.0, connect=10.0),
                # 默认不沿用系统代理（避免采集结果被本机代理污染）；可在设置里开启
                trust_env=self.repo.get_bool("collector_trust_env", False),
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT},
            ) as client:
                with client.stream("GET", url) as response:
                    if response.status_code >= 400:
                        return [], f"HTTP {response.status_code}"
                    chunks: list[bytes] = []
                    size = 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_SOURCE_BYTES:
                            break
                        chunks.append(chunk)
                    text = b"".join(chunks).decode("utf-8", errors="replace")
        except Exception as exc:
            return [], f"抓取失败：{exc}"

        lines = [line for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]
        valid, errors = parse_many(lines, default_protocol)
        logger.info("来源 %s：解析 %d 行，有效 %d，格式错误 %d", source["name"], len(lines), len(valid), len(errors))
        return valid, None

    # ------------------------------------------------------------ 采集
    def collect(
        self,
        *,
        test_after_fetch: bool | None = None,
        max_candidates: int | None = None,
        progress: Callable[[str], None] | None = None,
    ) -> dict:
        self._stop.clear()
        max_candidates = max_candidates or self.repo.get_int("collector_max_candidates", 80)
        if test_after_fetch is None:
            test_after_fetch = self.repo.get_bool("collector_test_after_fetch", True)

        def notify(message: str, level: str = "info") -> None:
            bus.emit(TOPIC_COLLECTOR, {"level": level, "message": message})
            if progress:
                progress(message)

        stats = {"sources": 0, "parsed": 0, "added": 0, "skipped": 0, "tested": 0, "ok": 0, "failed": 0, "errors": []}
        added_nodes: list[ProxyNode] = []

        for source in self.repo.list_sources():
            if self._stop.is_set():
                break
            if not source["enabled"]:
                continue
            stats["sources"] += 1
            notify(f"正在采集：{source['name']}")
            parsed, error = self.fetch_source(source)
            if error:
                stats["errors"].append(f"{source['name']}：{error}")
                self.repo.mark_source_fetch(source["id"], 0, f"失败：{error}")
                notify(f"{source['name']} 采集失败：{error}", "error")
                continue

            stats["parsed"] += len(parsed)
            source_added = 0
            for item in parsed:
                if self._stop.is_set() or len(added_nodes) >= max_candidates:
                    break
                if self.repo.find_node_by_endpoint(item.host, item.port, item.protocol):
                    stats["skipped"] += 1
                    continue
                node = ProxyNode(
                    name=f"{item.host}:{item.port}",
                    host=item.host, port=item.port, protocol=item.protocol,
                    username=item.username, password=item.password,
                    is_manual=0, source_id=source["id"],
                    created_at=now_iso(), updated_at=now_iso(),
                )
                try:
                    node.id = self.repo.add_node(node)
                except DuplicateNodeError:
                    stats["skipped"] += 1
                    continue
                added_nodes.append(node)
                source_added += 1
            stats["added"] += source_added
            self.repo.mark_source_fetch(source["id"], source_added, "成功")
            notify(f"{source['name']}：新增 {source_added} 个候选节点")

        if added_nodes and test_after_fetch and not self._stop.is_set():
            notify(f"开始检测 {len(added_nodes)} 个新增候选节点（检测真实出口 IP 与归属地）")
            batch = self.tester.test_many(
                added_nodes,
                concurrency=self.repo.get_int("proxy_test_concurrency", 16),
            )
            stats["tested"] = batch.total
            stats["ok"] = batch.ok
            stats["failed"] = batch.failed
        notify(
            f"采集结束：新增 {stats['added']}，跳过重复 {stats['skipped']}，"
            f"检测 {stats['tested']}，可用 {stats['ok']}，失败 {stats['failed']}",
            "success" if stats["added"] else "warning",
        )
        bus.emit(TOPIC_COLLECTOR, {"done": True, "stats": stats})
        return stats
