"""Desktop application entry point for Company AI Workbench (zero-CMD GUI safe)."""

from __future__ import annotations

import multiprocessing
import os
import sys

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from ui.main_window import MainWindow
from ui.theme import DEFAULT_FONT_PT, apply_app_theme


def _ensure_gui_streams() -> None:
    """In PyInstaller --windowed builds on Windows, stdout/stderr are None; bind to devnull safely."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def main() -> int:
    multiprocessing.freeze_support()
    _ensure_gui_streams()
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("AIWORK.DesktopWorkbench")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("企業多模態 AI 桌面工作台")
    apply_app_theme(app, dark=False, font_pt=DEFAULT_FONT_PT)

    config = AppConfig.load()
    window = MainWindow(config=config)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
