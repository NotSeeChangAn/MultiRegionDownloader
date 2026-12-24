"""后台任务辅助：把阻塞操作放到线程里，结果通过 Qt 信号回到主线程。"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Any

from PySide6.QtCore import QObject, Signal

logger = logging.getLogger(__name__)


class AsyncRunner(QObject):
    succeeded = Signal(object)
    failed = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._thread: threading.Thread | None = None

    def start(self, func: Callable[..., Any], *args, **kwargs) -> None:
        if self._thread and self._thread.is_alive():
            logger.debug("上一个后台任务仍在执行，忽略重复请求")
            return

        def worker() -> None:
            try:
                result = func(*args, **kwargs)
            except Exception as exc:
                logger.exception("后台任务失败")
                self.failed.emit(str(exc))
                return
            self.succeeded.emit(result)

        self._thread = threading.Thread(target=worker, daemon=True)
        self._thread.start()

    @property
    def busy(self) -> bool:
        return bool(self._thread and self._thread.is_alive())
