"""End-to-end tests for Web Article/Video Download -> AI Video Watching -> Storyboard -> AI Video Model API Generation."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.video_adapter import VideoAdapter
from core.video_clipper import extract_video_keyframes, find_ffmpeg_bins, probe_video_info
from core.web_material_fetcher import (
    download_web_material,
    fetch_article_text,
    fetch_original_source,
    is_video_url,
    resolve_google_news_url,
)
from services.keyword_report import KeywordReportResult
from services.video_studio import StoryboardScene, VideoStudioService
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_sample_mp4(dest: Path, duration_sec: int = 4) -> Path:
    ffmpeg, _ = find_ffmpeg_bins()
    assert ffmpeg, "FFmpeg is required for video pipeline tests"
    cmd = [
        ffmpeg, "-y",
        "-f", "lavfi", "-i", f"testsrc=duration={duration_sec}:size=320x240:rate=15",
        "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration_sec}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-shortest",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and dest.exists(), f"Failed to generate sample mp4: {proc.stderr}"
    return dest


def _start_local_media_and_ai_video_server(article_html: bytes, mp4_bytes: bytes, ark_404: bool = False):
    state = {"submit_count": 0, "poll_counts": {}, "submitted_paths": [], "submitted_payloads": []}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/article"):
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(article_html)
                return
            if self.path.startswith("/demo.mp4") or self.path.startswith("/generated_"):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(mp4_bytes)))
                self.end_headers()
                self.wfile.write(mp4_bytes)
                return
            if "/contents/generations/tasks/" in self.path or "/videos/generations/" in self.path:
                tid = self.path.rstrip("/").split("/")[-1]
                cnt = state["poll_counts"].get(tid, 0) + 1
                state["poll_counts"][tid] = cnt
                host_port = f"http://127.0.0.1:{self.server.server_address[1]}"
                if cnt == 1:
                    resp = {"id": tid, "status": "running"}
                else:
                    resp = {
                        "id": tid,
                        "status": "succeeded",
                        "content": {"video_url": f"{host_port}/generated_{tid}.mp4"},
                    }
                raw = json.dumps(resp).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0") or "0")
            body = self.rfile.read(length).decode("utf-8", errors="replace")
            try:
                payload = json.loads(body) if body else {}
            except Exception:
                payload = {}

            if ark_404 and self.path.endswith("/contents/generations/tasks"):
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"error": "not found"}')
                return

            if self.path.endswith("/contents/generations/tasks") or self.path.endswith("/videos/generations"):
                state["submit_count"] += 1
                state["submitted_paths"].append(self.path)
                state["submitted_payloads"].append(payload)
                tid = f"cgt_job_{state['submit_count']}"
                raw = json.dumps({"id": tid, "status": "queued"}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(raw)
                return

            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    return server, f"http://127.0.0.1:{port}", state


def test_config_video_inherits_main_llm_router_credentials():
    cfg = AppConfig(
        ai_mode="auto",
        llm_base_url="https://router.example.com/v1",
        llm_api_key="sk-main-router-key",
        video_api_base_url="",
        video_api_key="",
        video_model_name="doubao-seedance-2-5-260628",
    )
    assert cfg.effective_video_base_url == "https://router.example.com/v1"
    assert cfg.effective_video_api_key == "sk-main-router-key"
    assert cfg.is_live_video is True

    # Mock mode still stays offline
    cfg_mock = AppConfig(
        ai_mode="mock",
        llm_base_url="https://router.example.com/v1",
        llm_api_key="sk-main-router-key",
        video_model_name="doubao-seedance-2-5-260628",
    )
    assert cfg_mock.is_live_video is False


def test_web_article_and_direct_video_download_and_keyframes(tmp_path: Path):
    sample_mp4 = _make_sample_mp4(tmp_path / "src_demo.mp4", duration_sec=6)
    html_body = (
        "<!doctype html><html><head><title>政府智慧節能公開招標公告</title></head>"
        "<body><nav>導覽列</nav><script>var secret='ignore';</script>"
        "<article><h1>2026 政府大樓空調智慧節能改造招標</h1>"
        "<p>本案徵求具備室內空氣品質監測器與物聯網節能控制系統之廠商，預估節電率達 22%。</p>"
        "</article><footer>頁尾版權</footer></body></html>"
    ).encode("utf-8")

    server, base_url, _ = _start_local_media_and_ai_video_server(html_body, sample_mp4.read_bytes())
    try:
        assert is_video_url(f"{base_url}/demo.mp4") is True
        assert is_video_url("https://www.youtube.com/watch?v=abc123") is True
        assert is_video_url(f"{base_url}/article", "公開標書") is False

        ok_a, _, txt_a, art_p = fetch_article_text(
            f"{base_url}/article", output_dir=tmp_path / "mat", title_hint="政府節能招標"
        )
        assert ok_a and art_p is not None and art_p.exists()
        assert "智慧節能改造招標" in txt_a
        assert "var secret" not in txt_a

        ok_bad, _, _, _ = fetch_article_text(sample_mp4.as_uri(), output_dir=tmp_path / "mat")
        assert not ok_bad

        mat_vid = download_web_material(
            {
                "title": "智慧節能實拍示範影片",
                "url": f"{base_url}/demo.mp4",
                "source": "行業視頻網",
                "channel": "行業視頻",
                "date": "2026-06-01",
                "snippet": "展示室內空氣品質監測與空調自動化節能實景。",
            },
            output_dir=tmp_path / "mat_vid",
        )
        assert mat_vid.video_path and Path(mat_vid.video_path).exists()
        frames = extract_video_keyframes(mat_vid.video_path, num_frames=4, output_dir=tmp_path / "kfs")
        assert len(frames) == 4
    finally:
        server.shutdown()


def test_ai_video_model_api_async_polling_multishot_stitch_and_route_fallback(
    temp_db: WorkbenchDB, tmp_path: Path, monkeypatch
):
    # Speed up polling sleep in unit tests
    import core.video_adapter as va_mod

    monkeypatch.setattr(va_mod.time, "sleep", lambda _s: None)

    sample_mp4 = _make_sample_mp4(tmp_path / "ai_shot.mp4", duration_sec=3)
    html_body = b"<html><head><title>Article</title></head><body><main><p>Smart HVAC IoT.</p></main></body></html>"

    # 1. Seedance / Ark native /contents/generations/tasks async poll + per_shot 2-shot FFmpeg stitch
    server1, base1, state1 = _start_local_media_and_ai_video_server(html_body, sample_mp4.read_bytes(), ark_404=False)
    try:
        live_cfg = AppConfig(
            ai_mode="auto",
            llm_base_url=f"{base1}/v1",
            llm_api_key="sk-test-token",
            video_api_base_url="",  # inherits llm_base_url!
            video_api_key="",       # inherits llm_api_key!
            video_model_name="doubao-seedance-2-5-260628",
        )
        assert live_cfg.is_live_video is True
        svc = VideoStudioService(LLMAdapter(live_cfg), VideoAdapter(live_cfg), temp_db)
        scenes = [
            StoryboardScene(1, 5, "商業大樓外觀航拍", "開場介紹智慧節能", "Aerial shot of modern tower, 4k"),
            StoryboardScene(2, 5, "智慧監控大廳實景", "實時數據展示節電20%", "Smart building energy dashboard, 4k"),
        ]
        res = svc.generate_or_export_video(
            project_meta={"topic": "澳門智慧節能短片", "audience": "企業主管", "style": "專業商務科技風"},
            scenes=scenes,
            output_dir=tmp_path / "out_ai_multi",
            aspect_ratio="9:16",
            generation_mode="per_shot",
        )
        assert res.mode == "live"
        assert res.status == "completed"
        assert state1["submit_count"] == 2
        assert state1["submitted_paths"][0].endswith("/v1/contents/generations/tasks")
        assert len(res.shot_video_paths) == 2
        out_p = Path(res.output_video_path)
        assert out_p.exists() and out_p.stat().st_size > 1000
        info = probe_video_info(out_p)
        assert info["width"] == 720 and info["height"] == 1280
        assert info["duration_sec"] >= 5.0  # 2 x 3s shots stitched together
    finally:
        server1.shutdown()

    # 2. Automatic route fallback: /contents/generations/tasks -> 404 -> succeeds on /videos/generations
    server2, base2, state2 = _start_local_media_and_ai_video_server(html_body, sample_mp4.read_bytes(), ark_404=True)
    try:
        cfg2 = AppConfig(
            ai_mode="auto",
            llm_base_url=f"{base2}/v1",
            llm_api_key="sk-test-token",
            video_model_name="doubao-seedance-2-5-260628",
        )
        res2 = VideoAdapter(cfg2).submit_video_job(
            project_meta={"topic": "路由自動切換測試"},
            scenes=[{"shot_no": 1, "duration_sec": 5, "visual": "主機特寫", "prompt": "IoT gateway close-up"}],
            output_dir=tmp_path / "out_ai_fallback_route",
            aspect_ratio="16:9",
            generation_mode="single",
        )
        assert res2.status == "completed"
        assert state2["submitted_paths"][0].endswith("/v1/videos/generations")
        assert Path(res2.output_video_path).exists()
    finally:
        server2.shutdown()


def test_ui_keyword_report_to_video_studio_handoff_and_live_model_ui(
    tmp_path: Path
):
    app = _get_qapp()
    sample_mp4 = _make_sample_mp4(tmp_path / "ui_demo.mp4", duration_sec=6)
    html_body = b"<html><head><title>UI Article</title></head><body><p>Smart HVAC IoT automation.</p></body></html>"

    server, base_url, _ = _start_local_media_and_ai_video_server(html_body, sample_mp4.read_bytes())
    cfg = AppConfig(
        ai_mode="auto",
        llm_base_url=f"{base_url}/v1",
        llm_api_key="sk-ui-test",
        video_model_name="doubao-seedance-2-5-260628",
    )
    # Keep LLM offline for deterministic mock storyboard while video_adapter sees live video credentials
    cfg_ui = AppConfig(
        ai_mode="mock",
        llm_base_url=f"{base_url}/v1",
        llm_api_key="sk-ui-test",
        video_model_name="doubao-seedance-2-5-260628",
    )
    win = MainWindow(config=cfg_ui, db_path=tmp_path / "ui_handoff.db")
    try:
        assert win.report_view.btn_make_video.text() == "一鍵轉 AI 短片"
        # Verify live video button text when config switches to auto with router key
        win.config.ai_mode = "auto"
        win.video_view.on_config_changed()
        assert "調用 AI 模型生成影片" in win.video_view.btn_video.text()
        win.config.ai_mode = "mock"

        rep = KeywordReportResult(
            generated_at="2026-06-15 10:00:00",
            keywords=["智慧節能"],
            start_date="",
            end_date="",
            source_filter="全部",
            deduplicate=True,
            total_raw_rows=1,
            duplicate_rows=0,
            matched_rows=1,
            amount_sum=0.0,
            amount_avg=0.0,
            search_mode="web",
            matched_records=[
                {
                    "date": "2026-06-15",
                    "channel": "行業視頻",
                    "relevance_score": 95,
                    "source": "行業頻道",
                    "title": "智慧節能自動監測實拍",
                    "url": f"{base_url}/demo.mp4",
                    "snippet": "空調自動節能與空氣品質監測",
                    "deadline": "-",
                    "recommended_action": "生成短片",
                }
            ],
        )
        win.navigate_to_module(2)
        win.report_view._on_report_ready(rep)
        assert win.report_view.btn_make_video.isEnabled()

        win.report_view.btn_make_video.click()
        assert win.stack.currentIndex() == 3

        deadline = time.time() + 15.0
        while time.time() < deadline:
            app.processEvents()
            w = win.video_view._active_worker
            if win.video_view._current_media_pkg is not None and (w is None or not w.isRunning()):
                break
            time.sleep(0.05)

        pkg = win.video_view._current_media_pkg
        assert pkg is not None
        assert pkg.primary_video_path and Path(pkg.primary_video_path).exists()
        assert len(win.video_view.scenes) >= 3
        assert not win.video_view.btn_cut_source.isHidden()
        assert win.video_view.clip_video_edit.text() == pkg.primary_video_path
        # Verify hybrid storyboard table marks middle shots as original_clip and outer shots as AI generation
        src_labels = [win.video_view.table.item(r, 5).text() for r in range(win.video_view.table.rowCount())]
        assert any("原片剪輯" in s for s in src_labels)
        assert any("AI 模型生成" in s for s in src_labels)
    finally:
        win.video_view.stop_active_worker()
        win.close()
        app.processEvents()
        server.shutdown()


def test_gnews_resolution_real_pdf_embedded_video_and_hybrid_ai_stitch(
    temp_db: WorkbenchDB, tmp_path: Path, monkeypatch
):
    import base64
    import core.video_adapter as va_mod

    monkeypatch.setattr(va_mod.time, "sleep", lambda _s: None)
    sample_mp4 = _make_sample_mp4(tmp_path / "orig_src.mp4", duration_sec=6)
    ai_mp4 = _make_sample_mp4(tmp_path / "ai_gen.mp4", duration_sec=3)
    # Minimal valid PDF bytes with readable text
    minimal_pdf = (
        b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
        b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
        b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R >>endobj\n"
        b"4 0 obj<< /Length 44 >>stream\nBT /F1 12 Tf 20 80 Td (Macao Tender 2026) Tj ET\nendstream endobj\n"
        b"xref\n0 5\n0000000000 65535 f \n0000000009 00000 n \n0000000058 00000 n \n0000000115 00000 n \n0000000202 00000 n \n"
        b"trailer<< /Size 5 /Root 1 0 R >>\nstartxref\n296\n%%EOF\n"
    )

    state = {"ai_submits": 0, "polls": {}}

    class _FullHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            if self.path.startswith("/articles/CBMi"):
                # Simulated Google News article page carrying data-n-a-sg & data-n-a-ts
                body = b'<html><body><c-wiz><div data-n-a-sg="SIG_TEST_123" data-n-a-ts="1760000000">Google News</div></c-wiz></body></html>'
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/boilerplate_gnews":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html><body>Google News</body></html>")
                return
            if self.path == "/real_gov_portal":
                html_doc = (
                    f"<html><head><title>澳門海關公開招標公告</title></head><body><article>"
                    f"<h1>2026 澳門海關大樓智慧空調節能及監測系統採購</h1>"
                    f"<p>本採購案公開徵求具備室內空氣品質監測與自動化物聯網節能系統之合資格承辦商，截標日期為 2026-09-15。</p>"
                    f'<a href="{host}/tender_spec.pdf">下載招標規格書 PDF</a>'
                    f'<video controls><source src="{host}/orig_clip.mp4" type="video/mp4"/></video>'
                    f"</article></body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(html_doc)
                return
            if self.path == "/tender_spec.pdf":
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.end_headers()
                self.wfile.write(minimal_pdf)
                return
            if self.path == "/orig_clip.mp4":
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(sample_mp4.read_bytes())
                return
            if self.path.startswith("/ai_gen_"):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.end_headers()
                self.wfile.write(ai_mp4.read_bytes())
                return
            if "/contents/generations/tasks/" in self.path:
                tid = self.path.rstrip("/").split("/")[-1]
                resp = {"id": tid, "status": "succeeded", "content": {"video_url": f"{host}/ai_gen_{tid}.mp4"}}
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(resp).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            host = f"http://127.0.0.1:{self.server.server_address[1]}"
            length = int(self.headers.get("Content-Length", "0") or "0")
            _ = self.rfile.read(length)
            if self.path.endswith("/_/DotsSplashUi/data/batchexecute"):
                inner = json.dumps(["garturlres", f"{host}/real_gov_portal", 1])
                outer = json.dumps([["wrb.fr", "Fbv4je", inner, None, None, None, "generic"]])
                body = f")]}}'\n\n{outer}\n".encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path.endswith("/contents/generations/tasks"):
                state["ai_submits"] += 1
                tid = f"hyb_{state['ai_submits']}"
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"id": tid, "status": "queued"}).encode("utf-8"))
                return
            self.send_response(404)
            self.end_headers()

        def log_message(self, format, *args):
            return

    srv = HTTPServer(("127.0.0.1", 0), _FullHandler)
    port = srv.server_address[1]
    base = f"http://127.0.0.1:{port}"
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 1. Classic base64 Google News token decodes offline
        classic_tok = base64.urlsafe_b64encode(b"\x08\x13\x22\x1bhttps://www.customs.gov.mo/").decode("ascii").rstrip("=")
        dec_classic, warn_c = resolve_google_news_url(f"https://news.google.com/rss/articles/{classic_tok}")
        assert dec_classic == "https://www.customs.gov.mo/" and warn_c == ""

        # 2. Modern AU_yqL Google News token resolves via batchexecute -> downloads REAL article + PDF attachment + embedded MP4!
        gn_url = "https://news.google.com/rss/articles/CBMiWEFVX3lxTE5aeFczWHRQYWRZWnZpQUdWcGdnR1NLRVJVeUZhbTdiakVHZjFFLTBKOEZyNm9ON0cyckFTdjJ4WkhSTk1OU0pMUWtfcXlUdXBIVjExUEFaWEk?oc=5"
        mat = download_web_material(
            {
                "title": "採購資訊 - 澳門海關",
                "url": gn_url,
                "source": "澳門海關",
                "channel": "公開標書",
                "date": "2026-06-20",
                "snippet": "澳門海關採購公告",
            },
            output_dir=tmp_path / "real_mat",
            gnews_origin=base,
        )
        assert mat.resolved_url == f"{base}/real_gov_portal"
        assert "智慧空調節能及監測系統採購" in mat.article_text
        assert len(mat.attachment_paths) == 1 and Path(mat.attachment_paths[0]).suffix == ".pdf"
        assert mat.video_path and Path(mat.video_path).exists()

        # 3. Boilerplate "Google News" shell page is REJECTED (never falsely marked ok=True)
        bad_res = fetch_original_source(f"{base}/boilerplate_gnews", output_dir=tmp_path / "bad_mat")
        assert bad_res["ok"] is False

        # 4. Direct PDF URL saves the real original .pdf binary
        pdf_res = fetch_original_source(f"{base}/tender_spec.pdf", output_dir=tmp_path / "pdf_mat", title_hint="海關標書")
        assert pdf_res["ok"] is True
        assert pdf_res["material_type"] == "document"
        assert pdf_res["original_file_path"].endswith(".pdf") and Path(pdf_res["original_file_path"]).exists()

        # 5. Hybrid Video Generation: Shot 1 (AI) + Shot 2 (Cut from original video) + Shot 3 (AI) stitched into ONE MP4!
        live_cfg = AppConfig(
            ai_mode="auto",
            llm_base_url=f"{base}/v1",
            llm_api_key="sk-hybrid-test",
            video_model_name="doubao-seedance-2-5-260628",
        )
        svc = VideoStudioService(LLMAdapter(live_cfg), VideoAdapter(live_cfg), temp_db)
        hybrid_scenes = [
            StoryboardScene(1, 4, "AI 開場介紹澳門海關節能招標", "開場旁白", "Cinematic Macao building intro", shot_source="ai_generate"),
            StoryboardScene(2, 3, "原片實景精華片段", "實景說明", "", source_start_sec=1.0, source_end_sec=4.0, shot_source="original_clip"),
            StoryboardScene(3, 4, "AI 結尾行動呼籲", "結尾旁白", "Modern corporate outro CTA", shot_source="ai_generate"),
        ]
        res_hyb = svc.generate_or_export_video(
            project_meta={"topic": "海關招標混合短片", "audience": "企業主管", "style": "專業商務科技風"},
            scenes=hybrid_scenes,
            output_dir=tmp_path / "out_hybrid",
            aspect_ratio="9:16",
            generation_mode="per_shot",
            source_video_path=mat.video_path,
        )
        assert res_hyb.status == "completed"
        assert state["ai_submits"] == 2  # Shot 1 & Shot 3 generated by AI API; Shot 2 cut from real original video!
        assert len(res_hyb.shot_video_paths) == 3
        out_hyb = Path(res_hyb.output_video_path)
        assert out_hyb.exists() and out_hyb.stat().st_size > 1000
        info = probe_video_info(out_hyb)
        assert info["width"] == 720 and info["height"] == 1280
        assert info["duration_sec"] >= 7.5  # ~3s AI + 3s original clip + 3s AI
    finally:
        srv.shutdown()


def test_web_search_bing_direct_url_429_cooldown_and_ttl_cache(monkeypatch):
    import urllib.error
    from core.web_search_adapter import WebSearchAdapter, WebSearchItem, unwrap_bing_redirect_url

    # 1. Bing apiclick redirect unwraps directly to true publisher URL
    wrapped = "http://www.bing.com/news/apiclick.aspx?ref=FexRss&aid=&url=https%3a%2f%2fwww.macaodaily.com%2f2026%2f06%2fnews1.html"
    assert unwrap_bing_redirect_url(wrapped) == "https://www.macaodaily.com/2026/06/news1.html"

    # 2. Google News 429 triggers cooldown without failing when Bing returns results; repeat query hits cache
    calls = {"bing": 0, "gnews": 0}
    adapter = WebSearchAdapter()

    def _fake_bing(query, keywords, limit, channel_label="新聞動態", web_mode=False):
        calls["bing"] += 1
        return [
            WebSearchItem(
                title="澳門日報：商業大樓智慧節能改造加速",
                source="澳門日報",
                published_date="2026-06-20",
                snippet="澳門多座商廈導入物聯網空調節能",
                url="https://www.macaodaily.com/2026/06/news1.html",
                channel=channel_label,
                matched_keyword=keywords[0],
            )
        ]

    def _fake_gnews_429(query, keywords, limit, channel_label="新聞動態"):
        calls["gnews"] += 1
        raise urllib.error.HTTPError(
            "https://news.google.com/rss/search", 429, "Too Many Requests", {}, None
        )

    monkeypatch.setattr(adapter, "_fetch_bing_rss", _fake_bing)
    monkeypatch.setattr(adapter, "_fetch_google_news_rss", _fake_gnews_429)

    items1, warns1 = adapter.search(["節能"], online_enabled=True, channel_filter="新聞動態", max_results=10, target_sites=["macaodaily.com"])
    assert len(items1) >= 1
    assert items1[0].url == "https://www.macaodaily.com/2026/06/news1.html"
    assert not any("429" in w for w in warns1)
    assert calls["gnews"] == 1  # Hit 429 once -> entered cooldown, NOT hammered again!

    # Second identical search hits 5-min TTL cache (zero extra calls)
    bing_before = calls["bing"]
    items2, warns2 = adapter.search(["節能"], online_enabled=True, channel_filter="新聞動態", max_results=10, target_sites=["macaodaily.com"])
    assert len(items2) == len(items1)
    assert calls["bing"] == bing_before
    assert calls["gnews"] == 1


def test_direct_youtube_video_search_and_never_uses_gnews_wrapper(monkeypatch):
    from http.server import ThreadingHTTPServer
    from core.web_search_adapter import WebSearchAdapter, _build_or_query

    assert _build_or_query(["抗生素濫用", "細菌耐藥", "化療副作用"]) == "抗生素濫用 OR 細菌耐藥 OR 化療副作用"

    yt_payload = {
        "contents": {
            "twoColumnSearchResultsRenderer": {
                "primaryContents": {
                    "sectionListRenderer": {
                        "contents": [
                            {
                                "itemSectionRenderer": {
                                    "contents": [
                                        {
                                            "videoRenderer": {
                                                "videoId": "dQw4w9WgXcQ",
                                                "title": {"runs": [{"text": "抗生素濫用與細菌耐藥性完整解析"}]},
                                                "ownerText": {"runs": [{"text": "專業醫療科普頻道"}]},
                                                "lengthText": {"simpleText": "05:32"},
                                                "publishedTimeText": {"simpleText": "2 個月前"},
                                                "detailedMetadataSnippets": [
                                                    {
                                                        "snippetText": {
                                                            "runs": [{"text": "醫師解說抗生素與消炎藥區別及副作用"}]
                                                        }
                                                    }
                                                ],
                                            }
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                }
            }
        }
    }
    html_page = f"<html><body><script>var ytInitialData = {json.dumps(yt_payload, ensure_ascii=False)};</script></body></html>"

    class _YTHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            body = html_page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _YTHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        adapter = WebSearchAdapter()
        direct_items = adapter._fetch_youtube_direct(
            ["抗生素濫用", "細菌耐藥", "化療副作用"],
            limit=5,
            youtube_origin=f"http://127.0.0.1:{srv.server_address[1]}",
        )
        assert len(direct_items) == 1
        assert direct_items[0].url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert "抗生素濫用" in direct_items[0].title
        assert "專業醫療科普頻道" in direct_items[0].source

        # Verify channel_filter='行業視頻' NEVER calls Google News RSS even when YouTube returns empty
        gnews_called = False

        def _forbid_gnews(*args, **kwargs):
            nonlocal gnews_called
            gnews_called = True
            return []

        monkeypatch.setattr(adapter, "_fetch_youtube_direct", lambda kws, limit=8: [])
        monkeypatch.setattr(adapter, "_fetch_bing_rss", lambda *a, **kw: [])
        monkeypatch.setattr(adapter, "_fetch_google_news_rss", _forbid_gnews)

        v_items, _ = adapter.search(["抗生素濫用"], online_enabled=True, channel_filter="行業視頻", max_results=6)
        assert v_items == []
        assert gnews_called is False
    finally:
        srv.shutdown()
        srv.server_close()

