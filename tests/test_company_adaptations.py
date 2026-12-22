"""End-to-end tests for company-specific AI adaptations & modernized 2026 UI."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from docx import Document
from openpyxl import Workbook, load_workbook
from PySide6.QtWidgets import QApplication

from core.cad_parser import prepare_drawing
from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.video_adapter import VideoAdapter
from core.video_clipper import find_ffmpeg_bins, probe_video_info
from core.web_search_adapter import WebSearchAdapter, WebSearchItem
from services.image_finder import ImageFinderService
from services.keyword_report import KeywordReportService
from services.knowledge_base import KnowledgeBaseService
from services.quote_generator import QuoteGeneratorService
from services.video_studio import VideoStudioService
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_adaptation_1_reference_template_docx_xlsx_fx_and_client_proposal(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    mock_config.company_name = "示範系統整合有限公司"
    mock_config.default_currency = "HKD"

    # 1. Test Excel (.xlsx) price list import & blank CSV template export
    q_svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    blank_csv = q_svc.export_blank_pricelist_template(tmp_path / "blank_pricelist.csv")
    assert blank_csv.exists()

    pl_xlsx = tmp_path / "company_pricelist.xlsx"
    wb_pl = Workbook()
    ws_pl = wb_pl.active
    ws_pl.append(["料號", "品名", "單位", "單價", "幣別", "規格"])
    ws_pl.append(["GW-100", "雲端記錄傳輸主機", "臺", 7500, "HKD", "含 WiFi 與 4G 通訊"])
    ws_pl.append(["CTRL-08", "智慧空調控制器", "臺", 1200, "MOP", "分離式空調排程控制器"])
    wb_pl.save(pl_xlsx)
    assert q_svc.import_products_excel(pl_xlsx) == 2

    kb_doc = tmp_path / "profile.txt"
    kb_doc.write_text("示範系統整合有限公司專注企業節能、物聯網空氣品質與設備智慧管理。", encoding="utf-8")
    kb_svc = KnowledgeBaseService(temp_db, mock_llm)
    kb_svc.index_files([(kb_doc, "public")])

    # 2. Deterministic FX conversion from MOP -> HKD
    draft = q_svc.calculate_quote(
        customer_name="測試客戶有限公司",
        raw_items=[
            {"sku_or_name": "GW-100", "qty": 1, "discount_rate": 0.0, "notes": "主控台"},
            {"sku_or_name": "CTRL-08", "qty": 4, "discount_rate": 0.0, "notes": "終端節點"},
        ],
        project_name="辦公大樓空調智慧控制專案",
        auto_convert_currency=True,
    )
    assert draft.currency == "HKD"
    assert len(draft.warnings) == 0
    assert "匯率換算" in draft.items[1].notes
    assert draft.items[1].unit_price < 1200.0

    # 3. User-supplied Word (.docx) reference quotation template filling (preserves layout & signature)
    ref_docx = tmp_path / "user_ref_quote.docx"
    rd = Document()
    rd.add_heading("客戶自有抬頭 — QUOTATION", level=1)
    mt = rd.add_table(rows=3, cols=2)
    mt.rows[0].cells[0].text, mt.rows[0].cells[1].text = "Ref No:", "OLD-001"
    mt.rows[1].cells[0].text, mt.rows[1].cells[1].text = "Client:", "舊客戶"
    mt.rows[2].cells[0].text, mt.rows[2].cells[1].text = "Project:", "舊專案"
    it_tbl = rd.add_table(rows=3, cols=6)
    for ci, h in enumerate(["序", "品名/規格", "數量", "單位", "單價", "總價"]):
        it_tbl.rows[0].cells[ci].text = h
    it_tbl.rows[1].cells[0].text, it_tbl.rows[1].cells[1].text = "1", "舊樣本品項"
    it_tbl.rows[2].cells[0].text, it_tbl.rows[2].cells[5].text = "總價合計：", "0"
    rd.add_paragraph("專屬條款：本表為使用者提供之自有格式。")
    rd.save(ref_docx)

    filled_docx = q_svc.export_quote_from_template(draft, ref_docx, output_dir=tmp_path / "out_docx")
    assert filled_docx.exists()
    out_doc = Document(str(filled_docx))
    full_txt = "\n".join(p.text for p in out_doc.paragraphs) + "\n" + "\n".join(
        c.text for t in out_doc.tables for r in t.rows for c in r.cells
    )
    assert "客戶自有抬頭" in full_txt
    assert "專屬條款：本表為使用者提供之自有格式。" in full_txt
    assert "測試客戶有限公司" in full_txt
    assert "辦公大樓空調智慧控制專案" in full_txt
    assert "雲端記錄傳輸主機" in full_txt
    assert "舊樣本品項" not in full_txt
    assert f"{draft.grand_total:,.2f}" in full_txt

    # 4. User-supplied Excel (.xlsx) reference quotation template filling
    ref_xlsx = tmp_path / "user_ref_quote.xlsx"
    wb_ref = Workbook()
    ws_ref = wb_ref.active
    ws_ref["A1"], ws_ref["B1"] = "報價單號", "OLD"
    ws_ref["A2"], ws_ref["B2"] = "客戶名稱", "OLD"
    ws_ref.append(["序號", "品名", "數量", "單位", "單價", "小計"])
    ws_ref.append([1, "舊品項", 1, "台", 100, 100])
    ws_ref.append(["總價合計", "", "", "", "", 100])
    wb_ref.save(ref_xlsx)

    filled_xlsx = q_svc.export_quote_from_template(draft, ref_xlsx, output_dir=tmp_path / "out_xlsx")
    assert filled_xlsx.exists()
    wb_chk = load_workbook(filled_xlsx)
    ws_chk = wb_chk.active
    assert ws_chk["B1"].value == draft.quote_no
    assert ws_chk["B2"].value == "測試客戶有限公司"
    all_vals = [ws_chk.cell(r, c).value for r in range(1, ws_chk.max_row + 1) for c in range(1, ws_chk.max_column + 1)]
    assert draft.grand_total in all_vals
    assert any("雲端記錄傳輸主機" in str(v) for v in all_vals)
    wb_chk.close()

    # 5. AI Client Solution Proposal (.docx + .html)
    prop_docx, prop_html = q_svc.generate_client_proposal(
        draft,
        client_pain_points="夜間空調忘記關閉耗電嚴重，需集中物聯網排程控制",
        kb_service=kb_svc,
        output_dir=tmp_path,
    )
    assert prop_docx.exists() and prop_html.exists()
    assert "辦公大樓空調智慧控制專案" in prop_html.read_text(encoding="utf-8")


def test_adaptation_2_tender_radar_enrichment_digest_push_and_ffmpeg_highlight_clipper(
    mock_llm: LLMAdapter, mock_config: AppConfig, temp_db: WorkbenchDB, tmp_path: Path
):
    # A. Tender / Daily News / Video enrichment + Digest Push (local safe fallback)
    def fake_fetcher(_q, _ch, _lim):
        return [
            WebSearchItem(
                title="澳門環保局公開招標：公共建築空調智慧節能與空氣品質監測系統",
                source="澳門特別行政區政府公報",
                published_date="2026-12-20",
                snippet="公開競投項目，遞交標書截標日期：2027-01-15，涵蓋 IAQ 與物聯網監控。",
                url="https://www.gov.mo/zh-hant/tender/123",
                channel="公開標書",
            ),
            WebSearchItem(
                title="澳門日報：本地物業引進智慧清潔機械人提升大廈管理效率",
                source="澳門日報",
                published_date="2026-12-19",
                snippet="多家商廈導入自動化清潔機械人與能耗管理平台。",
                url="https://www.macaodaily.com/html/2026-12/19/content_1.htm",
                channel="新聞動態",
            ),
            WebSearchItem(
                title="智慧建築節能監測實景介紹",
                source="YouTube",
                published_date="2026-12-18",
                snippet="展示空調物聯網控制與碳中和減排成果。",
                url="https://www.youtube.com/watch?v=demo123",
                channel="行業視頻",
            ),
        ]

    k_svc = KeywordReportService(mock_llm, temp_db, web_search=WebSearchAdapter(custom_fetcher=fake_fetcher))
    rep = k_svc.search_web_and_aggregate(
        ["節能", "空氣品質", "機械人"],
        online_enabled=True,
        target_sites=["gov.mo", "macaodaily.com"],
    )
    assert rep.matched_rows == 3
    tender_rec = next(r for r in rep.matched_records if r["item_type"] == "公開標書")
    assert tender_rec["deadline"] == "2027-01-15"
    assert tender_rec["relevance_score"] >= 75
    assert "投標" in tender_rec["recommended_action"]

    push_res = k_svc.push_report_digest(rep, output_dir=tmp_path)
    assert push_res.delivered is True
    assert Path(push_res.digest_md_path).exists()
    assert Path(push_res.digest_html_path).exists()

    # B. Real FFmpeg highlight clipping & short-video stitching
    ffmpeg, _ = find_ffmpeg_bins()
    assert ffmpeg is not None, "FFmpeg is expected to be installed on this machine"
    src_mp4 = tmp_path / "demo_long.mp4"
    # Synthesize a fast 8-second test video using FFmpeg
    subprocess.run(
        [
            ffmpeg, "-y",
            "-f", "lavfi", "-i", "testsrc=duration=8:size=640x360:rate=15",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(src_mp4),
        ],
        capture_output=True,
        check=True,
        timeout=30,
    )
    srt_path = src_mp4.with_suffix(".srt")
    srt_path.write_text(
        "1\n00:00:00,500 --> 00:00:02,500\n大家好，今天介紹一般行政流程。\n\n"
        "2\n00:00:03,000 --> 00:00:05,000\n重點展示綠威能 IAQ 空氣品質監測與空調智慧節能系統。\n\n"
        "3\n00:00:05,500 --> 00:00:07,500\n透過物聯網自動控制，大幅降低大廈能耗成本。\n",
        encoding="utf-8",
    )

    v_svc = VideoStudioService(mock_llm, VideoAdapter(mock_config), temp_db)
    clips = v_svc.analyze_video_highlights(
        src_mp4,
        business_keywords=["空氣品質", "節能", "物聯網"],
        subtitle_path=srt_path,
        max_clips=2,
        clip_duration=2.0,
    )
    assert len(clips) >= 1
    assert all(c.relevance_score >= 70 for c in clips)

    reel = v_svc.cut_highlight_short_video(
        src_mp4,
        clips,
        aspect_mode="9:16",
        project_title="綠威能節能精華",
        output_dir=tmp_path / "reels",
    )
    assert reel.success is True
    out_vid = Path(reel.output_video_path)
    assert out_vid.exists() and out_vid.stat().st_size > 1000
    info = probe_video_info(out_vid)
    assert info["width"] == 720 and info["height"] == 1280


def test_adaptation_3_dxf_engineering_drawing_property_inspection_and_reports(
    mock_llm: LLMAdapter, temp_db: WorkbenchDB, tmp_path: Path
):
    # Create a real ASCII CAD .dxf engineering floorplan with HVAC/Sensor blocks & layers
    dxf_path = tmp_path / "mep_floorplan.dxf"
    dxf_content = "\n".join(
        [
            "0", "SECTION", "2", "ENTITIES",
            "0", "LINE", "8", "WALLS", "10", "0", "20", "0", "11", "100", "21", "0",
            "0", "LINE", "8", "WALLS", "10", "100", "20", "0", "11", "100", "21", "60",
            "0", "LINE", "8", "WALLS", "10", "100", "20", "60", "11", "0", "21", "60",
            "0", "LINE", "8", "WALLS", "10", "0", "20", "60", "11", "0", "21", "0",
            "0", "INSERT", "8", "HVAC", "2", "AC_R_CTRL", "10", "20", "20", "30",
            "0", "INSERT", "8", "HVAC", "2", "AC_R_CTRL", "10", "50", "20", "30",
            "0", "INSERT", "8", "SENSORS", "2", "IAQS_SENSOR", "10", "80", "20", "30",
            "0", "TEXT", "8", "ANNOT", "10", "10", "20", "52", "1", "3F MEP HVAC & IAQ Plan",
            "0", "ENDSEC", "0", "EOF",
        ]
    )
    dxf_path.write_text(dxf_content, encoding="utf-8")

    meta = prepare_drawing(dxf_path)
    assert meta.file_type == "dxf"
    assert meta.blocks == {"AC_R_CTRL": 2, "IAQS_SENSOR": 1}
    assert "HVAC" in meta.layers and "SENSORS" in meta.layers
    assert Path(meta.preview_image_path).exists()

    img_svc = ImageFinderService(mock_llm, temp_db)
    res = img_svc.inspect_image(
        dxf_path,
        target_description="清點空調控制器與 IAQS 點位",
        analysis_mode="engineering_drawing",
    )
    assert res.matched is True
    assert "AC_R_CTRL×2" in res.structured_summary
    assert "IAQS_SENSOR×1" in res.structured_summary

    docx_p, html_p, xlsx_p = img_svc.export_inspection_report(
        [res],
        project_title="3F 機電工程圖審查報告",
        analysis_mode="engineering_drawing",
        output_dir=tmp_path / "insp_out",
    )
    assert docx_p.exists() and html_p.exists() and xlsx_p.exists()
    wb = load_workbook(xlsx_p)
    assert "內部巡查整改追蹤表" in wb.sheetnames
    wb.close()


def test_modernized_ui_shell_and_new_controls_smoke(mock_config: AppConfig, tmp_path: Path):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "modern_ui.db")

    # Verify neutral branding & modernized shell elements exist
    assert "綠威能" not in win.windowTitle()
    assert "GreenPower" not in win.windowTitle()
    assert win.header_bar is not None
    assert win.sidebar_frame is not None
    assert win.quote_view.template_path_edit is not None
    assert win.quote_view.btn_proposal is not None
    assert win.quote_view.btn_export_docx is not None
    assert win.report_view.btn_push is not None
    assert win.image_view.btn_export_report is not None
    assert win.video_view.mode_tabs.count() == 2

    # Switch across all categorized views & dark mode + 14pt
    win.toggle_theme()
    win.increase_font_size()
    for idx in range(len(win.module_entries)):
        win.navigate_to_module(idx)
        app.processEvents()
        assert win.stack.currentIndex() == idx

    win.close()
