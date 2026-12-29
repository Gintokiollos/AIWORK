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

    start_minimized = "--minimized" in sys.argv
    config = AppConfig.load()
    window = MainWindow(config=config)
    if start_minimized and window.has_system_tray():
        app.setQuitOnLastWindowClosed(False)
        window.show_tray_notification(
            "AIWORK 已在背景自動啟動",
            "每日標書定時巡查與手機打卡待命中，雙擊右下角圖示可開啟視窗。",
        )
    else:
        if window.has_system_tray():
            app.setQuitOnLastWindowClosed(False)
        window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
