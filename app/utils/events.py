"""核心层与界面层之间的解耦事件总线。

核心逻辑（下载引擎、代理检测等）运行在工作线程中，通过本总线广播事件；
界面层订阅后转换为 Qt 信号（Qt 信号跨线程发射会自动排队到主线程）。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

logger = logging.getLogger(__name__)

Subscriber = Callable[[str, dict], None]


@dataclass
class EventBus:
    _subscribers: list[Subscriber] = field(default_factory=list)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def subscribe(self, callback: Subscriber) -> None:
        with self._lock:
            if callback not in self._subscribers:
                self._subscribers.append(callback)

    def unsubscribe(self, callback: Subscriber) -> None:
        with self._lock:
            if callback in self._subscribers:
                self._subscribers.remove(callback)

    def emit(self, topic: str, payload: dict[str, Any] | None = None) -> None:
        payload = payload or {}
        with self._lock:
            subscribers = list(self._subscribers)
        for callback in subscribers:
            try:
                callback(topic, payload)
            except Exception:  # 单个订阅者异常不能影响其它订阅者与工作线程
                logger.exception("事件订阅者处理失败：topic=%s", topic)


bus = EventBus()

# 事件主题
TOPIC_TASK_UPDATED = "task.updated"        # payload: task_id
TOPIC_TASK_PROGRESS = "task.progress"      # payload: task_id, 以及进度字段
TOPIC_TASK_STATE = "task.state"            # payload: task_id, state, error
TOPIC_TASK_LOG = "task.log"                # payload: task_id, level, message
TOPIC_NODE_UPDATED = "node.updated"        # payload: node_id 或批量 ids
TOPIC_HISTORY_UPDATED = "history.updated"
TOPIC_STATS_UPDATED = "stats.updated"
TOPIC_COLLECTOR = "collector.message"      # payload: level, message
TOPIC_SETTINGS = "settings.changed"
