"""Regression tests for ponytail-review findings #1-#8 and resilient auto-updater fixes."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.updater import ReleaseInfo, check_for_update, download_update_package
from services.ai_search_service import AISearchService
from services.inventory_service import InventoryService
from services.workspace_memory import WorkspaceMemoryService
from ui.main_window import MainWindow
from ui.widgets.quick_setup_dialog import QuickSetupDialog


def test_quick_setup_wizard_save_no_crash_and_hides_button(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(ai_mode="mock", company_name="舊公司", industry_profile="full", auto_check_updates=False)
    monkeypatch.setattr(AppConfig, "save_to_env", lambda self: None)
    win = MainWindow(config=cfg, db_path=tmp_path / "wiz.db")
    assert win.btn_tb_quick_setup.isHidden() is False

    def _fake_exec(self_dlg: QuickSetupDialog) -> int:
        self_dlg._selected_profile = "cleaning"
        self_dlg.company_edit.setText("新清潔有限公司")
        self_dlg.api_key_edit.setText("sk-test-key-123456")
        return 1

    monkeypatch.setattr(QuickSetupDialog, "exec", _fake_exec)
    win.open_quick_setup_wizard()
    app.processEvents()

    assert win.config.industry_profile == "cleaning"
    assert win.config.company_name == "新清潔有限公司"
    assert win.btn_tb_quick_setup.isHidden() is True
    win.close()


def test_ai_search_skips_heavy_dirs_and_respects_max_files(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "s.db")
    cfg = AppConfig(ai_mode="mock")
    svc = AISearchService(db, LLMAdapter(cfg), cfg)

    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "皇朝_ignore.txt").write_text("皇朝 ignore", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "皇朝_git.txt").write_text("皇朝 git", encoding="utf-8")
    real_f = tmp_path / "皇朝_real.txt"
    real_f.write_text("皇朝真實報價單", encoding="utf-8")

    res = svc.search("皇朝", search_local=True, search_db=False, search_web=False, local_folders=[tmp_path])
    assert res.counts["local_file"] == 1
    assert res.hits[0].title == "皇朝_real.txt"


def test_inventory_missing_photo_does_not_falsely_confirm(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "inv.db")
    svc = InventoryService(db, llm=None, csv_path=tmp_path / "inv.csv")
    _u, _p, msg = svc.process_dialogue("進貨 10 瓶漂白水放總倉", photo_paths=[tmp_path / "nonexistent.jpg"])
    assert "已永久留存" not in msg
    assert "不存在" in msg


def test_home_refresh_learn_does_not_inflate_habit_hit_count(tmp_path: Path) -> None:
    db = WorkbenchDB(tmp_path / "mem.db")
    cfg = AppConfig(ai_mode="mock", default_currency="MOP")
    mem = WorkspaceMemoryService(db, LLMAdapter(cfg), cfg)
    db.record_user_habit("inventory", "inv_pref:漂白水", "物資「漂白水」常用單位「瓶」", source="auto")

    for _ in range(5):
        mem.learn_from_workspace()  # default distill_habits=False

    h = db.list_user_habits(domain="inventory")[0]
    assert h["hit_count"] == 1


def test_updater_resumes_partial_download_and_handles_public_403(tmp_path: Path) -> None:
    payload = b"AIWORK_ZIP_BYTES_" * 4000  # ~68 KB
    state = {"calls": 0}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.endswith("/releases/latest"):
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"message":"API rate limit exceeded"}')
                return
            state["calls"] += 1
            rng = self.headers.get("Range")
            if state["calls"] == 1:
                # Send first half then drop connection to simulate flaky CDN
                half = payload[: len(payload) // 2]
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(half)
                self.wfile.flush()
                return
            # Second attempt: honor Range header with 206 Partial Content
            start = 0
            if rng and rng.startswith("bytes="):
                start = int(rng.split("=")[1].split("-")[0])
            rem = payload[start:]
            self.send_response(206)
            self.send_header("Content-Length", str(len(rem)))
            self.end_headers()
            self.wfile.write(rem)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        # 1. Public 403 should report rate limit, not token failure
        has_upd, msg, _rel = check_for_update(
            repo="Gintokiollos/AIWORK",
            api_base=f"http://127.0.0.1:{port}",
            token="",
        )
        assert has_upd is False
        assert "上限" in msg
        assert "權杖" not in msg

        # 2. Flaky download resumes cleanly via HTTP 206
        rel = ReleaseInfo(
            version="1.0.18",
            tag_name="v1.0.18",
            title="v1.0.18",
            notes="",
            html_url="https://github.com/Gintokiollos/AIWORK/releases",
            asset_name="AIWORK-Windows-v1.0.18.zip",
            asset_url=f"http://127.0.0.1:{port}/download/pkg.zip",
            asset_size=len(payload),
        )
        out = download_update_package(rel, tmp_path / "dl", timeout=5)
        assert out.read_bytes() == payload
        assert state["calls"] == 2
    finally:
        srv.shutdown()
        srv.server_close()


def test_config_load_handles_non_utf8_big5_and_corrupt_env_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("COMPANY_NAME", raising=False)
    monkeypatch.delenv("DEFAULT_CURRENCY", raising=False)
    env_p = tmp_path / ".env"
    # Simulate a user's .env saved in Big5 (CP950) on Traditional Chinese Windows
    env_p.write_bytes('COMPANY_NAME="三三德久有限公司"\nDEFAULT_CURRENCY=MOP\n'.encode("cp950"))
    cfg = AppConfig.load(env_path=env_p)
    assert cfg.company_name == "三三德久有限公司"
    assert cfg.default_currency == "MOP"

    # Also ensure arbitrary invalid UTF-8 bytes never crash startup
    env_p.write_bytes(b"COMPANY_NAME=Test\xff\xfeCo\nDEFAULT_CURRENCY=HKD\n")
    cfg2 = AppConfig.load(env_path=env_p)
    assert cfg2.default_currency == "HKD"
