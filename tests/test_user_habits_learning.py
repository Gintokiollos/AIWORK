"""Unit tests for the Cross-Module Persistent User Habit & Self-Learning Engine."""

from __future__ import annotations

from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.doc_organizer import DocOrganizerService
from services.inventory_service import InventoryService
from services.workspace_memory import WorkspaceMemoryService


def test_teach_habit_and_global_llm_injection(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "habits.db")
    captured: list[tuple[str, str]] = []

    def _fake_caller(sys_prompt: str, usr_prompt: str) -> str:
        captured.append((sys_prompt, usr_prompt))
        return "OK"

    cfg = AppConfig(ai_mode="mock", company_name="測試清潔工程有限公司", default_currency="MOP")
    llm = LLMAdapter(cfg, raw_caller=_fake_caller)
    mem = WorkspaceMemoryService(db, llm, cfg)
    llm.set_habit_context_provider(mem.build_habit_prompt_block)

    # 1. Explicit teaching via AI Butler chat box
    reply = mem.ask_workspace("記住：以後報價摘要一律用三點條列，幣別預設 MOP")
    assert "已永久記住您的習慣" in reply

    habits = mem.list_habits()
    assert len(habits) == 1
    assert habits[0]["source"] == "user"
    assert habits[0]["domain"] == "quote"
    assert "三點條列" in habits[0]["instruction"]

    # 2. Verify global injection works in both complete_text() and chat()
    assert llm.complete_text("你是報價助手", "幫我寫摘要") == "OK"
    assert llm.chat("你是物資助手", "查庫存") == "OK"
    assert len(captured) == 2
    for sys_p, _ in captured:
        assert "已學習的使用者習慣與公司偏好" in sys_p
        assert "三點條列" in sys_p

    # 3. Verify deletion removes habit cleanly from future prompts
    mem.delete_habit(habits[0]["habit_id"])
    assert mem.list_habits() == []
    captured.clear()
    llm.chat("你是物資助手", "查庫存")
    assert "三點條列" not in captured[0][0]


def test_implicit_behavior_learning_across_modules(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "implicit.db")
    cfg = AppConfig(ai_mode="mock", company_name="天誠物業", default_currency="HKD")
    llm = LLMAdapter(cfg)
    mem = WorkspaceMemoryService(db, llm, cfg)

    # 1. Inventory dialogue automatically records unit & location habits
    inv = InventoryService(db, llm, csv_path=tmp_path / "inv.csv")
    inv.process_dialogue("剛進貨 20 桶漂白水放總倉")
    inv.process_dialogue("剛進貨 10 桶漂白水放總倉")  # repeat increments hit_count

    habits = db.list_user_habits(domain="inventory")
    bleach_h = [h for h in habits if "漂白水" in h["instruction"]]
    assert len(bleach_h) == 1
    assert bleach_h[0]["hit_count"] == 2
    assert "桶" in bleach_h[0]["instruction"]
    assert "總倉" in bleach_h[0]["instruction"]

    # 2. Conversational doc organizer automatically records archive folder routing habits
    src_dir = tmp_path / "docs_in"
    out_dir = tmp_path / "docs_out"
    src_dir.mkdir()
    f1 = src_dir / "皇朝大廈_報價單.txt"
    f1.write_text("皇朝大廈清潔報價", encoding="utf-8")
    doc_svc = DocOrganizerService(llm, db)
    res = doc_svc.execute_nl_organize_command("把含皇朝的文件複製到 皇朝專案", [f1], out_dir)
    assert res["ok"] is True

    doc_habits = db.list_user_habits(domain="doc")
    assert any("皇朝專案" in h["instruction"] for h in doc_habits)

    # 3. Workspace memory learn_from_workspace includes total habit count
    snap = mem.learn_from_workspace()
    assert snap["counts"]["habits"] >= 2
    block = mem.build_habit_prompt_block()
    assert "漂白水" in block
    assert "皇朝專案" in block
