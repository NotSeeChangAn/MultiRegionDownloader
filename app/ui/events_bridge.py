"""把核心事件总线桥接到 Qt 信号（工作线程 → 主线程安全）。"""
from __future__ import annotations

from PySide6.QtCore import QObject, Signal

from app.utils.events import bus


class EventBridge(QObject):
    taskUpdated = Signal(dict)
    taskProgress = Signal(dict)
    taskState = Signal(dict)
    taskLog = Signal(dict)
    nodeUpdated = Signal(dict)
    historyUpdated = Signal(dict)
    statsUpdated = Signal(dict)
    collectorMessage = Signal(dict)
    settingsChanged = Signal(dict)

    def __init__(self) -> None:
        super().__init__()
        bus.subscribe(self._handle)

    def _handle(self, topic: str, payload: dict) -> None:
        mapping = {
            "task.updated": self.taskUpdated,
            "task.progress": self.taskProgress,
            "task.state": self.taskState,
            "task.log": self.taskLog,
            "node.updated": self.nodeUpdated,
            "history.updated": self.historyUpdated,
            "stats.updated": self.statsUpdated,
            "collector.message": self.collectorMessage,
            "settings.changed": self.settingsChanged,
        }
        signal = mapping.get(topic)
        if signal is not None:
            signal.emit(payload or {})
