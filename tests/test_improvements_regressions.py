"""Comprehensive regression tests covering all P0/P1/P2 audit fixes."""

from __future__ import annotations

import os
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from docx import Document
from openpyxl import load_workbook
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import parse_document
from core.llm_adapter import LLMAdapter
from core.web_search_adapter import WebSearchAdapter, WebSearchItem
from services.doc_organizer import DocOrganizerService
from services.image_finder import ImageFinderService
from services.keyword_report import KeywordReportService
from services.knowledge_base import KnowledgeBaseService
from services.quote_generator import QuoteGeneratorService
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_config_normalized_base_url_and_env_sync(tmp_path: Path):
    cfg = AppConfig()
    assert cfg.normalized_base_url("https://api.openai.com") == "https://api.openai.com/v1"
    assert cfg.normalized_base_url("https://api.openai.com/v1") == "https://api.openai.com/v1"
    assert (
        cfg.normalized_base_url("https://ark.cn-beijing.volces.com/api/v3")
        == "https://ark.cn-beijing.volces.com/api/v3"
    )
    assert (
        cfg.normalized_base_url("https://generativelanguage.googleapis.com/v1beta/openai")
        == "https://generativelanguage.googleapis.com/v1beta/openai"
    )
    assert (
        cfg.normalized_base_url("https://open.bigmodel.cn/api/paas/v4")
        == "https://open.bigmodel.cn/api/paas/v4"
    )

    env_file = tmp_path / ".env"
    cfg.video_api_key = "temp-secret"
    cfg.save_to_env(env_file)
    assert os.environ.get("VIDEO_API_KEY") == "temp-secret"
    cfg.video_api_key = ""
    cfg.save_to_env(env_file)
    assert "VIDEO_API_KEY" not in os.environ
    reloaded = AppConfig.load(env_path=env_file)
    assert reloaded.video_api_key == ""


def test_doc_organizer_dmy_date_filename_weight_and_no_dup_company(
    mock_llm: LLMAdapter, tmp_path: Path
):
    # 1. DD/MM/YYYY date + filename says 報價明細 despite technical body keywords
    p1 = tmp_path / "JNC產品報價明細.txt"
    p1.write_text(
        "QUOTATION\nDate: 20/05/2026\nClient: 銘祥科技實業股份有限公司\nIOT 感測 系統 通訊 監測 型錄",
        encoding="utf-8",
    )
    # 2. Filename already contains company name -> suggested name must not repeat it twice
    p2 = tmp_path / "澳門綠威能環保節能科技有限公司簡介.txt"
    p2.write_text(
        "澳門綠威能環保節能科技有限公司簡介\n成立於 2007 年，專注環保節能服務。",
        encoding="utf-8",
    )
    svc = DocOrganizerService(mock_llm)
    it1 = svc.analyze_file(p1)
    assert it1.category == "報價單"
    assert it1.doc_date == "20260520"

    it2 = svc.analyze_file(p2)
    assert it2.suggested_name.count("澳門綠威能環保節能科技有限公司") == 1


def test_kb_technical_code_query_and_single_doc_delete(
    mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    doc1 = tmp_path / "型錄-IOT控制系統(DO16).txt"
    doc1.write_text(
        "DO16 IOT 智能邏輯控制系統\n規格：16 組 Relay 控制點，支援 4G 通訊與現場手動輸出控制。",
        encoding="utf-8",
    )
    doc2 = tmp_path / "other.txt"
    doc2.write_text("普通行政公告：辦公時間為週一至週五。", encoding="utf-8")

    kb = KnowledgeBaseService(temp_db, mock_llm)
    kb.index_files([(doc1, "public"), (doc2, "public")])
    ans = kb.ask("DO16 有幾個數位輸出通道？", user_role="public")
    assert ans.has_sufficient_evidence is True
    assert any(c.filename == doc1.name for c in ans.citations)

    docs = temp_db.list_kb_documents()
    target_doc = next(d for d in docs if d["filename"] == doc2.name)
    assert temp_db.delete_kb_document(int(target_doc["doc_id"])) == 1
    assert [d["filename"] for d in temp_db.list_kb_documents()] == [doc1.name]


def test_keyword_report_big5_chinese_headers_xss_and_web_excel(
    mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    svc = KeywordReportService(mock_llm, temp_db)

    # Big5 CSV with Chinese column headers
    big5_csv = tmp_path / "sales_big5.csv"
    big5_csv.write_bytes(
        "日期,地區,產品線,金額,說明\n"
        "2026-01-15,澳門,節能,50000,IAQS專案\n"
        "2026-02-20,香港,物聯網,80000,IAQS監測\n".encode("cp950")
    )
    rep = svc.search_and_aggregate(big5_csv, ["IAQS"])
    assert rep.matched_rows == 2
    assert rep.amount_sum == 130000.0
    assert len(rep.monthly_trend) == 2
    assert len(rep.by_region) == 2

    # Web search XSS escaping + web-mode Excel structure
    fake_ws = WebSearchAdapter(
        custom_fetcher=lambda q, ch, mx: [
            WebSearchItem(
                title="<script>alert(1)</script>智慧節能新聞",
                source="測試媒體",
                published_date="2026-06-01",
                snippet="<b>摘要內容</b>",
                url="https://example.com/safe",
                channel="新聞動態",
                matched_keyword=q,
            ),
            WebSearchItem(
                title="惡意協定測試",
                source="測試媒體",
                published_date="2026-06-02",
                snippet="測試",
                url="javascript:alert(2)",
                channel="新聞動態",
                matched_keyword=q,
            ),
        ]
    )
    web_svc = KeywordReportService(mock_llm, temp_db, web_search=fake_ws)
    wrep = web_svc.search_web_and_aggregate(["節能"], online_enabled=True)
    xlsx_p, html_p = web_svc.export_report(wrep, output_dir=tmp_path)

    html_txt = html_p.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in html_txt
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_txt
    assert "javascript:alert(2)" not in html_txt

    wb = load_workbook(xlsx_p)
    sum_keys = [row[0] for row in wb["報表總覽"].iter_rows(values_only=True)]
    assert "命中金額加總" not in sum_keys
    assert "來源媒體／網站數" in sum_keys
    grp_dims = [row[0] for row in wb["分組統計"].iter_rows(min_row=2, values_only=True)]
    assert "來源網站" in grp_dims
    assert "區域" not in grp_dims
    wb.close()


def test_quote_docx_market_price_sku_extraction_heuristic_and_xss(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    # Create a 2-row merged-header quotation DOCX mirroring real JNC table layout
    docx_p = tmp_path / "merged_quote.docx"
    doc = Document()
    t = doc.add_table(rows=4, cols=10)
    r0 = ["序號", "品名/規格", "數量", "單位", "單價（拿貨價）", "單價（拿貨價）", "單價（拿貨價）", "市場價", "市場價", "市場價"]
    r1 = ["序號", "品名/規格", "數量", "單位", "USD", "MOP", "RMB", "USD", "MOP", "RMB"]
    r2 = ["1", "智水星(二合一)\nModel:IM-pH/DO-4GO-N-30W-12(含感測器)", "1", "ST", "2,040", "16,320", "14,892", "4,080", "32,640", "29,784"]
    r3 = ["2", "JNC雲端平台監控系統 Model:JNc Server-A-1-N-N(授權1年)", "1", "ST", "390", "3,120", "2,847", "780", "6,240", "5,694"]
    for ri, vals in enumerate([r0, r1, r2, r3]):
        for ci, v in enumerate(vals):
            t.rows[ri].cells[ci].text = v
    doc.save(docx_p)

    mock_config.default_currency = "HKD"
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    pv = svc.preview_products_docx(docx_p)
    assert pv["selected_column"]["is_market"] is True
    assert pv["selected_column"]["currency"] == "MOP"

    cnt = svc.import_products_docx(docx_p)
    assert cnt == 2
    p_im = temp_db.get_product("IM-pH/DO-4GO-N-30W-12")
    p_srv = temp_db.get_product("JNc Server-A-1-N-N")
    assert p_im is not None and p_im["unit_price"] == 32640.0 and p_im["cost_price"] == 16320.0
    assert p_srv is not None and p_srv["unit_price"] == 6240.0

    # Heuristic extraction: 85折 after comma, Chinese numeral 兩台, prefix 報價：型號
    ext = svc.extract_requirements("我要3臺智水星，打85折；需要移動式攝影機 MIEC 兩台；報價：型號IAQS 5台")
    assert ext[0]["qty"] == 3 and ext[0]["discount_rate"] == 0.15
    assert ext[1]["qty"] == 2 and ext[1]["sku_or_name"] == "移動式攝影機 MIEC"
    assert ext[2]["qty"] == 5 and ext[2]["sku_or_name"] == "IAQS"

    # Export includes currency and escapes XSS in customer_name
    draft = svc.calculate_quote(
        "<script>bad()</script>客戶",
        [{"sku_or_name": "現場安裝費", "qty": 1, "unit_price": 2500.0, "manual_price": True}],
    )
    assert draft.currency == "HKD"
    assert draft.items[0].match_status == "自訂品項"
    html_p, xlsx_p = svc.export_quote(draft, output_dir=tmp_path)
    html_txt = html_p.read_text(encoding="utf-8")
    assert "HKD" in html_txt
    assert "<script>bad()</script>" not in html_txt
    assert "&lt;script&gt;bad()&lt;/script&gt;" in html_txt


def test_image_finder_corrupt_file_and_blue_detection(
    ensure_test_data: Path, mock_llm: LLMAdapter, tmp_path: Path
):
    svc = ImageFinderService(mock_llm)
    corrupt = tmp_path / "broken.png"
    corrupt.write_bytes(b"not-a-valid-image")
    res_bad = svc.inspect_image(corrupt, "右上角紅色圓形接頭")
    assert res_bad.matched is False
    assert res_bad.review_status == "讀取失敗"

    img_dir = ensure_test_data / "module5_images"
    blue_img = img_dir / "panel_07_miss_blue.png"
    red_img = img_dir / "panel_01_hit.png"
    res_blue = svc.inspect_batch([blue_img, red_img], "藍色方形按鈕")
    assert res_blue[0].matched is True
    assert res_blue[1].matched is False


def test_legacy_doc_fallback_parser(tmp_path: Path):
    fake_doc = tmp_path / "legacy_invoice.doc"
    fake_doc.write_bytes(b"\xd0\xcf\x11\xe0" + "澳門綠威能環保節能科技有限公司發票明細".encode("utf-16le"))
    parsed = parse_document(fake_doc)
    assert not parsed.is_empty
    assert "澳門綠威能" in parsed.text
    assert ".doc" in parsed.warning


def test_ui_improvements_inspector_persistence_config_sync_and_video_validation(
    ensure_test_data: Path, mock_config: AppConfig, tmp_path: Path
):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "ui_imp.db")

    # 1. DocOrganizerView inspector edits persist across row switch
    win.doc_view.on_load_sample_data()
    items = win.doc_service.analyze_batch(win.doc_view.file_list.get_file_paths()[:2])
    win.doc_view._on_analyze_done(items)
    win.doc_view.detail_summary.setPlainText("人工更新後摘要")
    win.doc_view.detail_actions.setPlainText("人工更新待辦")
    win.doc_view.table.selectRow(1)
    win.doc_view.table.selectRow(0)
    app.processEvents()
    assert win.doc_view.items[0].summary_points == ["人工更新後摘要"]
    assert win.doc_view.items[0].action_items == ["人工更新待辦"]

    # 2. QuoteGeneratorView immediately updates currency on on_config_changed
    win.quote_view.on_load_sample_data()
    win.quote_view._on_extracted(
        win.quote_service.extract_requirements(win.quote_view.req_text.toPlainText())
    )
    assert "HKD" in win.quote_view.lbl_grand.text()
    win.config.default_currency = "MOP"
    win.quote_view.on_config_changed()
    assert "MOP" in win.quote_view.lbl_grand.text()

    # 3. VideoStudioView: shot_no read-only, invalid duration reverts cleanly, config sync updates button
    scenes = win.video_service.generate_storyboard("測試主題", "客戶", 30, "科技風", "")
    win.video_view._on_storyboard_ready(scenes)
    assert not (win.video_view.table.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable)
    orig_sec = win.video_view.scenes[0].duration_sec
    win.video_view.table.item(0, 1).setText("abc")
    app.processEvents()
    assert win.video_view.table.item(0, 1).text() == str(orig_sec)

    win.config.ai_mode = "live"
    win.config.video_api_base_url = "https://example.com/api/v3"
    win.config.video_api_key = "key123"
    win.video_view.on_config_changed()
    assert "生成 AI 影片" in win.video_view.btn_video.text()

    win.close()
