"""Regression tests for bugs found during blind multi-subagent QA."""

from __future__ import annotations

import base64
import http.server
import math
import os
import threading
import zipfile
from pathlib import Path

import openpyxl
import pytest

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.updater import ReleaseInfo, download_update_package
from core.web_search_adapter import WebSearchAdapter
from services.ai_search_service import AISearchService
from services.cctv_wall import grab_single_http_jpeg
from services.doc_organizer import DocOrganizerService
from services.hr_service import HRService
from services.inventory_service import InventoryService, parse_inventory_dialogue_deterministic
from services.knowledge_base import KnowledgeBaseService
from services.quote_generator import QuoteDraft, QuoteGeneratorService, QuoteLineItem
from ui.views.hr_view import _LeaveDialog


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    return app if app is not None else QApplication([])


def test_kb_import_preserves_access_role_and_raw_zip_dedup(
    mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    db1 = WorkbenchDB(tmp_path / "kb1.db")
    kb1 = KnowledgeBaseService(db1, mock_llm)
    secret_f = tmp_path / "finance_secret.txt"
    secret_f.write_text("財務機密代號：FINANCE_TOP_SECRET_999 僅限財務部查閱。", encoding="utf-8")
    kb1.index_files([(secret_f, "finance")])

    pkg = tmp_path / "export_kb.zip"
    kb1.export_kb_package(pkg)

    db2 = WorkbenchDB(tmp_path / "kb2.db")
    kb2 = KnowledgeBaseService(db2, mock_llm)
    kb2.import_kb_package(pkg)

    # Public role MUST NOT see finance-restricted doc after import
    ans_pub = kb2.ask("FINANCE_TOP_SECRET_999", user_role="public")
    assert ans_pub.has_sufficient_evidence is False
    ans_fin = kb2.ask("FINANCE_TOP_SECRET_999", user_role="finance")
    assert ans_fin.has_sufficient_evidence is True

    # Raw zip import uses stable virtual source_path and deduplicates on re-import
    raw_zip = tmp_path / "raw_docs.zip"
    with zipfile.ZipFile(raw_zip, "w") as zf:
        zf.writestr("guide.txt", "產品安裝手冊標準流程說明。")
    kb2.import_kb_package(raw_zip)
    kb2.import_kb_package(raw_zip)
    guide_docs = [d for d in db2.list_kb_documents() if d["filename"] == "guide.txt"]
    assert len(guide_docs) == 1
    assert "#guide.txt" in str(guide_docs[0]["source_path"])


def test_quote_template_summary_rows_and_no_summary_extra_rows(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = QuoteDraft(
        quote_no="Q-TEST-01",
        created_at="2026-12-30",
        company_name="三三德久",
        customer_name="澳門客戶",
        valid_until="2026-12-31",
        currency="MOP",
        items=[
            QuoteLineItem(
                raw_query="感測器",
                sku="IAQS-1",
                product_name="室內空氣品質感測器",
                qty=2,
                unit="台",
                unit_price=2000.0,
                discount_rate=0.1,
                line_total=3600.0,
            )
        ],
        subtotal=4000.0,
        discount_total=400.0,
        net_total=3600.0,
        tax_total=180.0,
        grand_total=3780.0,
    )

    # 1. Template with 原價合計 + 稅額合計 + 含稅總計
    tpl1 = tmp_path / "tpl_summary.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["品名", "數量", "單價", "金額"])
    ws.append(["舊品項", 1, 100, 100])
    ws.append(["原價合計", "", "", 100])
    ws.append(["稅額合計", "", "", 5])
    ws.append(["含稅總計", "", "", 105])
    wb.save(tpl1)

    out1 = svc.export_quote_from_template(draft, tpl1, output_dir=tmp_path)
    wb_out = openpyxl.load_workbook(out1)
    ws_out = wb_out.active
    vals = {str(ws_out.cell(r, 1).value): ws_out.cell(r, 4).value for r in range(1, ws_out.max_row + 1)}
    assert vals["原價合計"] == 4000.0
    assert vals["稅額合計"] == 180.0
    assert vals["含稅總計"] == 3780.0

    # 2. Template with NO summary row and 3 sample rows -> leftover sample rows deleted
    tpl2 = tmp_path / "tpl_nosum.xlsx"
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.append(["品名", "數量", "單價", "金額"])
    ws2.append(["舊範例A", 1, 100, 100])
    ws2.append(["舊範例B", 1, 200, 200])
    ws2.append(["舊範例C", 1, 300, 300])
    wb2.save(tpl2)

    out2 = svc.export_quote_from_template(draft, tpl2, output_dir=tmp_path)
    wb2_out = openpyxl.load_workbook(out2)
    ws2_out = wb2_out.active
    assert ws2_out.max_row == 2
    assert "舊範例B" not in str(ws2_out.cell(2, 1).value)


def test_inventory_mixed_clauses_case_insensitive_and_non_finite_guard(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    parsed1 = parse_inventory_dialogue_deterministic("進貨 10 瓶漂白水，盤點拖把剩 5 支")
    modes1 = {e["name"]: e["mode"] for e in parsed1}
    assert modes1["漂白水"] == "in"
    assert modes1["拖把"] == "set"

    parsed2 = parse_inventory_dialogue_deterministic("進貨 10 瓶漂白水，皇朝廣場領用 3 瓶酒精")
    modes2 = {e["name"]: e["mode"] for e in parsed2}
    assert modes2["漂白水"] == "in"
    assert modes2["酒精"] == "out"

    svc = InventoryService(temp_db, mock_llm, csv_path=tmp_path / "inv.csv")
    svc.process_dialogue("進貨 10 個 LED燈泡放總倉")
    svc.process_dialogue("領用 3 個 led燈泡")
    items = temp_db.list_inventory_items()
    assert len(items) == 1
    assert items[0]["name"] == "LED燈泡"
    assert items[0]["quantity"] == 7.0

    with pytest.raises(ValueError):
        temp_db.adjust_inventory_item("漂白水", delta=float("inf"))
    with pytest.raises(ValueError):
        temp_db.adjust_inventory_item("漂白水", set_qty=float("nan"))


def test_hr_csv_import_without_emp_id_does_not_overwrite_existing(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = HRService(temp_db, mock_llm, mock_config)
    temp_db.upsert_hr_employee({"emp_id": "EMP-001", "name": "陳志明", "department": "工程部", "base_salary": 25000})

    csv_file = tmp_path / "new_hires.csv"
    csv_file.write_text("姓名,部門,月薪\n新人甲,清潔部,15000\n", encoding="utf-8-sig")
    added = svc.import_employees_csv(csv_file)
    assert added == 1

    emps = {e["emp_id"]: e["name"] for e in temp_db.list_hr_employees()}
    assert emps["EMP-001"] == "陳志明"
    assert "新人甲" in emps.values()
    assert len(emps) == 2


def test_ai_search_finds_field_dispatch_supervisor_note(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    temp_db.add_field_dispatch({
        "task_date": "2026-12-30",
        "site_name": "皇朝廣場",
        "service_item": "大堂清潔",
        "assignee_name": "陳阿珍",
        "status": "已驗收",
        "supervisor_note": "暗號ZEBRA9981需加派除油劑",
    })
    svc = AISearchService(temp_db, mock_llm, mock_config)
    res = svc.search("ZEBRA9981", search_local=False, search_db=True, search_web=False)
    assert any("皇朝廣場" in h.title for h in res.hits)


def test_doc_organizer_blocks_dotdot_system_dir_traversal(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    svc = DocOrganizerService(mock_llm, temp_db)
    f = tmp_path / "sample.txt"
    f.write_text("test", encoding="utf-8")
    fallback_root = tmp_path / "archives"
    res = svc.execute_nl_organize_command(
        r"把檔案移到 C:\Temp\..\Windows\System32 裡",
        [f],
        fallback_root,
    )
    assert "windows\\system32" not in str(res.get("archive_root", "")).lower()


def test_cctv_http_basic_auth_and_file_scheme_blocked(tmp_path: Path):
    # file:// must be blocked
    local_jpg = tmp_path / "local.jpg"
    local_jpg.write_bytes(b"\xff\xd8\xff\xe0TESTJPEG\xff\xd9")
    assert grab_single_http_jpeg(local_jpg.as_uri()) is None

    # HTTP Basic Auth must send Authorization header instead of failing DNS
    expected_auth = "Basic " + base64.b64encode(b"admin:secret123").decode("ascii")
    jpeg_payload = b"\xff\xd8\xff\xe0MOCKJPEG\xff\xd9"

    class _AuthHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Authorization") == expected_auth:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(jpeg_payload)))
                self.end_headers()
                self.wfile.write(jpeg_payload)
            else:
                self.send_response(401)
                self.end_headers()

        def log_message(self, format, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _AuthHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        data = grab_single_http_jpeg(f"http://admin:secret123@127.0.0.1:{port}/snap.jpg", timeout=3.0)
        assert data == jpeg_payload
    finally:
        srv.shutdown()
        srv.server_close()


def test_updater_clears_stale_corrupt_file_and_web_verify_handles_chinese_url(tmp_path: Path):
    payload = b"PK\x03\x04CLEAN_NEW_UPDATE_ZIP_BYTES"

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # Stale corrupt file at dest must be cleared, not Range-appended
        stale = tmp_path / "AIWORK.zip"
        stale.write_bytes(b"CORRUPT_OLD_DATA")
        rel = ReleaseInfo(
            version="1.1.1",
            tag_name="v1.1.1",
            title="v1.1.1",
            notes="",
            html_url=f"http://127.0.0.1:{port}/rel",
            asset_name="AIWORK.zip",
            asset_url=f"http://127.0.0.1:{port}/AIWORK.zip",
            asset_size=len(payload),
        )
        out = download_update_package(rel, tmp_path, timeout=5)
        assert out.read_bytes() == payload

        # Chinese URL in verify_url_alive must not fail with UnicodeEncodeError
        adapter = WebSearchAdapter(verify_urls=True)
        alive, _ = adapter.verify_url_alive(f"http://127.0.0.1:{port}/招標公告.html", timeout=3.0)
        assert alive is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_hr_leave_dialog_rejects_end_before_start(monkeypatch):
    _get_qapp()
    dlg = _LeaveDialog([{"emp_id": "EMP-001", "name": "陳志明", "status": "在職"}])
    dlg.start_date.setDate(QDate(2026, 5, 10))
    dlg.end_date.setDate(QDate(2026, 5, 1))
    called = []
    monkeypatch.setattr("ui.views.hr_view.show_friendly_error", lambda *a, **kw: called.append(a))
    dlg._validate_accept()
    assert len(called) == 1
    assert dlg.result() == 0
    dlg.close()


def test_config_auto_migrates_legacy_update_repo_to_triomate(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("UPDATE_REPO", raising=False)
    env_f = tmp_path / ".env"
    env_f.write_text("UPDATE_REPO=Gintokiollos/AIWORK\nCOMPANY_NAME=測試公司\n", encoding="utf-8")
    cfg = AppConfig.load(env_path=env_f, force_mock=True)
    assert cfg.update_repo == "triomate/AIWORK"

