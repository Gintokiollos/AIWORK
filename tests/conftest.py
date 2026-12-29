"""Pytest fixtures providing isolated temporary SQLite DB, Mock AppConfig, and reproducible test_data."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.paths import get_test_data_dir
from scripts.generate_test_data import generate_all


@pytest.fixture(scope="session", autouse=True)
def ensure_test_data() -> Path:
    os.environ["AI_MODE"] = "mock"
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    generate_all()
    return get_test_data_dir()


@pytest.fixture
def mock_config() -> AppConfig:
    return AppConfig(
        ai_mode="mock",
        llm_base_url="",
        llm_api_key="",
        llm_model_name="mock-model",
        company_name="測試企業科技有限公司",
        default_tax_rate=0.05,
    )


@pytest.fixture
def temp_db(tmp_path: Path) -> WorkbenchDB:
    return WorkbenchDB(db_path=tmp_path / "test_workbench.db")


@pytest.fixture
def mock_llm(mock_config: AppConfig) -> LLMAdapter:
    return LLMAdapter(mock_config)


@pytest.fixture(autouse=True)
def cleanup_qt_top_level_widgets():
    """Dispose any leaked Qt top-level windows after each test so QApplication.setStyleSheet never repolishes zombies."""
    yield
    try:
        from PySide6.QtCore import QEvent
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        if app is not None:
            for w in list(app.topLevelWidgets()):
                try:
                    w.close()
                    w.deleteLater()
                except Exception:
                    pass
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.processEvents()
    except Exception:
        pass
