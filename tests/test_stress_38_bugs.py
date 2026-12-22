"""Comprehensive regression test suite covering all 38 stress-test bugs (C1-C5, H1-H18, M1-M11, L1-L4)."""

from __future__ import annotations

import base64
import math
import os
import time
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from openpyxl import Workbook, load_workbook
from PIL import Image, ImageDraw
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMessageBox

from core.cad_parser import _get_cjk_font, prepare_drawing
from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter, _encode_image_for_vision, extract_json_payload
from core.notifier import push_digest
from core.video_adapter import VideoAdapter
from core.video_clipper import VideoHighlightClip, detect_highlight_clips, download_public_video
from core.web_search_adapter import WebSearchAdapter, WebSearchItem
from services.doc_organizer import (
    DocOrganizeItem,
    DocOrganizerService,
    _extract_date_heuristic,
    _sanitize_filename,
)
from services.image_finder import ImageFinderService, ImageMatchResult
from services.keyword_report import KeywordReportResult, KeywordReportService
from services.knowledge_base import KnowledgeBaseService, _chunk_sections
from services.quote_generator import QuoteGeneratorService
from services.video_studio import VideoStudioService
from ui.views.base_view import BaseModuleView
from ui.views.doc_organizer_view import DocOrganizerView
from ui.views.image_finder_view import ImageFinderView
from ui.views.keyword_report_view import KeywordReportView
from ui.views.quote_generator_view import QuoteGeneratorView
from ui.views.video_studio_view import VideoStudioView
from ui.widgets.settings_dialog import SettingsDialog


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _seed_basic_product(db: WorkbenchDB) -> None:
    db.upsert_products(
        [
            {
                "sku": "PRD-001",
                "name": "雲端記錄傳輸系統",
                "spec": "標準型",
                "unit": "台",
                "unit_price": 10000.0,
                "currency": "HKD",
                "max_discount": 0.2,
                "tax_rate": 0.05,
                "status": "active",
                "cost_price": 6000.0,
            }
        ]
    )


# ---------------------------------------------------------------------------
# CRITICAL (C1 - C5)
# ---------------------------------------------------------------------------


def test_c1_nan_discount_does_not_make_quote_free(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    _get_qapp()
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)

    draft = svc.calculate_quote(
        customer_name="測試客戶",
        raw_items=[{"sku_or_name": "PRD-001", "qty": 20, "discount_rate": float("nan")}],
    )
    assert draft.items[0].discount_rate == 0.0
    assert draft.grand_total > 0.0

    # UI table cell editing with "NaN"
    view = QuoteGeneratorView(svc)
    view.raw_items = [{"sku_or_name": "PRD-001", "qty": 20, "discount_rate": 0.0, "notes": ""}]
    view._recalculate()
    view.table.item(0, 4).setText("NaN")
    assert view.current_draft is not None
    assert view.current_draft.items[0].discount_rate == 0.0
    assert view.current_draft.grand_total > 0.0
    view.close()


def test_c2_docx_two_row_merged_header_template_preserves_headers(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    mock_config.default_currency = "MOP"
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote(
        customer_name="澳門測試客戶有限公司",
        raw_items=[{"sku_or_name": "PRD-001", "qty": 3, "discount_rate": 0.0}],
        project_name="感測系統專案",
    )

    # 1. Synthetic 2-row vertical-merged header template matching JNC layout
    syn_tpl = tmp_path / "jnc_like.docx"
    doc = Document()
    doc.add_paragraph("產品報價明細")
    tbl = doc.add_table(rows=3, cols=10)
    row0 = ["序號", "品名/規格", "數量", "單位", "單價（拿貨價）", "", "", "單價（市場價）", "", ""]
    row1 = ["", "", "", "", "USD", "MOP", "RMB", "USD", "MOP", "RMB"]
    for idx, txt in enumerate(row0):
        tbl.rows[0].cells[idx].text = txt
    for idx, txt in enumerate(row1):
        tbl.rows[1].cells[idx].text = txt
    # Add vertical merges on first 4 columns across rows 0 and 1
    for c_idx in range(4):
        tc0 = tbl.rows[0].cells[c_idx]._tc.get_or_add_tcPr()
        vm0 = OxmlElement("w:vMerge")
        vm0.set(qn("w:val"), "restart")
        tc0.append(vm0)
        tc1 = tbl.rows[1].cells[c_idx]._tc.get_or_add_tcPr()
        tc1.append(OxmlElement("w:vMerge"))
    # Sample data row at row 2
    tbl.rows[2].cells[0].text = "1"
    tbl.rows[2].cells[1].text = "舊品項"
    tbl.rows[2].cells[2].text = "1"
    tbl.rows[2].cells[3].text = "台"
    tbl.rows[2].cells[8].text = "999"
    doc.save(syn_tpl)

    out_p = svc.export_quote_from_template(draft, syn_tpl, output_dir=tmp_path / "out_syn")
    out_doc = Document(str(out_p))
    out_tbl = out_doc.tables[0]
    assert out_tbl.rows[0].cells[0].text.strip() == "序號"
    assert out_tbl.rows[0].cells[1].text.strip() == "品名/規格"
    assert out_tbl.rows[1].cells[4].text.strip() == "USD"
    assert out_tbl.rows[2].cells[1].text.strip().startswith("雲端記錄傳輸系統")
    # Market MOP column (index 8) gets unit price, NOT wholesale USD (index 4)
    assert out_tbl.rows[2].cells[4].text.strip() == ""
    assert "10,000.00" in out_tbl.rows[2].cells[8].text
    # Total row appended since synthetic template had none
    all_text = "\n".join(c.text for r in out_tbl.rows for c in r.cells)
    assert ("總計" in all_text or "合計" in all_text) and f"{draft.grand_total:,.2f}" in all_text

    # 2. Real workspace template JNC產品報價明細1(1).docx (read-only)
    real_jnc = Path(r"d:\work\AI\JNC產品報價明細1(1).docx")
    if real_jnc.exists():
        real_out = svc.export_quote_from_template(draft, real_jnc, output_dir=tmp_path / "out_jnc")
        rdoc = Document(str(real_out))
        rtbl = rdoc.tables[1]
        r0 = [c.text.strip() for c in rtbl.rows[0].cells[:4]]
        assert "序號" in r0[0]
        assert "品名" in r0[1] or "規格" in r0[1]
        # Currency sub-header row intact
        r1_txt = " ".join(c.text.strip() for c in rtbl.rows[1].cells)
        assert "USD" in r1_txt and "MOP" in r1_txt
        # Data starts at row 2 and wholesale USD col is NOT overwritten with sale price
        assert "雲端記錄傳輸系統" in rtbl.rows[2].cells[1].text
        full_tbl_txt = "\n".join(c.text for r in rtbl.rows for c in r.cells)
        assert f"{draft.grand_total:,.2f}" in full_tbl_txt


def test_c3_docx_signature_table_not_overwritten_with_customer_name(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote(
        customer_name="澳門測試客戶有限公司",
        raw_items=[{"sku_or_name": "PRD-001", "qty": 2, "discount_rate": 0.0}],
    )

    # 1. Synthetic template with metadata + line items + signature table
    syn_tpl = tmp_path / "sig_tpl.docx"
    doc = Document()
    t_meta = doc.add_table(rows=2, cols=2)
    t_meta.rows[0].cells[0].text = "客戶名稱"
    t_meta.rows[0].cells[1].text = "舊客戶"
    t_meta.rows[1].cells[0].text = "報價單號"
    t_meta.rows[1].cells[1].text = "OLD-001"

    t_items = doc.add_table(rows=2, cols=5)
    for i, h in enumerate(["項次", "品名", "數量", "單價", "金額"]):
        t_items.rows[0].cells[i].text = h
    t_items.rows[1].cells[0].text = "1"
    t_items.rows[1].cells[1].text = "範本"

    t_sig = doc.add_table(rows=1, cols=2)
    t_sig.rows[0].cells[0].text = "客戶回簽欄"
    t_sig.rows[0].cells[1].text = "本公司簽章測試有限公司"
    doc.save(syn_tpl)

    out_p = svc.export_quote_from_template(draft, syn_tpl, output_dir=tmp_path / "out_sig")
    out_doc = Document(str(out_p))
    assert out_doc.tables[0].rows[0].cells[1].text.strip() == "澳門測試客戶有限公司"
    assert out_doc.tables[2].rows[0].cells[1].text.strip() == "本公司簽章測試有限公司"

    # 2. Real workspace template 綠威能產品報價明細.docx (read-only)
    real_tpl = Path(r"d:\work\AI\綠威能產品報價明細.docx")
    if real_tpl.exists():
        real_out = svc.export_quote_from_template(draft, real_tpl, output_dir=tmp_path / "out_real_sig")
        rdoc = Document(str(real_out))
        sig_tbl = rdoc.tables[2]
        right_txt = sig_tbl.rows[0].cells[1].text.strip()
        assert "澳門測試客戶有限公司" not in right_txt
        assert len(right_txt) > 0


def test_c4_and_h5_excel_template_merged_cells_and_distinct_summary_rows(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote(
        customer_name="合併測試客戶",
        raw_items=[{"sku_or_name": "PRD-001", "qty": 2, "discount_rate": 0.1}],
        project_name="空調案",
    )
    # 2 * 10000 = 20000, disc 10% = 2000, net = 18000, tax 5% = 900, grand = 18900
    assert draft.net_total == 18000.0
    assert draft.tax_total == 900.0
    assert draft.grand_total == 18900.0

    tpl_xlsx = tmp_path / "merged_quote_tpl.xlsx"
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "客戶名稱"
    ws.merge_cells("A1:B1")
    ws["C1"] = "舊客戶"
    ws["A2"] = "報價單號"
    ws["B2"] = "OLD"
    ws.append(["序號", "品名/規格", "單位", "數量", "單價", "小計"])
    ws.append([1, "舊品項", "台", 1, 100, 100])
    ws.append(["", "", "", "", "未稅小計", 100])
    ws.append(["", "", "", "", "營業稅額", 5])
    ws.append(["", "", "", "", "含稅總計", 105])
    wb.save(tpl_xlsx)

    out_xlsx = svc.export_quote_from_template(draft, tpl_xlsx, output_dir=tmp_path / "out_xlsx")
    wb_out = load_workbook(out_xlsx)
    ws_out = wb_out.active
    assert ws_out["C1"].value == "合併測試客戶"

    summary_vals = {}
    for row in ws_out.iter_rows(values_only=True):
        for i, v in enumerate(row):
            if v in ("未稅小計", "營業稅額", "含稅總計") and i + 1 < len(row):
                summary_vals[v] = row[i + 1]
    assert summary_vals["未稅小計"] == 18000.0
    assert summary_vals["營業稅額"] == 900.0
    assert summary_vals["含稅總計"] == 18900.0


def test_c5_settings_dialog_cancel_and_base_view_retire_running_qthread(
    mock_config: AppConfig, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    # Patch LLMAdapter.test_connection to simulate a slow blocking probe
    monkeypatch.setattr(
        LLMAdapter,
        "test_connection",
        lambda self: (time.sleep(0.35) or True, "ok"),
    )

    dlg = SettingsDialog(mock_config)
    dlg._on_test_connection()
    assert dlg._probe_worker is not None and dlg._probe_worker.isRunning()
    # Calling reject() while thread is running must NOT crash (SIGABRT)
    dlg.reject()
    app.processEvents()
    dlg.deleteLater()
    app.processEvents()

    # Also test BaseModuleView retiring a slow running worker on rapid re-run
    view = BaseModuleView()
    w1 = view.run_in_background(lambda: (time.sleep(0.3), "first")[1], on_success=lambda _: None, pass_callbacks=False)
    w2 = view.run_in_background(lambda: "second", on_success=lambda _: None, pass_callbacks=False)
    w1.wait(1500)
    w2.wait(1500)
    view.stop_active_worker()
    view.close()
    app.processEvents()


# ---------------------------------------------------------------------------
# HIGH (H1 - H18)
# ---------------------------------------------------------------------------


def test_h1_kb_fts5_matches_hyphenated_and_dotted_model_codes(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    doc_p = tmp_path / "spec.txt"
    doc_p.write_text(
        "控制器型號 DO-16 韌體版本 v1.14.1，對應採購單號 PO-2026-9988，支援遠端排程。",
        encoding="utf-8",
    )
    kb = KnowledgeBaseService(temp_db, mock_llm)
    kb.index_files([(doc_p, "public")])

    for code in ("DO-16", "v1.14.1", "PO-2026-9988"):
        hits, _mode = kb.retrieve(code, user_role="admin", top_k=3)
        assert len(hits) >= 1, f"Expected FTS5 hit for {code}"
        assert code in hits[0].content


def test_h2_zh_discount_10_zhe_means_no_discount(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    items = svc._heuristic_extract("標準控制器 2台 打10折")
    assert len(items) == 1
    assert items[0]["discount_rate"] == 0.0


def test_h3_and_h4_import_products_csv_currency_big5_empty_and_short_rows(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    # H3: round-trip blank CSV template preserves currency
    tpl = svc.export_blank_pricelist_template(tmp_path / "blank.csv")
    assert svc.import_products_csv(tpl) >= 1
    prods = temp_db.list_products()
    assert len(prods) >= 1 and prods[0]["currency"] in ("HKD", "TWD", "MOP", "USD", "CNY")

    # H4: Big5/CP950 + empty max_discount/tax_rate + short row
    big5_csv = tmp_path / "big5.csv"
    content = (
        "sku,name,spec,unit,unit_price,currency,max_discount,tax_rate,status,cost_price\n"
        "BIG5-1,繁體控制器,標準,台,2500,USD,,,active,1500\n"
        "SHORT-1,短列產品\n"
    )
    big5_csv.write_bytes(content.encode("cp950"))
    cnt = svc.import_products_csv(big5_csv)
    assert cnt == 1
    b = temp_db.get_product("BIG5-1")
    assert b is not None
    assert b["currency"] == "USD"
    assert b["cost_price"] == 1500.0
    assert b["name"] == "繁體控制器"


def test_h6_quote_view_syncs_customer_and_project_edits_after_calc(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    _get_qapp()
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    view = QuoteGeneratorView(svc)
    view.customer_edit.setText("舊客戶名稱")
    view.project_edit.setText("舊專案")
    view.raw_items = [{"sku_or_name": "PRD-001", "qty": 1, "discount_rate": 0.0, "notes": ""}]
    view._recalculate()
    assert view.current_draft.customer_name == "舊客戶名稱"

    view.customer_edit.setText("真實新客戶有限公司")
    view.project_edit.setText("智慧大樓二期")
    view._sync_draft_metadata()
    assert view.current_draft.customer_name == "真實新客戶有限公司"
    assert view.current_draft.project_name == "智慧大樓二期"
    view.close()


def test_h7_custom_item_nan_unit_price_does_not_crash(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote(
        customer_name="客戶A",
        raw_items=[
            {"sku_or_name": "客製服務", "qty": 2, "unit_price": float("nan"), "is_custom": True},
            {"sku_or_name": "無限服務", "qty": 1, "unit_price": float("inf"), "is_custom": True},
        ],
    )
    assert math.isfinite(draft.grand_total)
    assert draft.grand_total == 0.0


def test_h8_quote_no_path_traversal_blocked(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote("安全測試", [{"sku_or_name": "PRD-001", "qty": 1}])
    draft.quote_no = "../escaped_quote"

    out_dir = tmp_path / "sandbox_quotes"
    html_p, xlsx_p = svc.export_quote(draft, output_dir=out_dir)
    docx_p = svc.export_quote_docx(draft, output_dir=out_dir)

    for p in (html_p, xlsx_p, docx_p):
        assert p.resolve().parent == out_dir.resolve()
    assert not (tmp_path / "escaped_quote.html").exists()
    assert not (tmp_path / "escaped_quote.xlsx").exists()


def test_h9_and_h10_doc_organizer_long_filename_and_windows_reserved_names(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    # H9: 130+ char filename keeps .docx extension
    long_name = "超長專案企劃說明書_" + ("A" * 130) + ".docx"
    san = _sanitize_filename(long_name, "fallback", ".docx")
    assert san.endswith(".docx")
    assert len(san) <= 120

    # H10: Windows reserved names CON / NUL guarded and archived safely on disk
    src = tmp_path / "normal.txt"
    src.write_text("hello", encoding="utf-8")
    svc = DocOrganizerService(mock_llm, temp_db)
    item = DocOrganizeItem(
        source_path=str(src),
        original_name="normal.txt",
        extension=".txt",
        company_name="CON",
        category="合約",
        suggested_name="NUL.txt",
        selected=True,
    )
    res = svc.archive_items([item], archive_root=tmp_path / "arch")
    assert res["archived_count"] == 1
    dest = Path(item.archived_path)
    assert dest.exists()
    assert dest.parent.name.upper() != "CON"
    assert dest.stem.upper() != "NUL"


def test_h11_xml_illegal_control_chars_sanitized_across_exports(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    bad = "測試\x00文字\x07含垂直\x0b定位字元"
    # 1. doc_organizer Excel
    src = tmp_path / "ctrl.txt"
    src.write_text("ok", encoding="utf-8")
    doc_svc = DocOrganizerService(mock_llm, temp_db)
    it = DocOrganizeItem(
        source_path=str(src),
        original_name="ctrl.txt",
        extension=".txt",
        company_name="測試公司",
        category="合約",
        suggested_name="ctrl.txt",
        summary_points=[bad],
        selected=True,
    )
    res = doc_svc.archive_items([it], archive_root=tmp_path / "arch_xml")
    assert Path(res["xlsx_path"]).exists()

    # 2. keyword_report Excel
    kw_svc = KeywordReportService(mock_llm, temp_db)
    rep = KeywordReportResult(
        generated_at="2026-03-01 12:00:00",
        keywords=["測試"],
        start_date="",
        end_date="",
        source_filter="全部",
        deduplicate=True,
        total_raw_rows=1,
        duplicate_rows=0,
        matched_rows=1,
        amount_sum=100.0,
        amount_avg=100.0,
        matched_records=[{"title": bad, "amount": 100}],
        narrative_summary=bad,
    )
    xlsx_p, _html_p = kw_svc.export_report(rep, output_dir=tmp_path / "kw_xml")
    assert xlsx_p.exists()

    # 3. quote_generator Excel + Word
    _seed_basic_product(temp_db)
    q_svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = q_svc.calculate_quote(bad, [{"sku_or_name": "PRD-001", "qty": 1, "notes": bad}], project_name=bad)
    _, q_xlsx = q_svc.export_quote(draft, output_dir=tmp_path / "q_xml")
    q_docx = q_svc.export_quote_docx(draft, output_dir=tmp_path / "q_xml")
    assert q_xlsx.exists() and q_docx.exists()

    # 4. image_finder Word + Excel
    img_p = tmp_path / "tiny.png"
    Image.new("RGB", (32, 32), (255, 255, 255)).save(img_p)
    img_svc = ImageFinderService(mock_llm, temp_db)
    m_item = ImageMatchResult(
        image_path=str(img_p),
        filename="tiny.png",
        matched=True,
        confidence=0.9,
        bucket="命中",
        location_desc="畫面中央",
        reason=bad,
        structured_summary=bad,
        action_recommendation=bad,
    )
    i_docx, i_html, i_xlsx = img_svc.export_inspection_report(
        [m_item], project_title=bad, output_dir=tmp_path / "img_xml"
    )
    assert i_docx.exists() and i_html.exists() and i_xlsx.exists()


def test_h12_h13_h14_m11_keyword_report_dates_currency_empty_int_headers_and_inf(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    svc = KeywordReportService(mock_llm, temp_db)

    # H12 + H13 + M11: end_date includes same-day timestamp, currency prefixes parsed, literal inf ignored
    csv_p = tmp_path / "sales.csv"
    csv_p.write_text(
        "date,region,amount,description\n"
        '2026-03-31 14:30:00,香港,"HKD 1,200",智慧節能專案\n'
        '2026-03-15 09:00:00,台灣,"NT$5,000",智慧節能系統\n'
        '2026-03-20 11:00:00,澳門,"MOP 800",智慧節能感測\n'
        "2026-03-22 12:00:00,香港,inf,智慧節能異常值\n",
        encoding="utf-8",
    )
    rep = svc.search_and_aggregate(csv_p, ["智慧節能"], start_date="2026-03-01", end_date="2026-03-31")
    assert rep.matched_rows == 4
    assert rep.amount_sum == pytest.approx(7000.0)
    assert math.isfinite(rep.amount_avg)

    # H14a: empty CSV does not raise EmptyDataError
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_text("", encoding="utf-8")
    rep_empty = svc.search_and_aggregate(empty_csv, ["測試"])
    assert rep_empty.total_raw_rows == 0

    # H14b: Excel with integer column header (2026) does not raise AttributeError
    int_xlsx = tmp_path / "int_hdr.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append([2026, "說明", "金額"])
    ws.append(["A1", "智慧節能", 1000])
    wb.save(int_xlsx)
    rep_int = svc.search_and_aggregate(int_xlsx, ["智慧節能"])
    assert rep_int.matched_rows == 1


def test_h15_and_m5_config_env_escape_and_empty_value_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    for k in ("COMPANY_NAME", "DEFAULT_CURRENCY", "AI_MODE"):
        monkeypatch.delenv(k, raising=False)
    env_p = tmp_path / ".env"
    cfg = AppConfig(company_name="A&B #1 Tech\nAI_MODE=live", ai_mode="mock")
    cfg.save_to_env(env_p)

    # Clear process env set by save_to_env so AppConfig.load truly reads from .env
    for k in ("COMPANY_NAME", "DEFAULT_CURRENCY", "AI_MODE"):
        monkeypatch.delenv(k, raising=False)
    reloaded = AppConfig.load(env_p)
    assert "#1 Tech" in reloaded.company_name
    assert "\n" not in reloaded.company_name
    assert reloaded.ai_mode == "mock"

    # M5: empty COMPANY_NAME= falls back to non-empty default
    env_p.write_text("COMPANY_NAME=\nDEFAULT_CURRENCY=\n", encoding="utf-8")
    reloaded2 = AppConfig.load(env_p)
    assert reloaded2.company_name == "示範企業科技有限公司"
    assert reloaded2.default_currency == "HKD"


def test_h16_vision_encoder_mime_matches_binary_magic_bytes(tmp_path: Path):
    png_p = tmp_path / "rgb_sample.png"
    Image.new("RGB", (64, 64), (10, 120, 200)).save(png_p, format="PNG")
    data_uri = _encode_image_for_vision(png_p)
    header, b64 = data_uri.split(",", 1)
    raw = base64.b64decode(b64)
    if raw.startswith(b"\xff\xd8\xff"):
        assert "image/jpeg" in header
    elif raw.startswith(b"\x89PNG"):
        assert "image/png" in header
    else:
        pytest.fail(f"Unexpected image bytes: {raw[:8]!r}")


def test_h17_image_finder_string_false_and_nan_confidence(
    temp_db: WorkbenchDB, mock_config: AppConfig, tmp_path: Path
):
    img_p = tmp_path / "panel.png"
    Image.new("RGB", (40, 40), (200, 200, 200)).save(img_p)

    class _BadVisionLLM(LLMAdapter):
        @property
        def is_live(self) -> bool:
            return True

        def analyze_image_json(self, *args, **kwargs):
            return {"matched": "false", "confidence": "NaN", "location_desc": "無", "reason": "未命中"}

    svc = ImageFinderService(_BadVisionLLM(mock_config), temp_db)
    res = svc.inspect_batch([img_p], target_description="紅色指示燈")
    assert len(res) == 1
    assert res[0].matched is False
    assert res[0].confidence == 0.0
    assert res[0].bucket == "未命中"


def test_h18_video_clip_bounds_and_url_scheme_and_flag_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Subtitle cue past video duration (05:00 on 30s video) never produces start_sec >= end_sec
    import core.video_clipper as vc_mod

    monkeypatch.setattr(
        vc_mod,
        "probe_video_info",
        lambda _p: {"duration_sec": 30.0, "width": 1280, "height": 720, "has_audio": True},
    )
    srt_p = tmp_path / "out_of_range.srt"
    srt_p.write_text(
        "1\n00:05:00,000 --> 00:05:10,000\n智慧節能系統介紹\n",
        encoding="utf-8",
    )
    fake_vid = tmp_path / "short.mp4"
    fake_vid.write_bytes(b"00")
    clips = detect_highlight_clips(
        fake_vid,
        business_keywords=["智慧節能"],
        subtitle_path=srt_p,
        max_clips=3,
    )
    for c in clips:
        assert math.isfinite(c.start_sec) and math.isfinite(c.end_sec)
        assert c.start_sec < c.end_sec

    # 2. file:// rejected by push_digest, VideoAdapter, download_public_video
    local_file = tmp_path / "secret.txt"
    local_file.write_text("secret", encoding="utf-8")
    file_url = local_file.as_uri()

    p_res = push_digest(
        title="測試",
        keywords=["測試"],
        summary="內容",
        records=[],
        webhook_url=file_url,
        output_dir=tmp_path / "dig",
    )
    assert "攔截" in p_res.channel
    assert "http://" in p_res.message or "https://" in p_res.message

    v_cfg = AppConfig(video_api_base_url=file_url, video_api_key="dummy")
    v_res = VideoAdapter(v_cfg).submit_video_job(
        {"topic": "測試"}, [{"scene_no": 1, "duration_sec": 5}], tmp_path / "vid"
    )
    assert v_res.status == "error_degraded"
    assert "http://" in v_res.message or "https://" in v_res.message

    ok_dl, msg_dl, _, _ = download_public_video(file_url, tmp_path / "dl")
    assert not ok_dl
    assert "http://" in msg_dl or "https://" in msg_dl

    # 3. Leading '-' yt-dlp option injection blocked
    ok_flag, msg_flag, _, _ = download_public_video("--exec=calc", tmp_path / "dl")
    assert not ok_flag


# ---------------------------------------------------------------------------
# MEDIUM (M1 - M11)
# ---------------------------------------------------------------------------


def test_m1_keyword_report_view_numeric_sort_chinese_amount_and_relevance(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter
):
    _get_qapp()
    svc = KeywordReportService(mock_llm, temp_db)
    view = KeywordReportView(svc)

    # Local mode with Chinese header "金額"
    rep_local = KeywordReportResult(
        generated_at="2026-03-01 10:00:00",
        keywords=["測試"],
        start_date="",
        end_date="",
        source_filter="全部",
        deduplicate=True,
        search_mode="local",
        matched_rows=3,
        total_raw_rows=3,
        duplicate_rows=0,
        amount_sum=12300.0,
        amount_avg=4100.0,
        matched_records=[
            {"date": "2026-01-01", "金額": "10000"},
            {"date": "2026-01-02", "金額": "2000"},
            {"date": "2026-01-03", "金額": "300"},
        ],
    )
    view._on_report_ready(rep_local)
    view.records_table.sortItems(1, Qt.SortOrder.AscendingOrder)
    vals = [view.records_table.item(r, 1).text() for r in range(3)]
    assert vals == ["300.00", "2,000.00", "10,000.00"]

    # Web mode with relevance_score
    rep_web = KeywordReportResult(
        generated_at="2026-03-01 10:00:00",
        keywords=["招標"],
        start_date="",
        end_date="",
        source_filter="全部",
        deduplicate=True,
        search_mode="web",
        matched_rows=3,
        total_raw_rows=3,
        duplicate_rows=0,
        amount_sum=0.0,
        amount_avg=0.0,
        matched_records=[
            {"date": "2026-01-01", "channel": "招標", "relevance_score": 100, "source": "A", "title": "T1"},
            {"date": "2026-01-02", "channel": "招標", "relevance_score": 30, "source": "B", "title": "T2"},
            {"date": "2026-01-03", "channel": "招標", "relevance_score": 60, "source": "C", "title": "T3"},
        ],
    )
    view._on_report_ready(rep_web)
    view.records_table.sortItems(2, Qt.SortOrder.AscendingOrder)
    scores = [int(view.records_table.item(r, 2).text()) for r in range(3)]
    assert scores == [30, 60, 100]
    view.close()


def test_m2_docx_and_template_quote_persisted_in_db_and_ui_warns(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _get_qapp()
    _seed_basic_product(temp_db)
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote("入庫客戶", [{"sku_or_name": "PRD-001", "qty": 1}])
    svc.export_quote_docx(draft, output_dir=tmp_path / "q1")
    quotes = temp_db.list_quotes()
    assert any(q["quote_no"] == draft.quote_no for q in quotes)

    # UI warns on _on_export_docx when warnings exist
    view = QuoteGeneratorView(svc)
    view.raw_items = [{"sku_or_name": "不存在品項XYZ", "qty": 1, "discount_rate": 0.0, "notes": ""}]
    view._recalculate()
    assert len(view.current_draft.warnings) > 0
    prompted = []
    monkeypatch.setattr(
        QMessageBox,
        "question",
        lambda *args, **kwargs: (prompted.append(True), QMessageBox.StandardButton.No)[1],
    )
    view._on_export_docx()
    assert len(prompted) == 1
    view.close()


def test_m3_and_m4_cad_cjk_font_distinct_glyphs_and_nan_dxf_coords(tmp_path: Path):
    # M3: When a system CJK TrueType font is present, renders distinct pixels for '冷' vs '氣'
    font = _get_cjk_font(18)
    if hasattr(font, "path"):
        im1 = Image.new("L", (40, 40), 255)
        im2 = Image.new("L", (40, 40), 255)
        ImageDraw.Draw(im1).text((4, 4), "冷", fill=0, font=font)
        ImageDraw.Draw(im2).text((4, 4), "氣", fill=0, font=font)
        assert im1.tobytes() != im2.tobytes()

    # M4: DXF with NaN and Inf coordinates does not crash
    dxf_p = tmp_path / "bad_coords.dxf"
    dxf_p.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLINE\n8\nWALL\n10\nNaN\n20\n0\n11\nInf\n21\n10\n"
        "0\nLINE\n8\nWALL\n10\n0\n20\n0\n11\n100\n21\n50\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    info = prepare_drawing(dxf_p)
    assert Path(info.preview_image_path).exists()


def test_m6_extract_json_payload_ignores_leading_bracket_citation():
    txt = 'Note [1]: {"company_name": "ACME", "category": "合約"}'
    parsed = extract_json_payload(txt)
    assert isinstance(parsed, dict)
    assert parsed["company_name"] == "ACME"


def test_m7_kb_small_chunk_no_infinite_loop_admin_custom_role_and_long_query(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    # Small max_chars <= 60 terminates cleanly
    chunks = _chunk_sections([("P1", "這是一段很長的測試文字" * 20)], max_chars=30)
    assert len(chunks) > 5

    # Custom role visible to admin & long query finds tail keyword
    doc_p = tmp_path / "eng.txt"
    doc_p.write_text("系統規格書尾端關鍵字：ZIGBEE-MESH-9981 專用於大型廠房。", encoding="utf-8")
    kb = KnowledgeBaseService(temp_db, mock_llm)
    kb.index_files([(doc_p, "engineering")])

    long_q = " ".join(f"無關詞{i}" for i in range(30)) + " ZIGBEE-MESH-9981"
    hits, _mode = kb.retrieve(long_q, user_role="admin", top_k=3)
    assert len(hits) >= 1
    assert "ZIGBEE-MESH-9981" in hits[0].content


def test_m8_quote_edge_cases_custom_neg_qty_nondict_comma_price_miec_x1_and_nan_db(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    # 1. Custom item negative qty warns + non-dict item ignored safely
    draft = svc.calculate_quote(
        "邊界客戶",
        raw_items=[
            "invalid_non_dict",  # type: ignore[list-item]
            {"sku_or_name": "安裝費", "qty": -3, "unit_price": 500, "is_custom": True},
        ],
    )
    assert len(draft.items) == 1
    assert any("數量" in w for w in draft.warnings)

    # 2. Excel price list with pure commas ",,," does not crash
    bad_pl = tmp_path / "comma_pl.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["料號", "品名", "單價"])
    ws.append(["C-1", "異常價品項", ",,,"])
    ws.append(["C-2", "正常價品項", "1,250"])
    wb.save(bad_pl)
    assert svc.import_products_excel(bad_pl) == 1

    # 3. Model containing -x1 not truncated by qty regex
    parsed = svc._heuristic_extract("MIEC-x1 2台")
    assert len(parsed) == 1
    assert "MIEC-x1" in parsed[0]["sku_or_name"]
    assert parsed[0]["qty"] == 2

    # 4. db.upsert_products with NaN unit_price does not raise IntegrityError
    inserted = temp_db.upsert_products([{"sku": "NAN-1", "name": "測試", "unit_price": float("nan")}])
    assert inserted == 1
    assert temp_db.get_product("NAN-1")["unit_price"] == 0.0


def test_m9_offline_word_boundaries_and_empty_filter_clears_severity(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    _get_qapp()
    # Offline word boundaries: "whole" shouldn't trigger hole on dark-hole image,
    # "blueprint" shouldn't trigger blue on pure-blue image
    dark_img = tmp_path / "dark_hole.png"
    im_dark = Image.new("RGB", (64, 64), (240, 240, 240))
    ImageDraw.Draw(im_dark).rectangle([16, 16, 48, 48], fill=(10, 10, 10))
    im_dark.save(dark_img)

    blue_img = tmp_path / "pure_blue.png"
    Image.new("RGB", (64, 64), (20, 60, 230)).save(blue_img)

    svc = ImageFinderService(mock_llm, temp_db)
    res_whole = svc.inspect_batch([dark_img], target_description="whole building inspection")
    assert res_whole[0].matched is False
    res_bp = svc.inspect_batch([blue_img], target_description="blueprint review")
    assert res_bp[0].matched is False

    img_p = dark_img

    # UI empty filter clears lbl_severity and action_box
    view = ImageFinderView(svc)
    view.results = [
        ImageMatchResult(
            image_path=str(img_p),
            filename="plain_gray.png",
            matched=True,
            confidence=0.95,
            bucket="命中",
            location_desc="頂部",
            reason="測試命中",
            severity="緊急",
            action_recommendation="立即派工維修",
        )
    ]
    view._apply_filter()
    assert view.lbl_severity.text() == "緊急"
    assert "立即派工" in view.action_box.toPlainText()

    view.bucket_combo.setCurrentText("未命中")
    assert view.lbl_severity.text() == "-"
    assert view.action_box.toPlainText() == ""
    view.close()


def test_m10_video_ui_bounds_inf_and_adapter_resilience(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    _get_qapp()
    # Adapter tolerates "5s" and non-dict scene items
    v_res = VideoAdapter(mock_config).submit_video_job(
        {"topic": "產品介紹"},
        [{"scene_no": 1, "duration_sec": "5s"}, "bad_scene"],  # type: ignore[list-item]
        tmp_path / "vout",
    )
    assert v_res.status == "degraded_exported"

    # VideoStudioService tolerates LLM returning non-dict scene items
    class _WeirdScenesLLM(LLMAdapter):
        @property
        def is_live(self) -> bool:
            return True

        def complete_json(self, *args, **kwargs):
            return {"scenes": ["not_a_dict", {"shot_no": 1, "duration_sec": "8s", "visual": "主機", "voiceover": "介紹"}]}

    vs_svc = VideoStudioService(_WeirdScenesLLM(mock_config), VideoAdapter(mock_config), temp_db)
    scenes = vs_svc.generate_storyboard("產品", "客戶", 15, "科技風", "簡介")
    assert len(scenes) == 1 and scenes[0].duration_sec == 8

    # UI clip table rejects inf and keeps start_sec < end_sec
    view = VideoStudioView(vs_svc)
    view.clips = [VideoHighlightClip(clip_no=1, start_sec=2.0, end_sec=8.0, title="精華1", reason="測試")]
    view._render_clip_table()

    view.clip_table.item(0, 2).setText("inf")
    assert math.isfinite(view.clips[0].start_sec) and view.clips[0].start_sec == 2.0

    view.clip_table.item(0, 2).setText("12.0")
    assert view.clips[0].start_sec == 12.0
    assert view.clips[0].end_sec > view.clips[0].start_sec
    assert float(view.clip_table.item(0, 3).text()) == pytest.approx(view.clips[0].end_sec)
    view.close()


# ---------------------------------------------------------------------------
# LOW (L1 - L4)
# ---------------------------------------------------------------------------


def test_l1_doc_organizer_rejects_impossible_calendar_date():
    assert _extract_date_heuristic("簽署日期：2026-02-31 專案文件") == ""
    assert _extract_date_heuristic("簽署日期：2026-02-28 專案文件") == "20260228"


def test_l2_quote_view_custom_item_not_painted_red(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    _get_qapp()
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    view = QuoteGeneratorView(svc)
    view.raw_items = [
        {"sku_or_name": "現場安裝調試服務", "qty": 1, "unit_price": 3000.0, "is_custom": True, "notes": ""}
    ]
    view._recalculate()
    assert view.current_draft.items[0].match_status == "自訂品項"
    bg = view.table.item(0, 0).background().color()
    assert bg != QColor("#fde8e8")
    view.close()


def test_l3_doc_organizer_view_sanitized_unknown_label_and_right_click_row(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    _get_qapp()
    svc = DocOrganizerService(mock_llm, temp_db)
    view = DocOrganizerView(svc)
    view.unknown_folder_edit.setText("CON")
    assert view._get_unknown_folder_label() == "_CON"

    view.items = [
        DocOrganizeItem(
            source_path="a.txt",
            original_name="a.txt",
            extension=".txt",
            company_name="_CON",
            category="其他",
            suggested_name="a.txt",
            status="待審核",
        ),
        DocOrganizeItem(
            source_path="b.txt",
            original_name="b.txt",
            extension=".txt",
            company_name="測試公司",
            category="合約",
            suggested_name="b.txt",
            status="待審核",
        ),
    ]
    view._populate_table()
    # Select row 0, then verify row 1 explicitly (matching right-click on row 1)
    view.table.selectRow(0)
    view._mark_row_verified(1)
    assert view.items[0].status == "待審核"
    assert view.items[1].status == "已確認"
    assert view.table.item(1, 5).text() == "已確認"
    view.close()


def test_l4_web_search_duplicate_count_when_dedup_off_and_empty_title_urls(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter
):
    class _FixedWeb(WebSearchAdapter):
        def search(self, *args, **kwargs):
            return (
                [
                    WebSearchItem(title="重複標書", url="https://a.example/1", snippet="智慧節能", source="政府網", published_date="2026-03-01", channel="招標"),
                    WebSearchItem(title="重複標書", url="https://a.example/2", snippet="智慧節能", source="政府網", published_date="2026-03-01", channel="招標"),
                    WebSearchItem(title="", url="https://b.example/x", snippet="智慧節能", source="日報", published_date="2026-03-02", channel="招標"),
                    WebSearchItem(title="", url="https://b.example/y", snippet="智慧節能", source="日報", published_date="2026-03-02", channel="招標"),
                ],
                [],
            )

    svc = KeywordReportService(mock_llm, temp_db, web_search=_FixedWeb())
    # With deduplicate=False, duplicate_rows still reports the 1 duplicate detected
    rep_no_dedup = svc.search_web_and_aggregate(["智慧節能"], deduplicate=False, online_enabled=True)
    assert rep_no_dedup.duplicate_rows == 1
    assert rep_no_dedup.matched_rows == 4

    # With deduplicate=True, the two empty-title items with DIFFERENT URLs are NOT collapsed
    rep_dedup = svc.search_web_and_aggregate(["智慧節能"], deduplicate=True, online_enabled=True)
    assert rep_dedup.duplicate_rows == 1
    assert rep_dedup.matched_rows == 3
