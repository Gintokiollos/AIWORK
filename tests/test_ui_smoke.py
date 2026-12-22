"""Headless PySide6 UI smoke & P0/P1 regression tests (QT_QPA_PLATFORM=offscreen)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QCoreApplication, Qt
from PySide6.QtWidgets import QApplication, QTableWidgetItem

from core.config import AppConfig
from ui.main_window import MainWindow
from ui.workers import TaskWorker


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_main_window_offscreen_smoke_and_background_worker(mock_config: AppConfig, tmp_path: Path):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "ui_smoke.db")

    # Verify standard desktop chrome components exist and unified status bar is truthful
    assert win.menuBar() is not None
    assert len(win.menuBar().actions()) == 5
    assert win.statusBar() is not None
    assert "AI：離線示範" in win.lbl_mode.text()
    assert "外網搜尋：" in win.lbl_model.text()

    # Verify global font scaling widens sidebar dynamically (14pt safe)
    w_before = win.sidebar.width()
    win.increase_font_size()
    win.increase_font_size()
    assert win.sidebar.width() >= w_before
    win.decrease_font_size()
    win.decrease_font_size()

    # Switch across Home + all 6 business modules + recent task logs cleanly via categorized sidebar
    for idx in range(len(win.module_entries)):
        win.navigate_to_module(idx)
        app.processEvents()
        assert win.stack.currentIndex() == idx

    # Verify table writability in Document Organizer view
    win.navigate_to_module(5)
    win.doc_view.table.setRowCount(1)
    win.doc_view.table.setItem(0, 2, QTableWidgetItem("碳中和有限公司"))
    assert win.doc_view.table.item(0, 2).text() == "碳中和有限公司"

    # Verify theme toggle works cleanly
    win.toggle_theme()
    win.toggle_theme()

    # Verify QThread background TaskWorker runs and finishes without crashing UI
    done_flag = {"value": None}

    def sample_bg_job(progress_cb=None, cancel_check=None):
        if progress_cb:
            progress_cb(1, 1, "測試背景進度")
        return 42

    worker = TaskWorker(sample_bg_job)
    worker.finished_ok.connect(lambda v: done_flag.__setitem__("value", v))
    worker.start()
    assert worker.wait(5000) is True
    QCoreApplication.processEvents()
    assert done_flag["value"] == 42

    win.close()


def test_p0_regressions_image_sync_report_sort_mode_switch_online_toggle_and_kb_demo(
    ensure_test_data: Path, mock_config: AppConfig, tmp_path: Path
):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "p0_reg.db")

    # ---- P0-1: Image Finder thumbnail click syncs table & review updates the exact selected image ----
    img_dir = ensure_test_data / "module5_images"
    imgs = sorted(p for p in img_dir.glob("*.png") if not p.name.startswith("reference_"))[:4]
    results = win.image_service.inspect_batch(imgs, "右上角紅色圓形接頭")
    win.image_view._on_inspect_done(results)
    assert win.image_view._current_index == 0
    assert win.image_view.table.currentRow() == 0
    # Click thumbnail #2
    win.image_view.thumb_list.setCurrentRow(2)
    app.processEvents()
    assert win.image_view._current_index == 2
    assert win.image_view.table.currentRow() == 2
    target_fname = win.image_view._filtered_results[2].filename
    win.image_view._override_review("已核對－未命中", "未命中")
    updated = next(r for r in win.image_view.results if r.filename == target_fname)
    assert updated.review_status == "已核對－未命中"
    assert updated.bucket == "未命中"

    # ---- P0-2 & P0-3 & P0-4: Report numeric sort + preview sync + mode switch clear + online toggle untouched ----
    win.report_view.online_check.setChecked(False)
    app.processEvents()
    assert "外網搜尋：已關閉" in win.lbl_model.text()
    # Calling load sample in web mode MUST NOT re-enable online_check
    win.report_view._switch_mode("web")
    win.report_view.on_load_sample_data()
    assert win.report_view.online_check.isChecked() is False

    # Switch to local mode, load report, sort by 金額 descending, verify numeric sort AND preview match
    win.report_view._switch_mode("local")
    csv_p = ensure_test_data / "module3_reports" / "business_records.csv"
    rep = win.report_service.search_and_aggregate(csv_p, keywords=["IAQS"], deduplicate=True)
    win.report_view._on_report_ready(rep)
    assert win.report_view.btn_export.isEnabled() is True

    # Find amount column index and sort descending
    amt_col = next(
        c for c in range(win.report_view.records_table.columnCount())
        if win.report_view.records_table.horizontalHeaderItem(c).text() == "金額"
    )
    win.report_view.records_table.sortItems(amt_col, Qt.SortOrder.DescendingOrder)
    app.processEvents()
    top_amt = float(win.report_view.records_table.item(0, amt_col).text().replace(",", ""))
    second_amt = float(win.report_view.records_table.item(1, amt_col).text().replace(",", ""))
    assert top_amt >= second_amt

    # Clicking row 0 after sort must preview row 0's actual record
    win.report_view._on_record_selected(0, 0, -1, -1)
    top_date = win.report_view.records_table.item(0, 0).text()
    assert top_date in win.report_view.item_preview.toPlainText()

    # Switching mode back to web MUST clear stale local results and disable export
    win.report_view._switch_mode("web")
    assert win.report_view.current_report is None
    assert win.report_view.records_table.rowCount() == 0
    assert win.report_view.btn_export.isEnabled() is False

    # ---- P0-5: Clean production KB view (no demo buttons) + folder auto-index ----
    kb_folder = tmp_path / "kb_company_folder"
    (kb_folder / "sub").mkdir(parents=True)
    (kb_folder / "real_company_doc.txt").write_text("公司正式文件：產品標準交期為 14 個工作天。", encoding="utf-8")
    (kb_folder / "sub" / "policy.md").write_text("# 政策\n差旅報帳需於 7 日內提交。", encoding="utf-8")
    (kb_folder / "ignored.bin").write_bytes(b"\x00\x01\x02")
    (kb_folder / "~$locked.docx").write_bytes(b"temp")
    assert not hasattr(win.kb_view, "btn_remove_demo")
    summary = win.kb_service.index_folder(kb_folder, access_role="public")
    assert summary["indexed_docs"] == 2
    assert summary["skipped_files"] == 2
    win.kb_view.refresh_doc_table()
    names = [win.kb_view.doc_table.item(r, 0).text() for r in range(win.kb_view.doc_table.rowCount())]
    assert sorted(names) == ["policy.md", "real_company_doc.txt"]

    # ---- P1 CSV heuristic regression: po_sensors_q2.csv must not be classified as company "品項" ----
    po_csv = ensure_test_data / "module1_docs" / "po_sensors_q2.csv"
    po_item = win.doc_service.analyze_file(po_csv)
    assert po_item.company_name != "品項"

    win.close()
