"""Tests for Module 7 HR Service, DB tables, Payroll math, Cert alerts, and UI layout optimizations."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from services.hr_service import HRService
from ui.main_window import MainWindow


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_hr_service_employees_certs_payroll_and_recruiting(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = HRService(temp_db, mock_llm, mock_config)
    res = svc.load_sample_data()
    assert res["employees"] == 5
    assert res["leaves"] == 3

    # Cert expiry alerts detect expired & expiring-soon safety/blue/special certs
    alerts = svc.get_cert_alerts(within_days=30)
    assert len(alerts) >= 3
    assert any(a.level == "已過期" for a in alerts)
    assert any(a.level == "即將到期" for a in alerts)

    # CSV round-trip
    csv_out = svc.export_employees_csv(tmp_path / "emps.csv")
    assert csv_out.exists()
    imported = svc.import_employees_csv(csv_out)
    assert imported == 5

    # Deterministic payroll calculation: EMP-002 has 2 approved unpaid leave days this month
    ym = date.today().strftime("%Y-%m")
    rows = svc.calculate_payroll(
        ym,
        overtime_map={"EMP-001": 1500.0},
        allowance_map={"EMP-002": 500.0},
        fss_employee_fee=30.0,
    )
    assert len(rows) == 5
    emp1 = next(r for r in rows if r.emp_id == "EMP-001")
    assert emp1.net_pay == round(28000.0 + 1500.0 - 30.0, 2)

    emp2 = next(r for r in rows if r.emp_id == "EMP-002")
    expected_deduct = round((16500.0 / 30.0) * 2.0, 2)
    assert emp2.leave_deduction == expected_deduct
    assert emp2.fss_deduction == 0.0  # 外僱藍卡 exempt from local FSS employee share
    assert emp2.net_pay == round(16500.0 + 500.0 - expected_deduct, 2)

    xlsx_p, html_p = svc.export_payroll_report(ym, rows, tmp_path / "hr_out")
    assert xlsx_p.exists() and html_p.exists()

    # JD generation & resume screening
    jd = svc.generate_jd("高級機電工程師", "機電部", "職安卡, 空調, 電工牌")
    assert "職位說明書" in jd and "面試" in jd

    cands = svc.screen_resumes(
        "高級機電工程師",
        "職安卡, 空調, 電工牌, 巡查",
        [
            ("a.txt", "姓名：張大偉\n持有澳門職安卡及電工牌，5年空調系統維護與巡查經驗。"),
            ("b.txt", "姓名：陳小文\n剛畢業，熟悉文書處理。"),
        ],
    )
    assert len(cands) == 2
    assert cands[0].name == "張大偉"
    assert cands[0].score > cands[1].score

    # Verify HR actions record task_logs entries
    hr_logs = [
        log for log in temp_db.list_task_logs(20)
        if log.get("module") == "人力資源管理"
    ]
    hr_titles = [str(log.get("title", "")) for log in hr_logs]
    assert any("薪資試算" in t for t in hr_titles)
    assert any("AI 生成職位說明書" in t for t in hr_titles)
    assert any("AI 履歷篩選" in t for t in hr_titles)


def test_ui_optimizations_and_hr_view_smoke(mock_config: AppConfig, tmp_path: Path):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "hr_ui.db")

    # HR module exists at stack index 8
    win.navigate_to_module(8)
    app.processEvents()
    assert win.stack.currentIndex() == 8

    # Load sample HR data & calculate payroll inside HRView
    win.hr_view.on_load_sample_data()
    assert win.hr_view.emp_table.rowCount() == 5
    assert win.hr_view.cert_table.rowCount() >= 3
    win.hr_view._on_calc_payroll()
    assert win.hr_view.payroll_table.rowCount() == 5
    assert win.hr_view.btn_export_payroll.isEnabled()

    # Verify collapsible right detail panes default hidden and toggle cleanly
    for view in (win.quote_view, win.report_view, win.image_view, win.kb_view):
        assert view.right_pane.isHidden() is True
        view.btn_toggle_right.setChecked(True)
        app.processEvents()
        assert view.right_pane.isHidden() is False
        view.btn_toggle_right.setChecked(False)

    # Verify HomeView refreshes HR alert count
    win.home_view.on_refresh()
    assert int(win.home_view._kpi_vals["employees"].text()) == 5
    assert int(win.home_view._kpi_vals["hr_alerts"].text()) >= 3

    win.close()
