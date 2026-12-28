"""Unit & UI tests for Cleaning Inventory (dialogue + CSV), Conversational Doc Organizer Tools, and Workspace Self-Learning."""

from __future__ import annotations

import csv
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.doc_organizer import DocOrganizerService
from services.inventory_service import InventoryService
from services.workspace_memory import WorkspaceMemoryService
from ui.views.inventory_view import InventoryView


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_cleaning_inventory_dialogue_csv_sync_and_ui(tmp_path: Path):
    app = _qapp()
    db = WorkbenchDB(tmp_path / "inv.db")
    csv_p = tmp_path / "cleaning_inventory.csv"
    svc = InventoryService(db, llm=None, csv_path=csv_p)

    # 1. Natural language intake of 3 cleaning supplies
    items, out_csv, msg = svc.process_dialogue("剛進貨 20 瓶漂白水、15 支拖把、30 卷大垃圾袋放總倉")
    assert len(items) == 3
    assert out_csv.exists()
    assert "漂白水" in msg and "拖把" in msg

    # 2. Natural language checkout & stocktake
    out_items, _, _ = svc.process_dialogue("皇朝廣場領用 5 瓶漂白水")
    assert len(out_items) == 1 and out_items[0]["quantity"] == 15.0

    set_items, _, _ = svc.process_dialogue("盤點拖把剩 3 支")
    assert len(set_items) == 1 and set_items[0]["quantity"] == 3.0

    # 3. Auto-synced CSV contains all items and flags low-stock item (拖把 3 <= 5)
    rows = list(csv.reader(csv_p.open("r", encoding="utf-8-sig")))
    assert rows[0][1] == "品名"
    by_name = {r[1]: r for r in rows[1:]}
    assert by_name["漂白水"][3] == "15"
    assert by_name["拖把"][3] == "3" and by_name["拖把"][6] == "庫存偏低"
    assert by_name["大垃圾袋"][3] == "30" and by_name["大垃圾袋"][7] == "總倉"

    # 4. InventoryView renders cleanly
    view = InventoryView(svc)
    try:
        view.show()
        app.processEvents()
        assert view.table.rowCount() == 3
        assert view.log_table.rowCount() >= 5
    finally:
        view.close()


def test_doc_organizer_conversational_preset_tools_and_sandbox(tmp_path: Path):
    db = WorkbenchDB(tmp_path / "doc_agent.db")
    cfg = AppConfig(ai_mode="mock")
    svc = DocOrganizerService(LLMAdapter(cfg), db)

    src_dir = tmp_path / "incoming"
    src_dir.mkdir()
    f_pdf = src_dir / "皇朝大廈_報價單.pdf"
    f_doc = src_dir / "氹仔物業_清潔合約.txt"
    f_pdf.write_bytes(b"%PDF-1.4 dummy")
    f_doc.write_text("氹仔物業清潔合約", encoding="utf-8")
    target_root = tmp_path / "archive_out"

    # 1. Copy matching keyword files to subfolder
    res_copy = svc.execute_nl_organize_command(
        "把含皇朝的文件複製到 皇朝專案",
        [f_pdf, f_doc],
        target_root,
    )
    assert res_copy["ok"] is True
    assert "copy_files" in res_copy["tools"]
    assert (target_root / "皇朝專案" / f_pdf.name).exists()
    assert f_pdf.exists()  # original preserved on copy

    # 2. Move matching extension files to subfolder (with path-traversal attempt safely neutralized)
    res_move = svc.execute_nl_organize_command(
        "把所有 PDF 移到 ../../2026報價",
        [f_pdf, f_doc],
        target_root,
    )
    assert res_move["ok"] is True
    assert "move_files" in res_move["tools"]
    assert not f_pdf.exists()  # moved from source
    moved_dest = Path(res_move["actions"][0]["dest"]).resolve()
    assert target_root.resolve() in moved_dest.parents


def test_workspace_memory_self_learning_across_all_modules(tmp_path: Path):
    db = WorkbenchDB(tmp_path / "memory.db")
    cfg = AppConfig(ai_mode="mock", company_name="澳門天誠清潔物業", industry_profile="cleaning")
    inv = InventoryService(db, csv_path=tmp_path / "inv.csv")
    inv.process_dialogue("盤點玻璃清潔劑剩 2 瓶放總倉")
    db.add_field_dispatch({
        "task_date": "2026-12-28",
        "time_slot": "09:00-12:00",
        "site_name": "皇朝廣場 A 座",
        "service_item": "深層清潔",
        "assignee_name": "陳秀英",
        "status": "待驗收",
    })
    db.upsert_cctv_camera({
        "name": "CAM-01 正門",
        "ip_address": "192.168.1.101",
        "stream_url": "demo://cam-01",
    })

    mem = WorkspaceMemoryService(db, LLMAdapter(cfg), cfg)
    snap = mem.learn_from_workspace()
    assert snap["counts"]["inventory"] == 1
    assert snap["counts"]["low_stock"] == 1
    assert snap["counts"]["dispatches"] == 1
    assert snap["counts"]["pending_review"] == 1
    assert snap["counts"]["cameras"] == 1
    assert len(db.list_workspace_memory()) >= 5

    ans_inv = mem.ask_workspace("目前有哪些清潔物資庫存偏低需要補貨？")
    assert "玻璃清潔劑" in ans_inv and "2" in ans_inv

    ans_all = mem.ask_workspace("幫我總結目前公司所有數據")
    assert "物資" in ans_all and "皇朝廣場" in ans_all and "監控鏡頭 1 支" in ans_all
