"""Round 5 Adversarial UI & Integration Stress Tests (PySide6 offscreen + Mobile PWA)."""

from __future__ import annotations

import os
import re
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QTableWidgetItem

from core.config import ALL_TOGGLEABLE_MODULES, AppConfig, INDUSTRY_PROFILES
from ui.main_window import MainWindow
from ui.theme import FONT_STEPS_PT
from ui.widgets.settings_dialog import SettingsDialog


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _patch_dialogs(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Intercept modal QMessageBox / QFileDialog calls so offscreen tests never block."""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        staticmethod(lambda _p, title, text, *_a, **_kw: (calls.append(("warning", f"{title}:{text}")), QMessageBox.StandardButton.Ok)[1]),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        staticmethod(lambda _p, title, text, *_a, **_kw: (calls.append(("info", f"{title}:{text}")), QMessageBox.StandardButton.Ok)[1]),
    )
    monkeypatch.setattr(
        QMessageBox,
        "question",
        staticmethod(lambda _p, title, text, *_a, **_kw: (calls.append(("question", f"{title}:{text}")), QMessageBox.StandardButton.Yes)[1]),
    )
    monkeypatch.setattr(QMessageBox, "exec", lambda self: int(QMessageBox.StandardButton.Ok))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *_a, **_kw: ("", "")))
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", staticmethod(lambda *_a, **_kw: ([], "")))
    monkeypatch.setattr(QFileDialog, "getSaveFileName", staticmethod(lambda *_a, **_kw: ("", "")))
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(lambda *_a, **_kw: ""))
    return calls


# =============================================================================
# 1. Empty-State Stress Across All 10 Views
# =============================================================================
def test_all_10_views_empty_state_actions_no_crash(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_empty.db")
    try:
        assert len(win.module_entries) == 10
        for idx, (_name, view) in enumerate(win.module_entries):
            win.navigate_to_module(idx)
            app.processEvents()
            view.on_refresh()
            view.on_activated()
            view.on_save_draft()
            view.reset_layout()
            view.on_import_action()
            view.on_export_action()
            # Trigger run action in empty state (should show friendly error, never crash)
            view.on_run_action()
            app.processEvents()

        # Specific empty-state buttons on HRView
        win.hr_view._on_edit_employee()
        win.hr_view._on_delete_employee()
        win.hr_view._on_new_leave()
        win.hr_view._on_set_leave_status("已批准")
        win.hr_view._on_calc_payroll()
        win.hr_view._on_export_payroll()
        win.hr_view._on_screen_pasted_resume()
        win.hr_view._on_set_cand_status("建議面試")

        # Specific empty-state buttons on FieldDispatchView
        win.dispatch_view._on_upload_photo("checkin")
        win.dispatch_view._on_upload_photo("checkout")
        win.dispatch_view._on_review(True)
        win.dispatch_view._on_review(False)
        win.dispatch_view._on_delete_dispatch()
        win.dispatch_view._on_export_report()

        # Specific empty-state buttons on QuoteGeneratorView
        win.quote_view._on_add_manual_item()
        win.quote_view._on_replace_selected_row()
        win.quote_view._on_delete_row()
        win.quote_view._recalculate()
        win.quote_view._on_export_docx()
        win.quote_view._on_generate_proposal()
        win.quote_view._on_show_history()

        # Specific empty-state buttons on ImageFinderView
        win.image_view._override_review("已核對－命中", "命中")
        win.image_view._on_export_inspection_report()
        win.image_view.img_list.remove_selected()
        win.image_view.img_list.clear_all()

        # Specific empty-state buttons on KnowledgeBaseView
        win.kb_view._on_index_clicked()
        win.kb_view._on_remove_selected_doc()
        win.kb_view.on_export_kb_package()
        win.kb_view._on_clear_kb()
        app.processEvents()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 2. HRView Adversarial Tests (All-Resigned Leave, Invalid Payroll Cells, Corrupt CSV)
# =============================================================================
def test_hr_view_all_resigned_leave_guard(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    calls = _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_hr_resigned.db")
    try:
        # Insert only a resigned employee
        win.hr_service.db.upsert_hr_employee({
            "emp_id": "EMP-999",
            "name": "已離職員工",
            "department": "工程部",
            "status": "離職",
            "base_salary": 20000.0,
        })
        win.hr_view.on_refresh()
        # Even if a dialog were opened, _on_new_leave must NOT open it or insert a blank leave
        monkeypatch.setattr(QDialog, "exec", lambda self: int(QDialog.DialogCode.Accepted))
        win.hr_view._on_new_leave()
        app.processEvents()
        leaves = win.hr_service.db.list_hr_leaves(50)
        assert len(leaves) == 0, f"Should not allow leave for resigned-only roster, got: {leaves}"
        assert any(kind == "warning" for kind, _ in calls)
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


def test_hr_view_payroll_invalid_text_and_corrupt_csv(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    calls = _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_hr_payroll.db")
    try:
        win.hr_view.on_load_sample_data()
        win.hr_view._on_calc_payroll()
        assert win.hr_view.payroll_table.rowCount() >= 3

        # Inject adversarial values into overtime (col 4) and allowance (col 5)
        bad_vals = [("abc", "xyz"), ("nan", "inf"), ("-99999", "-inf"), ("1,250.50", "300")]
        for r, (ot_s, al_s) in enumerate(bad_vals):
            if r < win.hr_view.payroll_table.rowCount():
                win.hr_view.payroll_table.setItem(r, 4, QTableWidgetItem(ot_s))
                win.hr_view.payroll_table.setItem(r, 5, QTableWidgetItem(al_s))

        win.hr_view._on_calc_payroll()
        app.processEvents()
        for row in win.hr_view._payroll_rows:
            assert row.overtime_pay >= 0.0
            assert row.allowance >= 0.0
            assert row.net_pay >= 0.0
        assert "nan" not in win.hr_view.lbl_payroll_total.text().lower()
        assert "inf" not in win.hr_view.lbl_payroll_total.text().lower()

        # Test corrupt/missing CSV import does not raise unhandled exception
        missing_csv = str(tmp_path / "does_not_exist.csv")
        monkeypatch.setattr(QFileDialog, "getOpenFileName", staticmethod(lambda *_a, **_kw: (missing_csv, "")))
        win.hr_view._on_import_employees()
        assert any("匯入" in msg for _, msg in calls)

        # Toggle cert drawer repeatedly
        win.hr_view.btn_toggle_alerts.setChecked(False)
        assert win.hr_view.cert_drawer.isHidden()
        win.hr_view.btn_toggle_alerts.setChecked(True)
        assert not win.hr_view.cert_drawer.isHidden()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 3. FieldDispatchView Adversarial Tests (Stale Right Pane on Delete, Failed LAN Start)
# =============================================================================
def test_field_dispatch_delete_clears_right_pane_and_toggle(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_dispatch.db")
    try:
        win.dispatch_service.db.add_field_dispatch({
            "task_date": "2026-12-25",
            "time_slot": "09:00-12:00",
            "site_name": "測試大堂A",
            "service_item": "日常清潔",
            "assignee_name": "陳師傅",
            "status": "待出發",
        })
        win.dispatch_view.on_refresh()
        win.dispatch_view.table.selectRow(0)
        win.dispatch_view.table.setCurrentCell(0, 0)
        app.processEvents()
        assert "測試大堂A" in win.dispatch_view.lbl_meta.text()
        win.dispatch_view.note_edit.setText("舊備註內容")

        # Delete the only dispatch row -> right pane MUST clear stale task info
        win.dispatch_view._on_delete_dispatch()
        app.processEvents()
        assert win.dispatch_view.table.rowCount() == 0
        assert "測試大堂A" not in win.dispatch_view.lbl_meta.text()
        assert win.dispatch_view.note_edit.text() == ""

        # Toggle right detail pane
        win.dispatch_view.btn_toggle_right.setChecked(False)
        assert win.dispatch_view.right_pane.isHidden()
        win.dispatch_view.btn_toggle_right.setChecked(True)
        assert not win.dispatch_view.right_pane.isHidden()

        # Simulate LAN server start failure -> copy URL must NOT claim copied
        monkeypatch.setattr(win.dispatch_view._lan_server, "start", lambda: (_ for _ in ()).throw(OSError("port busy")))
        emitted: list[str] = []
        win.dispatch_view.status_message.connect(emitted.append)
        win.dispatch_view._on_copy_lan_url()
        assert not any("已複製" in m for m in emitted)
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 4. QuoteGeneratorView Adversarial Tests (Invalid Cell Edits, Replace Custom Row)
# =============================================================================
def test_quote_view_invalid_cell_edits_and_replace_custom_row(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_quote.db")
    try:
        win.quote_service.db.upsert_products([{
            "sku": "SKU-001",
            "name": "空氣品質監測器",
            "unit": "台",
            "unit_price": 2000.0,
            "max_discount": 0.2,
            "tax_rate": 0.05,
            "status": "active",
            "currency": "HKD",
        }])
        win.quote_view.refresh_catalog()

        # Add custom item first, then replace it with catalog SKU-001
        win.quote_view.raw_items = [{
            "sku_or_name": "自訂施工費",
            "unit": "式",
            "qty": 1,
            "unit_price": 9999.0,
            "discount_rate": 0.0,
            "manual_price": True,
            "notes": "人工輸入",
        }]
        win.quote_view._recalculate()
        assert win.quote_view.table.rowCount() == 1
        win.quote_view.table.selectRow(0)
        win.quote_view.table.setCurrentCell(0, 0)
        win.quote_view._on_replace_selected_row()
        app.processEvents()
        # Stale manual_price / unit_price must be removed when replaced with catalog item
        assert "manual_price" not in win.quote_view.raw_items[0]
        assert "unit_price" not in win.quote_view.raw_items[0]
        assert win.quote_view.current_draft is not None
        assert win.quote_view.current_draft.items[0].unit_price == 2000.0

        # Edit invalid / adversarial values into qty (col 2) and discount% (col 4)
        for bad_qty, expected_qty in [
            ("abc", 0),
            ("-5", -5),
            ("1,000", 1000),
            ("999999999999", 999999999999),
            ("nan", 0),
            ("2", 2),
        ]:
            win.quote_view.table.item(0, 2).setText(bad_qty)
            app.processEvents()
            assert win.quote_view.raw_items[0]["qty"] == expected_qty

        for bad_disc in ["abc", "nan", "inf", "-20%", "150%", "15.5%"]:
            win.quote_view.table.item(0, 4).setText(bad_disc)
            app.processEvents()
            d = win.quote_view.raw_items[0]["discount_rate"]
            assert 0.0 <= d <= 1.0

        # Toggle right detail pane & collapsible template section
        win.quote_view.btn_toggle_right.setChecked(True)
        assert not win.quote_view.right_pane.isHidden()
        win.quote_view.btn_toggle_right.setChecked(False)
        assert win.quote_view.right_pane.isHidden()
        win.quote_view.tpl_section.toggle_btn.setChecked(True)
        assert not win.quote_view.tpl_section.content.isHidden()
        win.quote_view.tpl_section.toggle_btn.setChecked(False)
        assert win.quote_view.tpl_section.content.isHidden()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 5. DismissibleGuideBar + KeywordReportView Mode Switch + Right Pane
# =============================================================================
def test_keyword_report_dismiss_guide_and_mode_switch(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_report.db")
    try:
        win.navigate_to_module(2)
        app.processEvents()
        # Dismiss guide bar
        win.report_view.step_guide._btn_close.click()
        assert win.report_view.step_guide.isHidden()

        # Switch modes repeatedly after dismissing guide bar
        for _ in range(3):
            win.report_view._switch_mode("local")
            app.processEvents()
            assert win.report_view.step_guide.isHidden()
            win.report_view._switch_mode("web")
            app.processEvents()
            assert win.report_view.step_guide.isHidden()

        # Toggle right pane & advanced collapsible section
        win.report_view.btn_toggle_right.setChecked(True)
        assert not win.report_view.right_pane.isHidden()
        win.report_view.btn_toggle_right.setChecked(False)
        assert win.report_view.right_pane.isHidden()
        win.report_view.advanced_section.toggle_btn.setChecked(True)
        assert not win.report_view.advanced_section.content.isHidden()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 6. KnowledgeBaseView Clear State + Nonexistent Folder + ImageFinderView Toggles
# =============================================================================
def test_kb_clear_and_image_finder_toggles(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    calls = _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_kb_img.db")
    try:
        # Nonexistent folder import must not crash
        win.kb_view.import_folder_into_kb(tmp_path / "no_such_dir")
        assert any(kind == "warning" for kind, _ in calls)

        # Clear KB must reset _last_answer and meta_label
        win.kb_view._last_answer = object()  # type: ignore[assignment]
        win.kb_view.meta_label.setText("舊狀態")
        win.kb_view._on_clear_kb()
        assert win.kb_view._last_answer is None
        assert "待提問" in win.kb_view.meta_label.text()

        # Toggle KB right pane
        win.kb_view.btn_toggle_right.setChecked(True)
        assert not win.kb_view.right_pane.isHidden()
        win.kb_view.btn_toggle_right.setChecked(False)
        assert win.kb_view.right_pane.isHidden()

        # ImageFinderView mode switching & bucket filtering & right pane toggle
        for i in range(win.image_view.mode_combo.count()):
            win.image_view.mode_combo.setCurrentIndex(i)
            app.processEvents()
        for b in ["全部", "命中", "存疑", "未命中"]:
            win.image_view.bucket_combo.setCurrentText(b)
            app.processEvents()
        win.image_view.btn_toggle_right.setChecked(True)
        assert not win.image_view.right_pane.isHidden()
        win.image_view.btn_toggle_right.setChecked(False)
        assert win.image_view.right_pane.isHidden()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 7. SettingsDialog Profiles, Unchecking All Modules, Cancel vs Save, Sidebar Sync
# =============================================================================
def test_settings_dialog_profiles_cancel_save_and_sidebar_sync(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    monkeypatch.setattr(AppConfig, "save_to_env", lambda self: None)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_settings.db")
    try:
        # 7a. Open SettingsDialog, toggle profiles & checkboxes, then CANCEL -> config untouched
        orig_profile = win.config.industry_profile
        orig_modules = win.config.enabled_modules
        dlg = SettingsDialog(win.config, win)
        for key in INDUSTRY_PROFILES:
            idx = dlg.profile_combo.findData(key)
            assert idx >= 0
            dlg.profile_combo.setCurrentIndex(idx)
            app.processEvents()
        # Uncheck a module -> switches to custom
        dlg.module_checks["quote"].setChecked(False)
        assert dlg.profile_combo.currentData() == "custom"
        dlg.reject()
        assert win.config.industry_profile == orig_profile
        assert win.config.enabled_modules == orig_modules

        # 7b. Uncheck ALL toggleable modules and SAVE -> must NOT secretly re-enable all 9 modules!
        dlg2 = SettingsDialog(win.config, win)
        for _k, cb in dlg2.module_checks.items():
            cb.setChecked(False)
        dlg2._on_save()
        enabled = win.config.get_enabled_module_keys()
        assert enabled == {"home"}, f"Unchecking all modules should leave only 'home', got: {enabled}"

        # Apply profile to MainWindow -> HomeView hero CTA & navigate_to_module(1) must NOT jump to disabled quote
        win.apply_industry_profile()
        app.processEvents()
        assert win.stack.currentIndex() == 0
        win.navigate_to_module(1)
        app.processEvents()
        assert win.stack.currentIndex() == 0, "navigate_to_module must not open a disabled/hidden module"
        assert win.home_view.hero_cta.isHidden(), "Home hero CTA should hide when all modules are disabled"

        # 7c. Re-enable full, navigate to Video (index 3), click sidebar Settings, switch to Cleaning -> sidebar must sync to Home (0), not hidden Video!
        win.config.industry_profile = "full"
        win.config.enabled_modules = ""
        win.apply_industry_profile()
        win.navigate_to_module(3)
        assert win.stack.currentIndex() == 3

        def _fake_settings_switch_to_cleaning():
            win.config.industry_profile = "cleaning"
            win.apply_industry_profile()

        monkeypatch.setattr(win, "open_settings_dialog", _fake_settings_switch_to_cleaning)
        settings_row = next(
            r for r in range(win.sidebar.count())
            if win.sidebar.item(r).data(Qt.ItemDataRole.UserRole) == "settings"
        )
        win.sidebar.setCurrentRow(settings_row)
        app.processEvents()
        assert win.stack.currentIndex() == 0
        assert win.sidebar.currentRow() == win._stack_to_sidebar_row[0], (
            "Sidebar row must sync to Home after SettingsDialog hides the previous module"
        )
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 8. Rapid Theme & Font-Size Scaling Stress Across All 10 Views
# =============================================================================
def test_rapid_theme_and_font_scaling_across_all_10_views(
    mock_config: AppConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    app = _get_qapp()
    _patch_dialogs(monkeypatch)
    win = MainWindow(config=mock_config, db_path=tmp_path / "r5_theme_font.db")
    try:
        # Cycle through all 10 views while toggling theme and stepping across full font range
        for idx in range(len(win.module_entries)):
            win.navigate_to_module(idx)
            app.processEvents()
            if idx % 2 == 0:
                win.toggle_theme()
            if idx < len(FONT_STEPS_PT):
                win.increase_font_size()
            else:
                win.decrease_font_size()
            app.processEvents()

        # Explicit full min->max->min sweep to verify bounds on all 10 views
        for _ in range(len(FONT_STEPS_PT)):
            win.increase_font_size()
        assert win._font_pt == FONT_STEPS_PT[-1]
        for _ in range(len(FONT_STEPS_PT)):
            win.decrease_font_size()
        assert win._font_pt == FONT_STEPS_PT[0]
        app.processEvents()
    finally:
        win.close()
        win.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()


# =============================================================================
# 9. Mobile PWA (ui/mobile_web/index.html) Security & Edge-Case Audit
# =============================================================================
def test_mobile_pwa_html_xss_and_edge_cases():
    html_path = Path(__file__).resolve().parent.parent / "ui" / "mobile_web" / "index.html"
    src = html_path.read_text(encoding="utf-8")

    # 9a. Photo URLs in renderTasks MUST be escaped/sanitized (no raw ${t.checkin_photo_url})
    assert 'src="${t.checkin_photo_url}"' not in src, "Unescaped checkin_photo_url XSS in renderTasks()"
    assert 'src="${t.checkout_photo_url}"' not in src, "Unescaped checkout_photo_url XSS in renderTasks()"

    # 9b. Employee dropdown options in loadAll MUST escape emp_id, name, department
    assert 'value="${e.emp_id}|${e.name}"' not in src, "Unescaped employee option XSS in loadAll()"
    assert '${e.name}（${e.department}）' not in src, "Unescaped employee name/department XSS in loadAll()"

    # 9c. Bottom nav tabs in applyCompanyProfile MUST NOT interpolate raw tab keys/labels unescaped
    assert 'id="nav_${k}" onclick="switchTab(\'${k}\')"' not in src, "Unescaped tab key in bottomNav"

    # 9d. switchTab MUST validate known tab names so ?tab=bogus doesn't blank the screen
    assert re.search(r"function\s+switchTab\s*\(\s*tab\s*\)\s*\{[^}]*includes\s*\(\s*tab\s*\)", src, re.S), (
        "switchTab() must guard against unknown tab names"
    )

    # 9e. Auto-bind .then() MUST only call switchTab(qsTab) when doBind actually succeeded
    assert "doBind(saved).then(() => { if (qsTab) switchTab(qsTab); })" not in src, (
        "Failed auto-bind should not invoke switchTab(qsTab)"
    )

    # 9f. submitLeave MUST wrap fetch in try/catch and validate days > 0
    submit_m = re.search(r"async function submitLeave\(\)\s*\{(.*?)\n\}", src, re.S)
    assert submit_m is not None
    submit_body = submit_m.group(1)
    assert "try" in submit_body and "catch" in submit_body, "submitLeave() missing try/catch around fetch"
    assert "isFinite" in submit_body or "isNaN" in submit_body, "submitLeave() missing NaN/finite validation for days"
    assert "selVal.split('|')" not in submit_body, "submitLeave() should use indexOf('|') to handle '|' in names"

    # 9g. onPhotoSelected MUST guard img.onerror and img.width > 0
    photo_m = re.search(r"function onPhotoSelected\(ev\)\s*\{(.*?)\n\}", src, re.S)
    assert photo_m is not None
    photo_body = photo_m.group(1)
    assert "img.onerror" in photo_body, "onPhotoSelected() missing img.onerror handler"
    assert "img.width" in photo_body and ("!img.width" in photo_body or "img.width <= 0" in photo_body or "img.width > 0" in photo_body), (
        "onPhotoSelected() missing zero-width image guard"
    )
