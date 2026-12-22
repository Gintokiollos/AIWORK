"""Background QThread worker with progress reporting and cooperative cancellation."""

from __future__ import annotations

import threading
from typing import Any, Callable

from PySide6.QtCore import QThread, Signal


class TaskWorker(QThread):
    """Runs a blocking callable off the Qt UI thread with progress and cancel support."""

    progress = Signal(int, int, str)  # current, total, message
    finished_ok = Signal(object)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(
        self,
        fn: Callable[..., Any],
        *args: Any,
        pass_callbacks: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs
        self._pass_callbacks = pass_callbacks
        self._cancel_event = threading.Event()

    def request_cancel(self) -> None:
        self._cancel_event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._cancel_event.is_set()

    def run(self) -> None:
        try:
            kwargs = dict(self._kwargs)
            if self._pass_callbacks:
                kwargs["progress_cb"] = self._emit_progress
                kwargs["cancel_check"] = self._cancel_event.is_set
            result = self._fn(*self._args, **kwargs)
            if self._cancel_event.is_set():
                self.cancelled.emit()
            else:
                self.finished_ok.emit(result)
        except InterruptedError:
            self.cancelled.emit()
        except Exception as exc:
            self.failed.emit(str(exc))

    def _emit_progress(self, current: int, total: int, message: str) -> None:
        self.progress.emit(current, total, message)
