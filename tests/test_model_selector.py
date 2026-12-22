"""Tests for categorized AI model discovery and SettingsDialog dropdown selectors."""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from core.config import AppConfig
from core.llm_adapter import (
    LLMAdapter,
    categorize_model_ids,
    classify_model_categories,
)


def test_classify_and_categorize_models() -> None:
    assert classify_model_categories("qwen3.8-flash") == {"text"}
    assert classify_model_categories("deepseek-chat") == {"text"}
    assert classify_model_categories("doubao-1-5-pro-32k") == {"text"}

    assert classify_model_categories("doubao-seed-2-1-pro-260915") == {"text", "vision"}
    assert classify_model_categories("qwen-vl-max") == {"text", "vision"}
    assert classify_model_categories("gpt-4o") == {"text", "vision"}
    assert classify_model_categories("gemini-2.5-flash") == {"text", "vision"}

    assert classify_model_categories("doubao-seedance-2-5-260628") == {"video"}
    assert classify_model_categories("sora-2") == {"video"}
    assert classify_model_categories("kling-v2") == {"video"}
    assert classify_model_categories("wanx2.1-t2v-turbo") == {"video"}
    assert classify_model_categories("veo-2.0-generate-001") == {"video"}

    assert classify_model_categories("text-embedding-3-small") == {"embedding"}
    assert classify_model_categories("bge-m3") == {"embedding"}
    assert classify_model_categories("gemini-embedding-001") == {"embedding"}

    # Non-chat image/audio models must NOT pollute text/vision/video buckets
    assert classify_model_categories("whisper-1") == set()
    assert classify_model_categories("dall-e-3") == set()
    assert classify_model_categories("wanx2.1-t2i-turbo") == set()
    assert classify_model_categories("seedream-3.0") == set()
    assert classify_model_categories("gpt-image-1") == set()

    # Substring boundaries: words containing 'sora'/'luma' should not misclassify as video
    assert classify_model_categories("diaspora-chat") == {"text"}
    assert classify_model_categories("illuminate-pro") == {"text"}

    cats = categorize_model_ids(
        [
            "qwen3.8-flash",
            "doubao-seed-2-1-pro-260915",
            "doubao-seedance-2-5-260628",
            "text-embedding-3-small",
            "whisper-1",
            "qwen3.8-flash",  # duplicate
        ]
    )
    assert cats["text"] == ["doubao-seed-2-1-pro-260915", "qwen3.8-flash"]
    assert cats["vision"] == ["doubao-seed-2-1-pro-260915"]
    assert cats["video"] == ["doubao-seedance-2-5-260628"]
    assert cats["embedding"] == ["text-embedding-3-small"]
    assert len(cats["all"]) == 5
    assert "whisper-1" in cats["all"]


def test_list_available_models_http_and_guards() -> None:
    received_auth: list[str] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            received_auth.append(self.headers.get("Authorization", ""))
            if self.path == "/v1/models":
                if self.headers.get("Authorization") != "Bearer test-secret":
                    self.send_response(401)
                    self.end_headers()
                    self.wfile.write(b'{"error": "unauthorized"}')
                    return
                payload = {
                    "object": "list",
                    "data": [
                        {"id": "qwen3.8-flash"},
                        {"id": "doubao-seed-2-1-pro-260915"},
                        {"id": "doubao-seedance-2-5-260628"},
                        {"id": "text-embedding-3-small"},
                        {"id": "whisper-1"},
                    ],
                }
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/video/v1/models":
                payload = {"models": [{"name": "kling-v2"}, {"name": "custom-vid-pro"}]}
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg = AppConfig(
            ai_mode="live",
            llm_base_url=f"http://127.0.0.1:{port}/v1",
            llm_api_key="test-secret",
        )
        adapter = LLMAdapter(cfg)
        ok, msg, cats = adapter.list_available_models()
        assert ok is True
        assert "已載入 5 個模型" in msg
        assert "qwen3.8-flash" in cats["text"]
        assert "doubao-seed-2-1-pro-260915" in cats["vision"]
        assert "doubao-seedance-2-5-260628" in cats["video"]
        assert "text-embedding-3-small" in cats["embedding"]
        assert "Bearer test-secret" in received_auth

        # Wrong key -> HTTP 401 handled gracefully
        ok_401, msg_401, cats_401 = adapter.list_available_models(api_key="bad-key")
        assert ok_401 is False
        assert "401" in msg_401
        assert cats_401 == {}

        # Alternate {"models": [...]} payload format
        ok_alt, _, cats_alt = adapter.list_available_models(
            base_url=f"http://127.0.0.1:{port}/video/v1",
            api_key="test-secret",
        )
        assert ok_alt is True
        assert "kling-v2" in cats_alt["video"]
        assert "custom-vid-pro" in cats_alt["all"]

        # Unsafe URL scheme rejected
        ok_file, msg_file, _ = adapter.list_available_models(base_url="file:///etc/passwd", api_key="k")
        assert ok_file is False
        assert "http" in msg_file.lower()

        # Missing credentials rejected cleanly
        ok_empty, _, _ = adapter.list_available_models(base_url="", api_key="")
        assert ok_empty is False
    finally:
        server.shutdown()
        server.server_close()


def test_settings_dialog_categorized_dropdowns(monkeypatch: pytest.MonkeyPatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QMessageBox

    from ui.widgets.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **kw: QMessageBox.StandardButton.Ok)
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **kw: QMessageBox.StandardButton.Ok)

    cfg = AppConfig(
        ai_mode="auto",
        llm_base_url="https://router.example.com/v1",
        llm_api_key="sk-test",
        llm_model_name="qwen3.8-flash",
        llm_vision_model="doubao-seed-2-1-pro-260915",
        video_model_name="",
        embedding_model_name="",
    )
    dlg = SettingsDialog(cfg)
    try:
        # Initial presets populated and current values preserved
        assert dlg.model_combo.currentText() == "qwen3.8-flash"
        assert dlg.vision_model_combo.currentText() == "doubao-seed-2-1-pro-260915"
        assert dlg.video_model_combo.currentText() == ""
        assert dlg.emb_model_combo.currentText() == ""
        assert dlg.video_model_combo.count() >= 3

        # Simulate fetched categorized models from API
        fetched = categorize_model_ids(
            [
                "qwen3.8-flash",
                "deepseek-r1",
                "doubao-seed-2-1-pro-260915",
                "qwen-vl-max",
                "doubao-seedance-2-5-260628",
                "sora-2",
                "text-embedding-3-large",
                "whisper-1",
            ]
        )
        dlg._on_models_fetched((True, "已載入 8 個模型", fetched))

        text_items = [dlg.model_combo.itemText(i) for i in range(dlg.model_combo.count())]
        vision_items = [dlg.vision_model_combo.itemText(i) for i in range(dlg.vision_model_combo.count())]
        video_items = [dlg.video_model_combo.itemText(i) for i in range(dlg.video_model_combo.count())]
        emb_items = [dlg.emb_model_combo.itemText(i) for i in range(dlg.emb_model_combo.count())]

        assert "deepseek-r1" in text_items
        assert "doubao-seedance-2-5-260628" not in text_items
        assert "qwen-vl-max" in vision_items
        assert "deepseek-r1" not in vision_items
        assert "doubao-seedance-2-5-260628" in video_items
        assert "sora-2" in video_items
        assert "deepseek-r1" not in video_items
        assert "text-embedding-3-large" in emb_items
        assert "" in emb_items
        assert "whisper-1" not in video_items

        # Toggle 'show all models' -> uncategorized / cross-category models appear below separator,
        # while blank video_model_combo stays cleanly blank (not stuck on separator).
        dlg.show_all_models_check.setChecked(True)
        video_items_all = [dlg.video_model_combo.itemText(i) for i in range(dlg.video_model_combo.count())]
        assert "whisper-1" in video_items_all
        assert "deepseek-r1" in video_items_all
        assert dlg.video_model_combo.currentText() == ""

        # User selects from each categorized dropdown and saves
        dlg.model_combo.setCurrentText("deepseek-r1")
        dlg.vision_model_combo.setCurrentText("qwen-vl-max")
        dlg.video_model_combo.setCurrentText("doubao-seedance-2-5-260628")
        dlg.emb_model_combo.setCurrentText("text-embedding-3-large")

        out_cfg = AppConfig()
        dlg._apply_to_config(out_cfg)
        assert out_cfg.llm_model_name == "deepseek-r1"
        assert out_cfg.llm_vision_model == "qwen-vl-max"
        assert out_cfg.video_model_name == "doubao-seedance-2-5-260628"
        assert out_cfg.embedding_model_name == "text-embedding-3-large"
    finally:
        dlg.close()
        app.processEvents()


def test_settings_dialog_merges_separate_video_endpoint() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from ui.widgets.settings_dialog import SettingsDialog

    app = QApplication.instance() or QApplication([])

    class _DualHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.path == "/main/v1/models":
                body = json.dumps({"data": [{"id": "qwen3.8-flash"}]}).encode("utf-8")
            elif self.path == "/vid/v1/models":
                body = json.dumps({"data": [{"id": "custom-studio-v3"}]}).encode("utf-8")
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _DualHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    cfg = AppConfig(
        ai_mode="live",
        llm_base_url=f"http://127.0.0.1:{port}/main/v1",
        llm_api_key="k1",
        video_api_base_url=f"http://127.0.0.1:{port}/vid/v1",
        video_api_key="k2",
    )
    dlg = SettingsDialog(cfg)
    try:
        ok, msg, cats = dlg._fetch_models_worker_fn(cfg)
        assert ok is True
        assert "合併載入" in msg
        assert "qwen3.8-flash" in cats["text"]
        assert "custom-studio-v3" in cats["video"]
    finally:
        dlg.close()
        app.processEvents()
        server.shutdown()
        server.server_close()


def test_combobox_dropdown_arrow_assets_present_in_themes() -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from pathlib import Path
    from PySide6.QtWidgets import QApplication

    from ui.icons import ensure_dropdown_arrow_icon
    from ui.theme import build_stylesheet

    _ = QApplication.instance() or QApplication([])
    for dark in (False, True):
        icon_path = Path(ensure_dropdown_arrow_icon(dark=dark))
        assert icon_path.exists() and icon_path.stat().st_size > 100
        qss = build_stylesheet(dark=dark)
        assert "QComboBox::down-arrow" in qss
        assert icon_path.resolve().as_posix() in qss

