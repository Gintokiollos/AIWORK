"""Unit tests for clickable local file/folder links in AI replies."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.workspace_memory import WorkspaceMemoryService
from ui.widgets.common import linkify_local_paths_markdown, open_local_or_web_link


def test_linkify_local_paths_markdown_converts_windows_paths() -> None:
    raw = r"報價單在 D:\work\AI\exports\報價單.docx，資料夾在 C:\Users\demo\docs。"
    linked = linkify_local_paths_markdown(raw)
    assert "file:///D:/work/AI/exports/" in linked
    assert "file:///C:/Users/demo/docs" in linked
    assert "點擊開啟位置" in linked


def test_open_local_or_web_link_calls_reveal_for_existing_file(tmp_path: Path, monkeypatch) -> None:
    f = tmp_path / "sample.txt"
    f.write_text("hi", encoding="utf-8")
    opened: list[str] = []
    monkeypatch.setattr("ui.widgets.common.reveal_in_file_manager", lambda p: opened.append(str(p)))

    from PySide6.QtCore import QUrl

    uri = QUrl.fromLocalFile(str(f)).toString()
    assert open_local_or_web_link(uri) is True
    assert len(opened) == 1
    assert Path(opened[0]).resolve() == f.resolve()


def test_workspace_butler_returns_clickable_folder_paths(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "links.db")
    cfg = AppConfig(ai_mode="mock")
    mem = WorkspaceMemoryService(db, LLMAdapter(cfg), cfg)
    ans = mem.ask_workspace("請問輸出資料夾和歸檔文件位置在哪裡？")
    linked = linkify_local_paths_markdown(ans)
    assert "file:///" in linked
    assert "點擊開啟位置" in linked
