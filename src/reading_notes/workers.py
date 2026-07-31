from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal, Slot


LOGGER = logging.getLogger(__name__)


class WorkerSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(str)
    progress = Signal(str)


class FunctionWorker(QRunnable):
    def __init__(self, function: Callable[[], Any]) -> None:
        super().__init__()
        self.function = function
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.function()
        except Exception as exc:
            LOGGER.exception("后台任务执行失败")
            self.signals.failed.emit(str(exc))
        else:
            self.signals.succeeded.emit(result)


class ProgressWorker(QRunnable):
    def __init__(self, function: Callable[[Callable[[str], None]], Any]) -> None:
        super().__init__()
        self.function = function
        self.signals = WorkerSignals()

    @Slot()
    def run(self) -> None:
        try:
            result = self.function(self.signals.progress.emit)
        except Exception as exc:
            LOGGER.exception("流式后台任务执行失败")
            self.signals.failed.emit(str(exc))
        else:
            self.signals.succeeded.emit(result)
