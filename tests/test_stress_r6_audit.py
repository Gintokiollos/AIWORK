"""Round 2 Adversarial QA Audit regression tests (test_stress_r6_audit.py)."""

from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.llm_adapter import LLMAdapter
from core.mqtt_sync import MqttSyncClient
from services.field_dispatch import FieldDispatchService
from services.hr_service import HRService
from ui.views.field_dispatch_view import FieldDispatchView


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_field_dispatch_show_photo_remote_url_and_invalid_path_no_crash(
    temp_db: WorkbenchDB, mock_config: AppConfig
) -> None:
    _ensure_qapp()
    svc = FieldDispatchService(temp_db, mock_config)
    tid = temp_db.add_field_dispatch(
        {
            "task_date": "2026-12-25",
            "time_slot": "09:00-12:00",
            "site_name": "遠端打卡測試大廈",
            "service_item": "日常清潔",
            "assignee_name": "陳大文",
            "status": "待驗收",
            "checkin_time": "2026-12-25 09:01",
            "checkin_photo": "https://sync.example.com/photo.jpg?sig=abc&k=1",
            "checkout_time": "2026-12-25 11:55",
            "checkout_photo": "invalid\x00path*?name.jpg",
        }
    )
    assert tid > 0
    view = FieldDispatchView(svc)
    try:
        view.on_refresh()
        view.table.selectRow(0)
        view._on_row_selected(0)
        assert "雲端" in view.img_checkin.text()
        assert "尚未上傳" in view.img_checkout.text()
    finally:
        view.stop_mqtt_sync()
        view.close()


def test_field_dispatch_on_refresh_preserves_selected_task_and_handles_null_times(
    temp_db: WorkbenchDB, mock_config: AppConfig
) -> None:
    _ensure_qapp()
    svc = FieldDispatchService(temp_db, mock_config)
    tid_a = temp_db.add_field_dispatch(
        {
            "task_date": "2026-12-25",
            "time_slot": "09:00-12:00",
            "site_name": "舊派單 A",
            "service_item": "大堂清潔",
            "assignee_name": "員工甲",
            "status": "待驗收",
        }
    )
    view = FieldDispatchView(svc)
    try:
        view.on_refresh()
        view.table.selectRow(0)
        view._on_row_selected(0)
        assert view._current_task()["task_id"] == tid_a

        # A newer task arrives (e.g. mobile field_report) and sorts to row 0
        tid_b = temp_db.add_field_dispatch(
            {
                "task_date": "2026-12-25",
                "time_slot": "13:00-15:00",
                "site_name": "新派單 B",
                "service_item": "巡查回報",
                "assignee_name": "員工乙",
                "status": "待驗收",
            }
        )
        assert tid_b > tid_a

        # Periodic LAN timer refresh must keep tid_a selected instead of shifting to tid_b
        view.on_refresh()
        cur = view._current_task()
        assert cur is not None
        assert cur["task_id"] == tid_a

        # NULL checkin_time with non-empty checkout_time must not raise TypeError
        temp_db.update_field_dispatch(tid_a, {"checkin_time": None, "checkout_time": "2026-12-25 11:50"})
        view.on_refresh()
        cur2 = view._current_task()
        assert cur2 is not None and cur2["task_id"] == tid_a

        # Deleting the selected task while another task remains clears selection & detail pane
        temp_db.delete_field_dispatch(tid_a)
        view.on_refresh()
        assert view._current_task() is None
        assert "點選左側" in view.lbl_meta.text()
    finally:
        view.stop_mqtt_sync()
        view.close()


def test_hr_export_payroll_escapes_currency_xss(
    temp_db: WorkbenchDB, mock_config: AppConfig, mock_llm: LLMAdapter, tmp_path: Path
) -> None:
    svc = HRService(temp_db, mock_llm, mock_config)
    temp_db.upsert_hr_employee(
        {
            "emp_id": "XSS-01",
            "name": "安全測試員",
            "department": "財務部",
            "position": "專員",
            "employment_type": "全職",
            "base_salary": 18000,
            "currency": '<script>alert("xss")</script>',
            "status": "在職",
        }
    )
    rows = svc.calculate_payroll("2026-12")
    assert len(rows) == 1
    _xlsx, html_p = svc.export_payroll_report("2026-12", rows, tmp_path)
    content = html_p.read_text(encoding="utf-8")
    assert '<script>alert("xss")</script>' not in content
    assert "&lt;script&gt;alert(&quot;xss&quot;)&lt;/script&gt;" in content


def test_mqtt_sync_empty_base64_photo_does_not_create_empty_file(
    temp_db: WorkbenchDB, mock_config: AppConfig
) -> None:
    cli = MqttSyncClient(temp_db, mock_config)
    ok1 = cli.handle_incoming_message(
        "aiwork/AIWORK88/up/field_report",
        json.dumps(
            {
                "site_name": "空照片測試點",
                "reporter": "測試員",
                "description": "無有效圖檔",
                "photo_base64": "data:image/jpeg;base64,",
            }
        ).encode("utf-8"),
    )
    assert ok1 is True
    tasks = temp_db.list_field_dispatches()
    assert len(tasks) == 1
    tid = tasks[0]["task_id"]
    assert tasks[0]["checkin_photo"] == ""

    ok2 = cli.handle_incoming_message(
        "aiwork/AIWORK88/up/checkin",
        json.dumps(
            {
                "task_id": tid,
                "kind": "checkout",
                "photo_base64": "data:image/jpeg;base64,",
            }
        ).encode("utf-8"),
    )
    assert ok2 is True
    task2 = temp_db.get_field_dispatch(tid)
    assert task2 is not None
    assert task2["checkout_photo"] == ""
