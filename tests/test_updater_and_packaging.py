"""Tests for GitHub Releases remote update checker, Zip Slip defense, zero-CMD helpers, and UI update button."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from core.config import AppConfig
from core.paths import hidden_subprocess_kwargs
from core.updater import (
    ReleaseInfo,
    build_windows_updater_script,
    check_for_update,
    download_update_package,
    extract_update_zip_safe,
    is_newer_version,
    parse_version_tuple,
)


def test_version_comparison_semantics() -> None:
    assert parse_version_tuple("v1.2.3") == (1, 2, 3)
    assert is_newer_version("v1.0.1", "1.0.0") is True
    assert is_newer_version("v1.10.0", "1.2.0") is True
    assert is_newer_version("1.0.0", "1.0.0-beta.1") is True
    assert is_newer_version("1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False
    assert is_newer_version("1.0.0-rc.1", "1.0.0") is False


def test_hidden_subprocess_kwargs_suppresses_windows_cmd() -> None:
    kw = hidden_subprocess_kwargs()
    if sys.platform == "win32":
        assert kw.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        si = kw.get("startupinfo")
        assert si is not None
        assert bool(si.dwFlags & subprocess.STARTF_USESHOWWINDOW)
        assert si.wShowWindow == 0
    else:
        assert kw == {}


def test_check_download_extract_and_updater_script(tmp_path: Path) -> None:
    # Build a valid update zip with a single top-level AIWORK/ directory
    zip_src = tmp_path / "server_pkg.zip"
    with zipfile.ZipFile(zip_src, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AIWORK/AIWORK.exe", b"MZ_FAKE_NEW_EXE")
        zf.writestr("AIWORK/_internal/sample.dll", b"DLL_BYTES")
        zf.writestr("AIWORK/.env", b"SHOULD_BE_SKIPPED")
    zip_bytes = zip_src.read_bytes()

    state = {"mode": "newer"}

    class _ReleaseHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.path == "/repos/Gintokiollos/AIWORK/releases/latest":
                if state["mode"] == "404":
                    self.send_response(404)
                    self.end_headers()
                    return
                tag = "v1.2.0" if state["mode"] == "newer" else "v1.0.0"
                payload = {
                    "tag_name": tag,
                    "name": f"AIWORK {tag}",
                    "body": "- 新增遠端一鍵更新\n- 修正多項細節",
                    "html_url": f"https://github.com/Gintokiollos/AIWORK/releases/tag/{tag}",
                    "published_at": "2026-12-22T06:00:00Z",
                    "assets": [
                        {
                            "name": "source-notes.txt",
                            "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/notes.txt",
                            "size": 12,
                        },
                        {
                            "name": f"AIWORK-Windows-{tag}.zip",
                            "browser_download_url": f"http://127.0.0.1:{self.server.server_port}/pkg.zip",
                            "size": len(zip_bytes),
                        },
                    ],
                }
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/pkg.zip":
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(zip_bytes)))
                self.end_headers()
                self.wfile.write(zip_bytes)
            else:
                self.send_response(404)
                self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ReleaseHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        api_base = f"http://127.0.0.1:{port}"
        has_upd, msg, rel = check_for_update("Gintokiollos/AIWORK", current_version="1.0.0", api_base=api_base)
        assert has_upd is True
        assert rel is not None
        assert rel.version == "1.2.0"
        assert rel.asset_name == "AIWORK-Windows-v1.2.0.zip"
        assert rel.has_zip_package is True

        # Download with progress callback
        progress_hits: list[int] = []
        dl_path = download_update_package(
            rel,
            tmp_path / "dl",
            progress_cb=lambda cur, tot, _m: progress_hits.append(cur),
        )
        assert dl_path.exists()
        assert dl_path.read_bytes() == zip_bytes
        assert progress_hits

        # Safe extract unwraps AIWORK/ top-level folder
        payload_root = extract_update_zip_safe(dl_path, tmp_path / "extract")
        assert (payload_root / "AIWORK.exe").read_bytes() == b"MZ_FAKE_NEW_EXE"

        # Generated PowerShell script preserves .env and data/
        ps = build_windows_updater_script(
            source_payload_dir=payload_root,
            target_app_dir=tmp_path / "install_dir",
            staging_root_dir=tmp_path / "dl",
            exe_name="AIWORK.exe",
            current_pid=99999,
        )
        assert "$skipNames = @('.env', 'data')" in ps
        assert "AIWORK.exe" in ps

        # Same version -> no update
        state["mode"] = "same"
        has_same, _, _ = check_for_update("Gintokiollos/AIWORK", current_version="1.0.0", api_base=api_base)
        assert has_same is False

        # 404 (no releases yet) -> graceful False
        state["mode"] = "404"
        has_404, msg_404, rel_404 = check_for_update("Gintokiollos/AIWORK", current_version="1.0.0", api_base=api_base)
        assert has_404 is False
        assert rel_404 is None
        assert "最新" in msg_404
    finally:
        server.shutdown()
        server.server_close()


def test_extract_update_zip_blocks_zip_slip(tmp_path: Path) -> None:
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../escaped.txt", "pwned")
    with pytest.raises(ValueError, match="不安全路徑"):
        extract_update_zip_safe(evil_zip, tmp_path / "out")


def test_main_window_shows_update_button_only_when_release_available(tmp_path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(ai_mode="mock", auto_check_updates=False)
    win = MainWindow(config=cfg, db_path=tmp_path / "ui_upd.db")
    try:
        # Hidden by default when no remote update detected
        assert win.btn_tb_update.isHidden() is True

        rel = ReleaseInfo(
            version="1.1.0",
            tag_name="v1.1.0",
            title="AIWORK v1.1.0",
            notes="新增功能",
            html_url="https://github.com/Gintokiollos/AIWORK/releases/tag/v1.1.0",
            asset_name="AIWORK-Windows-v1.1.0.zip",
            asset_url="https://github.com/Gintokiollos/AIWORK/releases/download/v1.1.0/AIWORK-Windows-v1.1.0.zip",
            asset_size=50 * 1024 * 1024,
        )
        win._on_update_check_done(silent=True, result=(True, "發現新版本 v1.1.0", rel))
        assert win.btn_tb_update.isHidden() is False
        assert "1.1.0" in win.btn_tb_update.text()

        # When checked again with up-to-date result, button hides cleanly
        win._on_update_check_done(silent=True, result=(False, "目前已是最新版本", None))
        assert win.btn_tb_update.isHidden() is True
    finally:
        win.close()
        app.processEvents()


def test_private_repo_token_and_cross_host_redirect_strips_auth(tmp_path: Path) -> None:
    zip_src = tmp_path / "priv_pkg.zip"
    with zipfile.ZipFile(zip_src, "w") as zf:
        zf.writestr("AIWORK/AIWORK.exe", b"PRIVATE_EXE_BYTES")
    zip_bytes = zip_src.read_bytes()

    cdn_received_auth: list[str] = []

    class _CdnHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            cdn_received_auth.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            self.wfile.write(zip_bytes)

    cdn_srv = ThreadingHTTPServer(("127.0.0.1", 0), _CdnHandler)
    cdn_port = cdn_srv.server_address[1]
    threading.Thread(target=cdn_srv.serve_forever, daemon=True).start()

    class _PrivateGhHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            if self.headers.get("Authorization") != "Bearer github_pat_readonly_123":
                self.send_response(404)
                self.end_headers()
                return
            if self.path == "/repos/Gintokiollos/AIWORK/releases/latest":
                api_base = f"http://127.0.0.1:{self.server.server_port}"
                payload = {
                    "tag_name": "v1.2.0",
                    "name": "AIWORK v1.2.0",
                    "body": "Private release",
                    "html_url": "https://github.com/Gintokiollos/AIWORK/releases/tag/v1.2.0",
                    "assets": [
                        {
                            "name": "AIWORK-Windows-v1.2.0.zip",
                            "url": f"{api_base}/repos/Gintokiollos/AIWORK/releases/assets/999",
                            "browser_download_url": "https://github.com/Gintokiollos/AIWORK/releases/download/v1.2.0/AIWORK-Windows-v1.2.0.zip",
                            "size": len(zip_bytes),
                        }
                    ],
                }
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/repos/Gintokiollos/AIWORK/releases/assets/999":
                assert self.headers.get("Accept") == "application/octet-stream"
                # Redirect to separate CDN origin (different port => different netloc)
                self.send_response(302)
                self.send_header("Location", f"http://127.0.0.1:{cdn_port}/signed-blob.zip?sig=abc")
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

    gh_srv = ThreadingHTTPServer(("127.0.0.1", 0), _PrivateGhHandler)
    gh_port = gh_srv.server_address[1]
    threading.Thread(target=gh_srv.serve_forever, daemon=True).start()
    try:
        api_base = f"http://127.0.0.1:{gh_port}"
        # Without token -> 404 with private-repo hint
        has_no_tok, msg_no_tok, _ = check_for_update("Gintokiollos/AIWORK", "1.0.0", api_base=api_base, token="")
        assert has_no_tok is False
        assert "私有倉庫" in msg_no_tok

        # With token -> finds private release & downloads via API asset endpoint -> CDN redirect with Authorization stripped!
        has_ok, _, rel = check_for_update(
            "Gintokiollos/AIWORK", "1.0.0", api_base=api_base, token="github_pat_readonly_123"
        )
        assert has_ok is True
        assert rel is not None
        assert rel.asset_api_url.endswith("/releases/assets/999")

        dl_path = download_update_package(rel, tmp_path / "dl", token="github_pat_readonly_123")
        assert dl_path.read_bytes() == zip_bytes
        assert cdn_received_auth == [""]  # Authorization stripped across host/port redirect!
    finally:
        gh_srv.shutdown()
        gh_srv.server_close()
        cdn_srv.shutdown()
        cdn_srv.server_close()


def test_main_window_in_app_update_worker_end_to_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from ui.main_window import MainWindow

    zip_src = tmp_path / "e2e_pkg.zip"
    with zipfile.ZipFile(zip_src, "w") as zf:
        zf.writestr("AIWORK/AIWORK.exe", b"NEW_V104_EXE")
    zip_bytes = zip_src.read_bytes()

    class _ZipHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(zip_bytes)))
            self.end_headers()
            self.wfile.write(zip_bytes)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _ZipHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(ai_mode="mock", auto_check_updates=False)
    win = MainWindow(config=cfg, db_path=tmp_path / "ui_e2e_upd.db")
    ready_payload: list[tuple[Path, Path]] = []
    errors: list[str] = []
    monkeypatch.setattr(win, "_on_update_package_ready", lambda p: ready_payload.append(p))
    monkeypatch.setattr(win, "_on_update_download_failed", lambda e: errors.append(e))
    try:
        rel = ReleaseInfo(
            version="1.0.4",
            tag_name="v1.0.4",
            title="AIWORK v1.0.4",
            notes="E2E test",
            html_url="https://github.com/Gintokiollos/AIWORK/releases/tag/v1.0.4",
            asset_name="AIWORK-Windows-v1.0.4.zip",
            asset_url=f"http://127.0.0.1:{srv.server_address[1]}/AIWORK-Windows-v1.0.4.zip",
            asset_size=len(zip_bytes),
        )
        win._available_release = rel
        win._start_in_app_update(rel)
        assert win._update_download_worker is not None
        assert win._update_download_worker.wait(10000)
        app.processEvents()
        assert errors == []
        assert len(ready_payload) == 1
        _staging, payload_dir = ready_payload[0]
        assert (payload_dir / "AIWORK.exe").read_bytes() == b"NEW_V104_EXE"
    finally:
        win.close()
        app.processEvents()
        srv.shutdown()
        srv.server_close()


