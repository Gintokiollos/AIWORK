"""Desktop application entry point for Company AI Workbench."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from ui.main_window import MainWindow
from ui.theme import DEFAULT_FONT_PT, apply_app_theme


def main() -> int:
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
