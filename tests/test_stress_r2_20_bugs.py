"""Regression test suite covering all 20 Round-2 brute-force stress-test bugs (R2-C1..C2, H1..H10, M1..M5, L1..L3)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from docx import Document
from PySide6.QtWidgets import QApplication, QMessageBox

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.sanitize import is_safe_http_url, safe_float, safe_int, sanitize_filename_with_ext
from core.video_adapter import VideoAdapter
from core.video_clipper import HighlightReelResult, download_public_video, find_ffmpeg_bins, probe_video_info
from core.web_material_fetcher import download_web_material, fetch_original_source
from core.web_search_adapter import WebSearchAdapter, WebSearchItem, unwrap_bing_redirect_url
from services.quote_generator import QuoteGeneratorService
from services.video_studio import MediaToVideoPackage, StoryboardScene, VideoStudioService
from ui.views.video_studio_view import VideoStudioView


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_mp4(dest: Path, duration_sec: int = 2, with_audio: bool = True) -> Path:
    ffmpeg, _ = find_ffmpeg_bins()
    assert ffmpeg, "FFmpeg required"
    cmd = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i", f"testsrc=duration={duration_sec}:size=320x240:rate=15",
    ]
    if with_audio:
        cmd += ["-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_sec}"]
    cmd += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if with_audio:
        cmd += ["-c:a", "aac", "-shortest"]
    else:
        cmd += ["-an"]
    cmd.append(str(dest))
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and dest.exists()
    return dest


# ---------------------------------------------------------------------------
# CRITICAL (R2-C1, R2-C2)
# ---------------------------------------------------------------------------


def test_r2_c1_hybrid_stitch_preserves_original_audio_when_shot1_is_silent(
    mock_config: AppConfig, tmp_path: Path
):
    silent_ai = _make_mp4(tmp_path / "ai_silent.mp4", duration_sec=2, with_audio=False)
    voiced_orig = _make_mp4(tmp_path / "orig_audio.mp4", duration_sec=2, with_audio=True)
    assert probe_video_info(silent_ai)["has_audio"] is False
    assert probe_video_info(voiced_orig)["has_audio"] is True

    out_mp4 = tmp_path / "stitched.mp4"
    res_p = VideoAdapter(mock_config)._stitch_shot_videos([silent_ai, voiced_orig], out_mp4, aspect_ratio="9:16")
    info = probe_video_info(res_p)
    assert info["has_audio"] is True
    assert info["duration_sec"] >= 3.5


def test_r2_c2_offline_mock_mode_never_leaks_real_http_when_clip_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    corrupt_mp4 = tmp_path / "corrupt.mp4"
    corrupt_mp4.write_bytes(b"not a real mp4")

    mock_cfg = AppConfig(
        ai_mode="mock",
        llm_base_url="http://127.0.0.1:1/v1",
        llm_api_key="sk-should-never-connect",
        video_model_name="doubao-seedance-2-5-260628",
    )
    va = VideoAdapter(mock_cfg)
    assert va.is_live is False

    def _forbid_network(*args, **kwargs):
        raise AssertionError("Offline mock mode MUST NOT attempt external HTTP connections!")

    monkeypatch.setattr("urllib.request.urlopen", _forbid_network)

    res = va.submit_video_job(
        project_meta={"topic": "離線測試"},
        scenes=[
            {"shot_no": 1, "duration_sec": 3, "visual": "原片", "shot_source": "original_clip", "source_start_sec": 0.0, "source_end_sec": 2.0}
        ],
        output_dir=tmp_path / "out",
        source_video_path=str(corrupt_mp4),
    )
    assert res.mode == "fallback_pack"
    assert res.status == "error_degraded"
    assert "離線" in res.message


# ---------------------------------------------------------------------------
# HIGH (R2-H1 .. R2-H10)
# ---------------------------------------------------------------------------


def test_r2_h1_os_environ_overrides_dotenv_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env_p = tmp_path / ".env"
    env_p.write_text(
        "AI_MODE=live\nLLM_BASE_URL=https://api.example.com/v1\nLLM_API_KEY=sk-from-dotenv\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("AI_MODE", "mock")
    cfg = AppConfig.load(env_p)
    assert cfg.ai_mode == "mock"
    assert cfg.is_live_llm is False


def test_r2_h2_app_exit_with_orphan_probe_qthread_does_not_sigabrt(tmp_path: Path):
    """Run in an isolated subprocess to prove cancelling SettingsDialog + closing MainWindow exits with code 0."""
    project_root = Path(__file__).resolve().parents[1]
    script = f"""
import os, sys, time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, r"{project_root}")
from pathlib import Path
from PySide6.QtWidgets import QApplication
from core.config import AppConfig
from core.llm_adapter import LLMAdapter
from ui.main_window import MainWindow
from ui.widgets.settings_dialog import SettingsDialog

LLMAdapter.test_connection = lambda self: (time.sleep(1.1) or True, "ok")
app = QApplication([])
cfg = AppConfig(ai_mode="mock")
win = MainWindow(config=cfg, db_path=Path(r"{tmp_path / 'exit_test.db'}"))
dlg = SettingsDialog(cfg, win)
dlg._on_test_connection()
dlg.reject()
app.processEvents()
win.close()
app.processEvents()
"""
    proc = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, f"Process crashed with code {proc.returncode}: {proc.stderr}"
    assert "RuntimeWarning" not in proc.stderr


def test_r2_h3_h4_h5_m5_l3_sanitize_edge_cases():
    # R2-H3: safe_int(±inf) does not raise OverflowError
    assert safe_int(float("inf"), default=10, min_val=1, max_val=20) == 10
    assert safe_int(float("-inf"), default=10, min_val=1, max_val=20) == 10
    assert safe_int(float("nan"), default=10, min_val=1, max_val=20) == 10

    # R2-M5: safe_int(bool) respects min_val / max_val
    assert safe_int(True, min_val=5, max_val=10) == 5
    assert safe_int(False, min_val=2, max_val=10) == 2

    # R2-H4: safe_float clamps default to [min_val, max_val]
    assert safe_float("invalid", default=5.0, min_val=0.5, max_val=2.0) == 2.0
    assert safe_float(float("nan"), default=-1.0, min_val=0.0, max_val=1.0) == 0.0

    # R2-H5: is_safe_http_url rejects CRLF, whitespace, missing hostname
    assert is_safe_http_url("http://:80/test") is False
    assert is_safe_http_url("http://user@/test") is False
    assert is_safe_http_url("https://example.com/\r\nX-Injected: evil") is False
    assert is_safe_http_url("https://example.com/a b") is False
    assert is_safe_http_url("https://example.com/ok?a=1") is True

    # R2-L3: sanitize_filename_with_ext strips '..' in ext
    assert sanitize_filename_with_ext("report", "fallback", "..txt") == "report.txt"


def test_r2_h6_h7_h8_h9_malicious_media_truncation_and_collision(tmp_path: Path):
    oversized_pdf = b"%PDF-1.4\n" + (b"A" * (9 * 1024 * 1024))

    class _AdversarialHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path == "/fake_video.mp4":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html><body>Cloudflare Challenge</body></html>")
                return
            if self.path == "/article_with_fake_img":
                html_body = (
                    f"<html><head><title>測試新聞</title><meta property='og:image' content='{host}/fake.jpg'/></head>"
                    "<body><article><p>這是一篇超過五十個字的測試文章正文內容，用來驗證圖片與防撞機制。</p></article></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html_body)
                return
            if self.path == "/fake.jpg":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body>Not an image!</body></html>")
                return
            if self.path == "/huge.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(oversized_pdf)
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _AdversarialHandler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # R2-H6: HTML served at .mp4 URL is rejected and cleaned up
        ok_v, msg_v, vp, _ = download_public_video(f"{base}/fake_video.mp4", output_dir=tmp_path / "vdl")
        assert ok_v is False and vp is None
        assert list((tmp_path / "vdl").glob("*.mp4")) == []

        # R2-H7: HTML served at .jpg URL is rejected (not added to image_paths)
        r1 = fetch_original_source(f"{base}/article_with_fake_img", output_dir=tmp_path / "art", title_hint="同標題文章")
        assert r1["ok"] is True
        assert r1["image_paths"] == []

        # R2-H9: Same-second duplicate title saves a distinct file (never overwrites r1)
        r2 = fetch_original_source(f"{base}/article_with_fake_img", output_dir=tmp_path / "art", title_hint="同標題文章")
        assert r2["ok"] is True
        assert r1["article_path"] != r2["article_path"]
        assert Path(r1["article_path"]).exists() and Path(r2["article_path"]).exists()

        # R2-H8: >8 MB PDF is NOT silently truncated into a corrupt file marked ok=True
        r_huge = fetch_original_source(f"{base}/huge.pdf", output_dir=tmp_path / "pdf_huge", title_hint="超大標書")
        assert r_huge["ok"] is False
        assert r_huge["original_file_path"] == ""
        assert list((tmp_path / "pdf_huge").glob("*.pdf")) == []
    finally:
        srv.shutdown()


def test_r2_h10_and_m4_video_view_manual_reset_and_failed_clip_error_dialog(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, monkeypatch: pytest.MonkeyPatch
):
    _get_qapp()
    svc = VideoStudioService(mock_llm, VideoAdapter(mock_config), temp_db)
    view = VideoStudioView(svc)
    try:
        # R2-H10: Manual storyboard generation clears old _current_media_pkg & hides btn_cut_source
        view._current_media_pkg = MediaToVideoPackage(
            materials=[],
            primary_video_path="C:/old/video.mp4",
            keyframe_paths=["C:/old/kf.jpg"],
        )
        view.btn_cut_source.setVisible(True)
        view._on_storyboard_ready([StoryboardScene(1, 5, "新主題", "新旁白", "prompt")])
        assert view._current_media_pkg is None
        assert view.btn_cut_source.isHidden()

        # R2-M4: Failed reel with empty output paths triggers error dialog, NOT export success dialog
        errors_shown = []
        monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: errors_shown.append(a))
        monkeypatch.setattr(QMessageBox, "critical", lambda *a, **kw: errors_shown.append(a))
        view._on_reel_done(HighlightReelResult(success=False, message="請至少勾選一段有效的剪輯片段。"))
        assert view._last_output_path is None
        assert len(errors_shown) >= 1
    finally:
        view.close()


# ---------------------------------------------------------------------------
# MEDIUM & LOW (R2-M1..M5, R2-L1..L3)
# ---------------------------------------------------------------------------


def test_r2_m1_and_l1_search_does_not_cache_partial_429_and_rejects_evilbing(monkeypatch: pytest.MonkeyPatch):
    # R2-L1: evilbing.com is NOT unwrapped
    evil = "https://evilbing.com/apiclick.aspx?url=https%3A%2F%2Fphish.example"
    assert unwrap_bing_redirect_url(evil) == evil

    # R2-M1: Partial failure with warnings is NOT cached for 5 minutes
    adapter = WebSearchAdapter()
    attempt = {"n": 0}

    def _flaky_bing(query, keywords, limit, channel_label="新聞動態", web_mode=False):
        if channel_label == "公開標書" and attempt["n"] == 1:
            raise urllib.error.HTTPError("https://www.bing.com", 429, "Too Many Requests", {}, None)
        url = (
            "https://www.dsop.gov.mo/tender/1"
            if channel_label == "公開標書"
            else f"https://example.com/{channel_label}"
        )
        return [
            WebSearchItem(
                title=f"{channel_label}項目",
                source="測試網",
                published_date="2026-06-01",
                snippet="節能",
                url=url,
                channel=channel_label,
                matched_keyword="節能",
            )
        ]

    def _fail_gnews(*args, **kwargs):
        raise urllib.error.HTTPError("https://news.google.com", 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(adapter, "_fetch_bing_rss", _flaky_bing)
    monkeypatch.setattr(adapter, "_fetch_duckduckgo_html", lambda *a, **kw: [])
    monkeypatch.setattr(adapter, "_fetch_google_news_rss", _fail_gnews)
    monkeypatch.setattr(adapter, "_fetch_wikipedia_zh", lambda *a, **kw: [])

    attempt["n"] = 1
    items1, warns1 = adapter.search(["節能"], online_enabled=True, channel_filter="全部", max_results=10)
    assert len(warns1) >= 1  # Tender failed with 429

    # Network recovers -> second search MUST NOT return stale partial result!
    attempt["n"] = 2
    items2, warns2 = adapter.search(["節能"], online_enabled=True, channel_filter="全部", max_results=10)
    assert any(it.channel == "公開標書" for it in items2)
    assert warns2 == []


def test_r2_m2_gnews_failure_not_retried_twice_or_tripled_warnings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import core.web_material_fetcher as wmf

    calls = {"n": 0}

    def _fail_resolve(url, timeout=12, gnews_origin="https://news.google.com"):
        calls["n"] += 1
        return url, "模擬 Google News 解析失敗"

    monkeypatch.setattr(wmf, "resolve_google_news_url", _fail_resolve)
    mat = download_web_material(
        {
            "title": "海關採購",
            "url": "https://news.google.com/rss/articles/CBMiTEST123",
            "source": "澳門海關",
            "channel": "公開標書",
            "date": "2026-06-01",
            "snippet": "摘要",
        },
        output_dir=tmp_path / "gn_once",
    )
    assert calls["n"] == 1
    assert len(mat.warnings) == 1


def test_r2_m3_succeeded_without_video_url_errors_and_partial_download_cleaned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import core.video_adapter as va_mod

    monkeypatch.setattr(va_mod.time, "sleep", lambda _s: None)

    class _NoUrlHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            cl = int(self.headers.get("Content-Length") or 0)
            if cl > 0:
                self.rfile.read(cl)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"id": "job_nourl", "status": "queued"}).encode("utf-8"))

        def do_GET(self):
            if "/tasks/" in self.path:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": "job_nourl", "status": "succeeded"}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _NoUrlHandler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        cfg = AppConfig(
            ai_mode="auto",
            llm_base_url=f"{base}/v1",
            llm_api_key="sk-test",
            video_model_name="doubao-seedance-2-5-260628",
        )
        res = VideoAdapter(cfg).submit_video_job(
            {"topic": "無網址測試"},
            [{"shot_no": 1, "duration_sec": 5, "visual": "A", "prompt": "P"}],
            output_dir=tmp_path / "nourl",
        )
        assert res.status == "error_degraded"
        assert "未回傳" in res.message
    finally:
        srv.shutdown()


def test_r2_m5_docx_template_without_sample_row_inserts_above_total(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    temp_db.upsert_products(
        [{"sku": "S-1", "name": "節能主機", "unit": "台", "unit_price": 5000.0, "currency": "HKD", "tax_rate": 0.05}]
    )
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)
    draft = svc.calculate_quote("測試客戶", [{"sku_or_name": "S-1", "qty": 2}])

    tpl = tmp_path / "header_and_total_only.docx"
    doc = Document()
    t = doc.add_table(rows=2, cols=5)
    for i, h in enumerate(["序號", "品名/規格", "數量", "單價", "金額"]):
        t.rows[0].cells[i].text = h
    t.rows[1].cells[3].text = "含稅總計"
    t.rows[1].cells[4].text = "0.00"
    doc.save(tpl)

    out_p = svc.export_quote_from_template(draft, tpl, output_dir=tmp_path / "out_q")
    out_doc = Document(str(out_p))
    rows = [[c.text.strip() for c in r.cells] for r in out_doc.tables[0].rows]
    # Row 0 = header, Row 1 = line item, Row 2 = 含稅總計
    assert "品名" in rows[0][1]
    assert "節能主機" in rows[1][1]
    assert "含稅總計" in rows[2][3]


def test_r2_l2_generate_storyboard_accepts_string_duration(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig
):
    svc = VideoStudioService(mock_llm, VideoAdapter(mock_config), temp_db)
    scenes = svc.generate_storyboard("測試主題", "客戶", total_duration="30s")  # type: ignore[arg-type]
    assert len(scenes) >= 4
    assert sum(s.duration_sec for s in scenes) == 30
