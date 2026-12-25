"""Tests for Industry Profile Templates, Field Dispatch & Photo Check-in, and Reserved Remote Sync Client."""

from __future__ import annotations

import os
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.remote_sync import RemoteSyncClient
from services.field_dispatch import FieldDispatchService
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_field_dispatch_service_photo_checkin_and_local_sync_stub(
    temp_db: WorkbenchDB, mock_config: AppConfig, tmp_path: Path
):
    svc = FieldDispatchService(temp_db, mock_config)
    cnt = svc.load_sample_data()
    assert cnt == 3
    tasks = temp_db.list_field_dispatches()
    assert len(tasks) == 3

    # Create a tiny valid PNG photo and attach as check-in & check-out proof
    photo = tmp_path / "site_clean.png"
    img = QImage(32, 32, QImage.Format.Format_RGB32)
    img.fill(0x2288CC)
    img.save(str(photo), "PNG")

    tid = int(tasks[-1]["task_id"])
    dest_in = svc.attach_checkin_photo(tid, photo, kind="checkin", gps_note="皇朝廣場 1F")
    assert dest_in.exists()
    dest_out = svc.attach_checkin_photo(tid, photo, kind="checkout")
    assert dest_out.exists()

    # Supervisor approval + local stub sync response (no server URL configured)
    rev = svc.review_task(tid, approved=True, note="清潔達標")
    assert rev.ok is True and rev.mode == "local_stub"

    updated = next(t for t in temp_db.list_field_dispatches() if t["task_id"] == tid)
    assert updated["status"] == "已驗收通過"
    assert updated["supervisor_note"] == "清潔達標"

    # Reserved remote sync client gracefully reports unconfigured state
    client = RemoteSyncClient(mock_config)
    assert client.is_configured is False
    h = client.health_check()
    assert h.ok is False and h.mode == "local_stub"
    p = svc.push_pending_to_server()
    assert p.ok is True and p.mode == "local_stub"
    pull = svc.pull_remote_checkins()
    assert pull.ok is True and pull.mode == "local_stub"

    # Export Excel + HTML completion report
    xlsx_p, html_p = svc.export_completion_report(tmp_path / "dispatch_out")
    assert xlsx_p.exists() and html_p.exists()


def test_industry_template_hides_unused_sidebar_modules(mock_config: AppConfig, tmp_path: Path):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "profile_ui.db")

    # Switch to Cleaning company profile: hides report(2), video(3), image(4); keeps dispatch(9), quote(1), hr(8)
    win.config.industry_profile = "cleaning"
    win.apply_industry_profile()
    app.processEvents()

    assert win.sidebar.item(win._stack_to_sidebar_row[9]).isHidden() is False  # dispatch visible
    assert win.sidebar.item(win._stack_to_sidebar_row[8]).isHidden() is False  # hr visible
    assert win.sidebar.item(win._stack_to_sidebar_row[2]).isHidden() is True   # tender hidden
    assert win.sidebar.item(win._stack_to_sidebar_row[3]).isHidden() is True   # video hidden
    assert win.sidebar.item(win._stack_to_sidebar_row[4]).isHidden() is True   # blueprint hidden

    # Switch to Engineering profile: shows report(2) & image(4), hides dispatch(9) & video(3)
    win.config.industry_profile = "engineering"
    win.apply_industry_profile()
    app.processEvents()
    assert win.sidebar.item(win._stack_to_sidebar_row[2]).isHidden() is False
    assert win.sidebar.item(win._stack_to_sidebar_row[4]).isHidden() is False
    assert win.sidebar.item(win._stack_to_sidebar_row[9]).isHidden() is True
    assert win.sidebar.item(win._stack_to_sidebar_row[3]).isHidden() is True

    # Navigate to Field Dispatch view and load sample data
    win.config.industry_profile = "full"
    win.apply_industry_profile()
    win.navigate_to_module(9)
    win.dispatch_view.on_load_sample_data()
    assert win.dispatch_view.table.rowCount() == 3

    win.close()
