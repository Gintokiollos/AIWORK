"""Base class for all desktop module views with uniform toolbar/shortcut hooks."""

from __future__ import annotations

import atexit
import warnings
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from ui.widgets.common import reveal_in_file_manager
from ui.workers import TaskWorker

# Hold references to cancelled workers that outlive wait() so Qt never aborts on QThread GC
_RETIRED_WORKERS: list[TaskWorker] = []


def wait_for_retired_workers(timeout_ms: int = 5000) -> None:
    """Cancel and await all retired background module workers before application shutdown."""
    for w in list(_RETIRED_WORKERS):
        try:
            if w.isRunning():
                w.request_cancel()
                w.wait(timeout_ms)
        except RuntimeError:
            pass
        if w in _RETIRED_WORKERS:
            _RETIRED_WORKERS.remove(w)


atexit.register(wait_for_retired_workers)


class BaseModuleView(QWidget):
    """Common interface for all 6 business module workspaces + auxiliary views."""

    status_message = Signal(str)
    count_summary = Signal(str)
    task_started = Signal(object)  # TaskWorker
    task_finished = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._active_worker: Optional[TaskWorker] = None
        self._last_output_path: Optional[Path] = None
        self._last_count_summary: str = "資料筆數：-"

    def emit_count_summary(self, text: str) -> None:
        self._last_count_summary = text
        self.count_summary.emit(text)

    def on_activated(self) -> None:
        """Called when user switches to this module so status bar count stays synced."""
        self.count_summary.emit(self._last_count_summary)

    def on_font_changed(self, font_pt: int) -> None:
        """Called when global font size changes so tables adapt cleanly without clipping."""
        pass

    def on_config_changed(self) -> None:
        """Called when global AppConfig (company, currency, AI/video keys) is updated in Settings."""
        pass

    def _retire_worker(self, worker: Optional[TaskWorker], wait_ms: int = 2000) -> None:
        if worker is None:
            return
        if worker.isRunning():
            worker.request_cancel()
            worker.wait(wait_ms)
        if worker.isRunning():
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                for sig in (worker.finished_ok, worker.failed, worker.finished):
                    try:
                        sig.disconnect()
                    except (RuntimeError, TypeError):
                        pass
            worker.setParent(None)
            _RETIRED_WORKERS.append(worker)
            worker.finished.connect(
                lambda w=worker: _RETIRED_WORKERS.remove(w) if w in _RETIRED_WORKERS else None
            )

    def stop_active_worker(self, wait_ms: int = 2500) -> None:
        """Gracefully request cancel and wait for any running view-level worker thread."""
        worker = self._active_worker
        self._active_worker = None
        self._retire_worker(worker, wait_ms=wait_ms)

    def run_in_background(
        self,
        fn: Callable,
        *args,
        on_success: Callable,
        on_error: Optional[Callable[[str], None]] = None,
        on_cancel: Optional[Callable[[], None]] = None,
        pass_callbacks: bool = True,
        **kwargs,
    ) -> TaskWorker:
        if self._active_worker is not None:
            old_worker = self._active_worker
            self._active_worker = None
            self._retire_worker(old_worker, wait_ms=2000)

        worker = TaskWorker(fn, *args, pass_callbacks=pass_callbacks, **kwargs)
        self._active_worker = worker
        worker.finished_ok.connect(on_success)
        if on_error:
            worker.failed.connect(on_error)
        if on_cancel:
            worker.cancelled.connect(on_cancel)
        worker.finished.connect(self.task_finished.emit)
        self.task_started.emit(worker)
        worker.start()
        return worker

    def cancel_current_task(self) -> None:
        if self._active_worker and self._active_worker.isRunning():
            self._active_worker.request_cancel()
            self.status_message.emit("正在取消目前背景任務…")

    # Standard toolbar / menu hooks (overridden by concrete views)
    def on_import_action(self) -> None:
        pass

    def on_load_sample_data(self) -> None:
        pass

    def on_run_action(self) -> None:
        pass

    def on_export_action(self) -> None:
        pass

    def on_save_draft(self) -> None:
        self.status_message.emit("目前頁面無需額外存檔或已自動同步草稿。")

    def on_refresh(self) -> None:
        pass

    def reset_layout(self) -> None:
        pass

    def open_output_folder(self, fallback_dir: Path) -> None:
        target = self._last_output_path if (self._last_output_path and self._last_output_path.exists()) else fallback_dir
        reveal_in_file_manager(target)
