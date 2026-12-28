"""Unit & UI tests for Module 9: Local Network CCTV Video Wall & Multi-Screen Auto Allocator."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.db import WorkbenchDB
from services.cctv_wall import (
    CCTVWallService,
    build_stream_url,
    compute_screen_allocation,
    compute_split_grid,
    summarize_allocation,
)
from ui.views.cctv_wall_view import CCTVWallView


def test_compute_split_grid_standard_cctv_layouts():
    assert compute_split_grid(1) == (1, 1, "1分1")
    assert compute_split_grid(2) == (1, 2, "1分2")
    assert compute_split_grid(3) == (2, 2, "1分4")
    assert compute_split_grid(4) == (2, 2, "1分4")
    assert compute_split_grid(5) == (2, 3, "1分6")
    assert compute_split_grid(6) == (2, 3, "1分6")
    assert compute_split_grid(9) == (3, 3, "1分9")
    assert compute_split_grid(10) == (4, 4, "1分16")


def test_compute_screen_allocation_10_cams_across_various_screen_counts():
    cams = [{"cam_id": i + 1, "name": f"CAM-{i + 1:02d}"} for i in range(10)]

    # 10 cameras on 10 screens -> 10 screens, 1x1 (1分1) each
    a10 = compute_screen_allocation(cams, 10)
    assert len(a10) == 10
    assert all(a.split_label == "1分1" and len(a.cameras) == 1 for a in a10)
    assert "10 螢幕各 1分1" in summarize_allocation(a10)

    # 10 cameras on 5 screens -> 5 screens, 1x2 (1分2) each
    a5 = compute_screen_allocation(cams, 5)
    assert len(a5) == 5
    assert all(a.split_label == "1分2" and len(a.cameras) == 2 for a in a5)

    # 10 cameras on 3 screens -> 4, 3, 3 cameras -> all 1分4
    a3 = compute_screen_allocation(cams, 3)
    assert len(a3) == 3
    assert [len(a.cameras) for a in a3] == [4, 3, 3]
    assert all(a.split_label == "1分4" for a in a3)

    # 10 cameras on 1 screen -> 1 screen with 1分16
    a1 = compute_screen_allocation(cams, 1)
    assert len(a1) == 1 and a1[0].split_label == "1分16" and len(a1[0].cameras) == 10

    # 4 cameras on 1 screen -> 1分4
    a4_1 = compute_screen_allocation(cams[:4], 1)
    assert len(a4_1) == 1 and a4_1[0].split_label == "1分4"


def test_cctv_service_persistence_and_view_rendering(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db = WorkbenchDB(tmp_path / "cctv.db")
    svc = CCTVWallService(db)

    # Build stream URL with credentials safely escaped
    url = build_stream_url("192.168.1.50", 554, "RTSP", "admin", "p@ss/1")
    assert url.startswith("rtsp://admin:p%40ss%2F1@192.168.1.50:554/")

    cams = svc.load_demo_cameras(4)
    assert len(cams) == 4

    view = CCTVWallView(svc)
    try:
        view.resize(1180, 720)
        view.show()
        app.processEvents()
        assert view.cam_table.rowCount() == 4
        assert len(view._tiles) == 4
        assert "鏡頭：4 支" in view.lbl_summary.text()

        # Allocate onto screen(s) and close cleanly
        view._on_allocate_screens()
        assert len(view._wall_windows) >= 1
        view.close_external_walls()
        assert len(view._wall_windows) == 0
    finally:
        view.stop_all_streams()
        view.close()
        app.processEvents()
