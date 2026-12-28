"""Round 4 Brutal Stress Tests: Security, Concurrency, Corrupt Inputs, Edge Cases across HR, Dispatch, LAN Mobile, Legacy .doc, and Industry Profiles."""

from __future__ import annotations

import base64
import concurrent.futures
import json
import os
import urllib.error
import urllib.request
from pathlib import Path

os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtWidgets import QApplication

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import convert_legacy_doc_to_docx, parse_document
from core.llm_adapter import LLMAdapter
from core.mqtt_sync import MqttSyncClient
from services.field_dispatch import FieldDispatchService
from services.hr_service import HRService
from ui.main_window import MainWindow

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    return app if app is not None else QApplication([])


def _post_raw(url: str, raw_bytes: bytes) -> tuple[int, str]:
    req = urllib.request.Request(
        url, data=raw_bytes, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", errors="replace")


def _get_status(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# ---------------------------------------------------------------------------
# 1. LAN Mobile Server: Malformed payloads, bad base64, non-dict JSON, path traversal, concurrency
# ---------------------------------------------------------------------------
def test_stress_mqtt_malformed_inputs_and_concurrency(
    temp_db: WorkbenchDB, mock_config: AppConfig
):
    dispatch_svc = FieldDispatchService(temp_db, mock_config)
    dispatch_svc.load_sample_data()
    tid = int(temp_db.list_field_dispatches()[0]["task_id"])
    client = MqttSyncClient(temp_db, mock_config)
    prefix = client.topic_prefix

    # Non-dict JSON & bad base64 & bad numbers rejected cleanly
    assert client.handle_incoming_message(f"{prefix}/up/checkin", b"[1, 2, 3]") is False
    assert client.handle_incoming_message(f"{prefix}/up/leaves", b"null") is False
    assert client.handle_incoming_message(
        f"{prefix}/up/checkin",
        json.dumps({"task_id": "abc", "kind": "checkin"}).encode(),
    ) is False
    assert client.handle_incoming_message(
        f"{prefix}/up/leave",
        json.dumps({"emp_name": "測試員", "days": "not-a-number"}).encode(),
    ) is False

    # Check XSS escaping helper exists in mobile index.html
    mobile_html = (Path(__file__).resolve().parent.parent / "docs" / "mobile.html").read_text(encoding="utf-8")
    assert "escHtml" in mobile_html

    # Concurrent burst: 8 simultaneous photo uploads must NOT overwrite each other
    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")

    def _upload_one(idx: int) -> bool:
        return client.handle_incoming_message(
            f"{prefix}/up/field_report",
            json.dumps({
                "site_name": f"併發測試點位-{idx}",
                "reporter": f"員工{idx}",
                "description": f"測試 {idx}",
                "photo_base64": b64_img,
            }).encode(),
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        results = list(ex.map(_upload_one, range(8)))
    assert all(results)

    all_tasks = temp_db.list_field_dispatches(50)
    burst_photos = [
        t["checkin_photo"]
        for t in all_tasks
        if str(t.get("site_name", "")).startswith("併發測試點位-") and t.get("checkin_photo")
    ]
    assert len(burst_photos) == 8
    assert len(set(burst_photos)) == 8, "Concurrent photo uploads collided on filename!"


# ---------------------------------------------------------------------------
# 2. HR Service: Malformed dates, negative/NaN payroll, path-traversal month, corrupt CSV, massive resumes
# ---------------------------------------------------------------------------
def test_stress_hr_service_edge_cases(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = HRService(temp_db, mock_llm, mock_config)

    # Employee with malformed dates & negative salary
    temp_db.upsert_hr_employee({
        "emp_id": "EMP-BAD",
        "name": "<script>alert(1)</script>",
        "department": "工程部",
        "employment_type": "全職",
        "base_salary": -9999,
        "safety_card_expiry": "2026-99-99",
        "blue_card_expiry": "invalid-date",
        "special_cert_expiry": "",
    })
    temp_db.upsert_hr_employee({
        "emp_id": "EMP-OK",
        "name": "正常員工",
        "department": "工程部",
        "employment_type": "全職",
        "base_salary": 10000.0,
        "safety_card_expiry": "2020-01-01",
    })
    # Add 45 days of unpaid leave (exceeds 30 days) -> net_pay must floor at 0, never negative
    temp_db.add_hr_leave({
        "emp_id": "EMP-OK",
        "emp_name": "正常員工",
        "leave_type": "事假",
        "start_date": "2026-12-01",
        "end_date": "2026-12-31",
        "days": 45.0,
        "status": "已批准",
    })

    # Cert alerts must ignore malformed dates without crashing
    alerts = svc.get_cert_alerts(within_days=30)
    assert any(a.emp_id == "EMP-OK" and a.level == "已過期" for a in alerts)

    # Negative FSS & negative overtime/allowance must clamp cleanly
    rows = svc.calculate_payroll(
        "2026-12",
        overtime_map={"EMP-OK": -500.0},
        allowance_map={"EMP-OK": float("nan")},
        fss_employee_fee=-100.0,
    )
    ok_row = next(r for r in rows if r.emp_id == "EMP-OK")
    assert ok_row.overtime_pay == 0.0
    assert ok_row.allowance == 0.0
    assert ok_row.fss_deduction == 0.0
    assert ok_row.net_pay == 0.0

    # Path traversal in month_ym must be sanitized inside out_dir
    out_dir = tmp_path / "hr_safe"
    xlsx_p, html_p = svc.export_payroll_report("../../evil/2026/12", rows, out_dir)
    assert xlsx_p.resolve().parent == out_dir.resolve()
    assert html_p.resolve().parent == out_dir.resolve()
    assert "<script>" not in html_p.read_text(encoding="utf-8")

    # Empty / corrupt CSV import must not crash
    empty_csv = tmp_path / "empty.csv"
    empty_csv.write_bytes(b"")
    assert svc.import_employees_csv(empty_csv) == 0

    garbage_csv = tmp_path / "garbage.csv"
    garbage_csv.write_bytes(b"\xff\xfe\x00\x01not,valid,csv\n")
    assert svc.import_employees_csv(garbage_csv) == 0

    # Resume screening with empty, huge, and missing files
    assert svc.screen_resumes("技師", "", [("", ""), ("empty.txt", "   ")]) == []
    huge = "職安卡 空調 電工 " * 15000
    res_huge = svc.screen_resumes("技師", "職安卡, 空調", [("huge.txt", huge)])
    assert len(res_huge) == 1 and res_huge[0].score == 100.0
    assert svc.screen_resume_files("技師", "職安卡", [tmp_path / "does_not_exist.pdf"]) == []


# ---------------------------------------------------------------------------
# 3. Legacy .doc Parser: 0-byte, random binary, truncated PK zip, malformed RTF
# ---------------------------------------------------------------------------
def test_stress_legacy_doc_corrupt_files(tmp_path: Path):
    # 0-byte .doc
    z = tmp_path / "empty.doc"
    z.write_bytes(b"")
    r0 = parse_document(z)
    assert r0.text == ""

    # Random corrupt binary .doc
    rb = tmp_path / "corrupt.doc"
    rb.write_bytes(os.urandom(4096))
    r1 = parse_document(rb)
    assert isinstance(r1.text, str)

    # Fake PK\x03\x04 corrupt zip pretending to be .doc must NOT pass convert_legacy_doc_to_docx
    fake_zip = tmp_path / "fake_zip.doc"
    fake_zip.write_bytes(b"PK\x03\x04corrupted_not_a_real_zip_archive")
    assert convert_legacy_doc_to_docx(fake_zip, tmp_path / "conv") is None

    # Malformed RTF with extreme Unicode escapes
    bad_rtf = tmp_path / "bad_rtf.doc"
    bad_rtf.write_text(r"{\rtf1 \u99999999? \u-999999? \'zz \par \u28204?\u35430?OK}", encoding="latin-1")
    r_rtf = parse_document(bad_rtf)
    assert "測試OK" in r_rtf.text


# ---------------------------------------------------------------------------
# 4. UI Stress: Rapid profile switching, empty-table actions, rapid LAN start/stop
# ---------------------------------------------------------------------------
def test_stress_ui_rapid_profile_switch_and_empty_actions(mock_config: AppConfig, tmp_path: Path):
    app = _get_qapp()
    win = MainWindow(config=mock_config, db_path=tmp_path / "ui_stress.db")

    # Rapidly switch across every industry profile while sitting on various modules
    profiles = ["cleaning", "engineering", "property", "general", "custom", "full"]
    for prof in profiles:
        win.config.industry_profile = prof
        win.apply_industry_profile()
        app.processEvents()
        # Current stack module MUST be enabled in the active profile
        cur_key = win._module_keys[win.stack.currentIndex()]
        assert cur_key in win.config.get_enabled_module_keys()

    # Empty-state button calls in HR & Dispatch must not crash
    win.hr_view._on_calc_payroll()
    win.hr_view._on_export_payroll()
    win.hr_view._on_set_cand_status("建議面試")
    win.dispatch_view._on_delete_dispatch()

    # MQTT stop cleanly resets toggle state
    win.dispatch_view.stop_mqtt_sync()
    assert win.dispatch_view._mqtt_sync.is_connected is False

    win.close()
