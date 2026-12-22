"""Regression test suite covering all 19 Round-3 chaos stress-test bugs (R3-H1..H5, M1..M11, L1..L3)."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from docx import Document
from openpyxl import Workbook
from PIL import Image

from core.cad_parser import prepare_drawing
from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import parse_document
from core.llm_adapter import LLMAdapter
from core.notifier import build_digest_files
from core.video_adapter import VideoAdapter
from core.video_clipper import VideoHighlightClip, find_ffmpeg_bins, render_highlight_reel
from core.web_material_fetcher import _ArticleHTMLParser, resolve_google_news_url
from services.image_finder import ImageFinderService, ImageMatchResult
from services.keyword_report import KeywordReportService
from services.quote_generator import QuoteGeneratorService


def _make_mp4(dest: Path, duration_sec: int = 3) -> Path:
    ffmpeg, _ = find_ffmpeg_bins()
    assert ffmpeg, "FFmpeg required"
    cmd = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i", f"testsrc=duration={duration_sec}:size=320x240:rate=15",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-an",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and dest.exists()
    return dest


# ---------------------------------------------------------------------------
# HIGH (R3-H1 .. R3-H5)
# ---------------------------------------------------------------------------


def test_r3_h1_m1_m2_keyword_report_tz_iso_malformed_csv_and_dup_int_str_headers(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    svc = KeywordReportService(mock_llm, temp_db)

    # R3-H1: ISO-8601 tz-aware timestamps (Z and +08:00) filter cleanly without TypeError
    iso_csv = tmp_path / "tz_dates.csv"
    iso_csv.write_text(
        "date,amount,description\n"
        "2026-03-15T10:00:00Z,1000,智慧節能感測器\n"
        "2026-03-31T23:00:00Z,2500,智慧節能主機\n"
        "2026-04-05T08:00:00Z,9999,智慧節能超出範圍\n",
        encoding="utf-8",
    )
    rep_tz = svc.search_and_aggregate(iso_csv, ["智慧節能"], start_date="2026-03-01", end_date="2026-03-31")
    assert rep_tz.matched_rows == 2
    assert rep_tz.amount_sum == pytest.approx(3500.0)

    # R3-M1: Malformed CSV with inconsistent column count does not crash with ParserError
    bad_csv = tmp_path / "ragged.csv"
    bad_csv.write_text(
        "date,amount,description\n"
        "2026-03-01,500,智慧節能正常列\n"
        "2026-03-02,100,多出,太多,欄位,異常列\n"
        "2026-03-03,800,智慧節能第二列\n",
        encoding="utf-8",
    )
    rep_bad = svc.search_and_aggregate(bad_csv, ["智慧節能"])
    assert rep_bad.matched_rows >= 2

    # R3-M2: Excel having BOTH int header 1 and str header '1' does not crash
    dup_xlsx = tmp_path / "dup_int_str.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append([1, "1", "說明", "金額"])
    ws.append(["A", "B", "智慧節能測試", 1200])
    wb.save(dup_xlsx)
    rep_dup = svc.search_and_aggregate(dup_xlsx, ["智慧節能"])
    assert rep_dup.matched_rows == 1


def test_r3_h2_parse_corrupt_xlsx_does_not_leak_windows_file_handle(tmp_path: Path):
    xlsx_p = tmp_path / "broken_sheet.xlsx"
    wb = Workbook()
    wb.active.append(["hello"])
    wb.save(xlsx_p)

    # Corrupt xl/worksheets/sheet1.xml inside the zip so iter_rows() raises midway
    corrupt_p = tmp_path / "corrupt_sheet.xlsx"
    with zipfile.ZipFile(xlsx_p, "r") as zin, zipfile.ZipFile(corrupt_p, "w") as zout:
        for item in zin.infolist():
            if item.filename == "xl/worksheets/sheet1.xml":
                zout.writestr(item, b"<worksheet><sheetData><row><c><v>UNCLOSED")
            else:
                zout.writestr(item, zin.read(item.filename))

    parsed = parse_document(corrupt_p)
    assert parsed.warning  # gracefully caught
    # On Windows, deleting the file immediately MUST succeed (zero WinError 32 handle leak!)
    corrupt_p.unlink()
    assert not corrupt_p.exists()


def test_r3_h3_l2_ffmpeg_concat_handles_single_quote_path_and_md_newlines(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    quote_dir = tmp_path / "O'Brien_temp"
    quote_dir.mkdir(parents=True, exist_ok=True)
    src_mp4 = _make_mp4(quote_dir / "src.mp4", duration_sec=4)

    # Force tempfile.TemporaryDirectory to allocate inside O'Brien_temp
    orig_td = tempfile.TemporaryDirectory
    monkeypatch.setattr(
        tempfile,
        "TemporaryDirectory",
        lambda *a, **kw: orig_td(dir=str(quote_dir)),
    )

    clips = [
        VideoHighlightClip(1, 0.0, 1.5, "標題含\n換行|豎線", "理由含\n換行|分隔"),
        VideoHighlightClip(2, 2.0, 3.5, "第二段", "正常理由"),
    ]
    res = render_highlight_reel(src_mp4, clips, output_dir=quote_dir / "out", project_title="測試")
    assert res.success is True
    assert Path(res.output_video_path).exists()

    # R3-L2: Markdown table row has no embedded raw newlines or unescaped pipes
    md_lines = Path(res.report_md_path).read_text(encoding="utf-8").splitlines()
    data_rows = [ln for ln in md_lines if ln.startswith("| 1 |")]
    assert len(data_rows) == 1
    assert data_rows[0].count("|") == 6

    # Also test VideoAdapter._stitch_shot_videos + export_storyboard_pack markdown escaping
    out_stitch = quote_dir / "stitched.mp4"
    stitched = VideoAdapter(mock_config)._stitch_shot_videos([src_mp4, src_mp4], out_stitch)
    assert stitched.exists() and stitched.stat().st_size > 500
    _, sb_md = VideoAdapter(mock_config).export_storyboard_pack(
        {"topic": "換行測試"},
        [{"shot_no": 1, "duration_sec": 5, "visual": "A\nB|C", "voiceover": "D\nE", "prompt": "F\nG"}],
        output_dir=quote_dir / "sb",
    )
    sb_rows = [ln for ln in sb_md.read_text(encoding="utf-8").splitlines() if ln.startswith("| 1 |")]
    assert len(sb_rows) == 1 and sb_rows[0].count("|") == 6


def test_r3_h4_unclosed_nav_does_not_drop_article_body():
    bad_html = (
        "<html><head><title>公告</title></head><body>"
        "<nav><a href='/'>首頁</a><a href='/news'>新聞</a>"  # Missing </nav>!
        "<article><h1>2026 政府大樓智慧節能採購公告</h1>"
        "<p>本案公開招標室內空氣品質監測與空調節能系統，截標日期 2026-09-30，預算澳門幣 300 萬元。</p>"
        "</article></body></html>"
    )
    parser = _ArticleHTMLParser("https://www.gov.mo/tender")
    parser.feed(bad_html)
    title, body = parser.extract()
    assert title == "公告"
    assert "智慧節能採購公告" in body
    assert "300 萬元" in body


def test_r3_h5_dxf_extreme_finite_coordinates_do_not_overflow(tmp_path: Path):
    dxf_p = tmp_path / "extreme.dxf"
    dxf_p.write_text(
        "0\nSECTION\n2\nENTITIES\n"
        "0\nLINE\n8\nWALL\n10\n-1e308\n20\n-1e308\n11\n1e308\n21\n1e308\n"
        "0\nCIRCLE\n8\nDEV\n10\n50\n20\n50\n40\n1e308\n"
        "0\nLINE\n8\nWALL\n10\n0\n20\n0\n11\n100\n21\n50\n"
        "0\nENDSEC\n0\nEOF\n",
        encoding="utf-8",
    )
    info = prepare_drawing(dxf_p)
    assert info.warning == ""
    assert Path(info.preview_image_path).exists()


# ---------------------------------------------------------------------------
# MEDIUM & LOW (R3-M3 .. R3-M11, R3-L1, R3-L3)
# ---------------------------------------------------------------------------


def test_r3_m3_and_l1_notifier_same_second_collision_and_non_dict_records(tmp_path: Path):
    md1, html1, _ = build_digest_files("簡報1", ["節能"], "摘要", ["not_a_dict", {"title": "合法項目"}], output_dir=tmp_path)  # type: ignore[list-item]
    md2, html2, _ = build_digest_files("簡報2", ["節能"], "摘要", [{"title": "第二份"}], output_dir=tmp_path)
    assert md1 != md2 and html1 != html2
    assert md1.exists() and md2.exists() and html1.exists() and html2.exists()


def test_r3_m4_gnews_consent_wall_not_treated_as_real_publisher(monkeypatch: pytest.MonkeyPatch):
    class _ConsentResp:
        def geturl(self):
            return "https://consent.google.com/m?continue=https://news.google.com/..."

        def read(self, _n=-1):
            return b"<html><body>Before you continue to Google</body></html>"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: _ConsentResp())
    url = "https://news.google.com/rss/articles/CBMiWEFVX3lxTE5aeFczWHRQYWRZWnZpQUdWcGdnR1NLRVJVeUZhbTdiakVHZjFFLTBKOEZyNm9ON0cyckFTdjJ4WkhSTk1OU0pMUWtfcXlUdXBIVjExUEFaWEk?oc=5"
    resolved, warn = resolve_google_news_url(url)
    assert "consent.google.com" not in resolved
    assert warn != ""


def test_r3_m5_and_m6_video_adapter_poller_no_url_and_task_id_quoting(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # R3-M5: _http_poller returning succeeded with NO video_url must error_degraded, NOT submitted
    va = VideoAdapter(
        mock_config,
        http_sender=lambda _u, _p, _t: {"id": "poll_no_url", "status": "queued"},
        http_poller=lambda _tid, _t: {"id": "poll_no_url", "status": "succeeded"},
    )
    res = va.submit_video_job(
        {"topic": "無網址輪詢"},
        [{"shot_no": 1, "duration_sec": 5, "visual": "A", "prompt": "P"}],
        output_dir=tmp_path / "p_nourl",
    )
    assert res.status == "error_degraded"
    assert "未回傳" in res.message

    # R3-M6: task_id containing spaces/# is URL-encoded cleanly for GET polling
    import core.video_adapter as va_mod

    monkeypatch.setattr(va_mod.time, "sleep", lambda _s: None)
    mp4_bytes = _make_mp4(tmp_path / "encoded.mp4", duration_sec=2).read_bytes()
    seen_poll_paths: list[str] = []

    class _SpecialIdHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": "task #123/abc", "status": "queued"}).encode("utf-8"))

        def do_GET(self):
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            if "/tasks/" in self.path:
                seen_poll_paths.append(self.path)
                resp = {"id": "task #123/abc", "status": "succeeded", "content": {"video_url": f"{host}/v.mp4"}}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))
                return
            if self.path == "/v.mp4":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(mp4_bytes)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _SpecialIdHandler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cfg = AppConfig(
            ai_mode="auto",
            llm_base_url=f"{base}/v1",
            llm_api_key="sk-test",
            video_model_name="doubao-seedance-2-5-260628",
        )
        res2 = VideoAdapter(cfg).submit_video_job(
            {"topic": "特殊ID測試"},
            [{"shot_no": 1, "duration_sec": 5, "visual": "A", "prompt": "P"}],
            output_dir=tmp_path / "special_id",
        )
        assert res2.status == "completed"
        assert seen_poll_paths and "task%20%23123%2Fabc" in seen_poll_paths[0]
    finally:
        srv.shutdown()


def test_r3_m7_m8_l3_quote_qty_keyword_proposal_collision_and_valid_days_overflow(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    temp_db.upsert_products(
        [{"sku": "IAQ-1", "name": "IAQS 感測器", "unit": "台", "unit_price": 2000.0, "currency": "HKD", "tax_rate": 0.05}]
    )
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)

    # R3-M7: "數量 5" & "數量：3" parsed cleanly
    parsed = svc._heuristic_extract("IAQS 感測器 數量 5，智慧控制主機 數量：3")
    assert len(parsed) == 2
    assert parsed[0]["qty"] == 5 and "數量" not in parsed[0]["sku_or_name"]
    assert parsed[1]["qty"] == 3 and "數量" not in parsed[1]["sku_or_name"]

    # R3-L3: valid_days=10**9 clamped cleanly without OverflowError
    draft = svc.calculate_quote("大數測試客戶", [{"sku_or_name": "IAQ-1", "qty": 1}], valid_days=10**9)
    assert len(draft.valid_until) == 10

    # R3-M8: Same-second generate_client_proposal does not overwrite earlier files
    d1, h1 = svc.generate_client_proposal(draft, output_dir=tmp_path / "prop")
    d2, h2 = svc.generate_client_proposal(draft, output_dir=tmp_path / "prop")
    assert d1 != d2 and h1 != h2
    assert d1.exists() and d2.exists()


def test_r3_m9_m10_m11_image_finder_transparent_png_collision_and_webp_docx(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, tmp_path: Path
):
    svc = ImageFinderService(mock_llm, temp_db)

    # R3-M9: Fully transparent PNG with hidden red RGB (255,0,0,0) must NOT falsely hit red detector
    trans_png = tmp_path / "transparent_red.png"
    Image.new("RGBA", (120, 120), (255, 0, 0, 0)).save(trans_png, format="PNG")
    res_t = svc.inspect_batch([trans_png], target_description="右上角紅色圓形接頭")
    assert res_t[0].matched is False

    # R3-M11: .webp inspection photo embeds cleanly into Word report (inline_shapes >= 1)
    webp_p = tmp_path / "site_photo.webp"
    Image.new("RGB", (160, 120), (40, 120, 200)).save(webp_p, format="WEBP")
    item = ImageMatchResult(
        image_path=str(webp_p),
        filename="site_photo.webp",
        matched=True,
        confidence=0.88,
        bucket="命中",
        location_desc="現場牆面",
        reason="測試 WebP 嵌入",
        preview_image_path=str(webp_p),
    )

    # R3-M10: Same-second export_inspection_report & export_results_csv do not overwrite each other
    d1, h1, x1 = svc.export_inspection_report([item], project_title="巡查1", output_dir=tmp_path / "rep")
    d2, h2, x2 = svc.export_inspection_report([item], project_title="巡查2", output_dir=tmp_path / "rep")
    assert d1 != d2 and h1 != h2 and x1 != x2
    assert len(Document(str(d1)).inline_shapes) == 1

    c1 = svc.export_results_csv([item], output_dir=tmp_path / "csv")
    c2 = svc.export_results_csv([item], output_dir=tmp_path / "csv")
    assert c1 != c2 and c1.exists() and c2.exists()
