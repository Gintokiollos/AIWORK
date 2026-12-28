"""Round 5 Adversarial Backend & Security Stress Tests.

Targets subtle bugs, crashes, race conditions, security/injection issues,
and edge-case math errors across:
- core/mqtt_sync.py
- core/file_parsers.py
- core/db.py
- core/config.py
- services/hr_service.py
- services/field_dispatch.py
- services/quote_generator.py
"""

from __future__ import annotations

import base64
import concurrent.futures
import http.client
import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import openpyxl
import pytest
from docx import Document

from core.config import AppConfig
from core.db import WorkbenchDB
from core.file_parsers import convert_legacy_doc_to_docx, parse_document
from core.llm_adapter import LLMAdapter
from core.mqtt_sync import MqttSyncClient
from core.paths import get_data_dir
from services.field_dispatch import FieldDispatchService
from services.hr_service import HRService
from services.quote_generator import QuoteGeneratorService

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _post_raw(url: str, raw_bytes: bytes, extra_headers: dict[str, str] | None = None) -> tuple[int, str]:
    headers = {"Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, data=raw_bytes, headers=headers, method="POST")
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
# 1. MQTT Sync: missing task_id must not leak orphaned photos; empty base64 rejected
# ---------------------------------------------------------------------------
def test_mqtt_missing_task_and_empty_base64_no_orphan_photo(
    temp_db: WorkbenchDB, mock_config: AppConfig
):
    client = MqttSyncClient(temp_db, mock_config)
    prefix = client.topic_prefix
    photo_dir = get_data_dir() / "checkins"
    before_files = set(photo_dir.glob("mqtt_task999888_*")) if photo_dir.exists() else set()

    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")
    ok = client.handle_incoming_message(
        f"{prefix}/up/checkin",
        json.dumps({"task_id": 999888, "kind": "checkin", "photo_base64": b64_img}).encode(),
    )
    assert ok is False
    after_files = set(photo_dir.glob("mqtt_task999888_*")) if photo_dir.exists() else set()
    assert after_files == before_files, "Orphaned photo leaked to disk for nonexistent task_id!"

    # Empty base64 payload must not create 0-byte photo files
    ok_empty = client.handle_incoming_message(
        f"{prefix}/up/field_report",
        json.dumps({"site_name": "空照片點", "reporter": "張三", "photo_base64": "data:image/jpeg;base64,"}).encode(),
    )
    assert ok_empty is True
    t_empty = next(t for t in temp_db.list_field_dispatches(10) if t["site_name"] == "空照片點")
    assert t_empty["checkin_photo"] == ""


# ---------------------------------------------------------------------------
# 3. AppConfig: save/load special chars (#, ", ', \, $VAR), NaN/Inf tax, env isolation
# ---------------------------------------------------------------------------
def test_config_save_load_special_chars_and_bounds_and_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for k in ("COMPANY_BIND_CODE", "MQTT_BROKER_HOST", "COMPANY_NAME", "DEFAULT_TAX_RATE", "LLM_TIMEOUT_SECONDS"):
        monkeypatch.delenv(k, raising=False)

    env1 = tmp_path / "env1.env"
    cfg = AppConfig(
        company_name='ACME #1 "Quote" & $PATH Corp',
        company_bind_code='AB#12"34$USER',
        mqtt_broker_host='s6c2e6c2.aka.ap-southeast-1.emqxsl.com',
        default_tax_rate=0.08,
    )
    cfg.save_to_env(env1)

    for k in ("COMPANY_BIND_CODE", "MQTT_BROKER_HOST", "COMPANY_NAME", "DEFAULT_TAX_RATE", "LLM_TIMEOUT_SECONDS", "LLM_MAX_RETRIES", "VIDEO_TIMEOUT_SECONDS"):
        monkeypatch.delenv(k, raising=False)

    loaded = AppConfig.load(env_path=env1)
    assert loaded.company_name == 'ACME #1 "Quote" & $PATH Corp'
    assert loaded.company_bind_code == 'AB#12"34$USER'
    assert loaded.mqtt_broker_host == 's6c2e6c2.aka.ap-southeast-1.emqxsl.com'
    assert loaded.default_tax_rate == 0.08

    # Corrupt/extreme numeric values in .env must be clamped/defaulted safely
    env_bad = tmp_path / "bad.env"
    env_bad.write_text(
        "DEFAULT_TAX_RATE=nan\nLLM_TIMEOUT_SECONDS=-50\nLLM_MAX_RETRIES=-3\nVIDEO_TIMEOUT_SECONDS=0\n",
        encoding="utf-8",
    )
    loaded_bad = AppConfig.load(env_path=env_bad)
    assert loaded_bad.default_tax_rate == 0.05
    assert loaded_bad.llm_timeout_seconds >= 1
    assert loaded_bad.llm_max_retries >= 0
    assert loaded_bad.video_timeout_seconds >= 1


# ---------------------------------------------------------------------------
# 4. WorkbenchDB: concurrent SQLite writes, save_quote NaN/None, >300 leaves count
# ---------------------------------------------------------------------------
def test_db_concurrent_writes_and_nan_quote_and_large_leave_count(tmp_path: Path):
    db = WorkbenchDB(tmp_path / "concurrent.db")

    # 12 threads writing concurrently across multiple tables
    def _worker(idx: int) -> None:
        for j in range(5):
            tid = db.add_field_dispatch(
                {
                    "task_date": "2026-12-25",
                    "site_name": f"Site-{idx}-{j}",
                    "assignee_name": f"Worker-{idx}",
                }
            )
            updated = db.update_field_dispatch(tid, {"status": "進行中"})
            assert updated == 1
            db.add_hr_leave(
                {
                    "emp_id": f"E-{idx}",
                    "emp_name": f"Emp {idx}",
                    "start_date": "2026-12-25",
                    "end_date": "2026-12-25",
                    "days": 1.0,
                }
            )

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(_worker, i) for i in range(12)]
        for f in futs:
            f.result()

    assert len(db.list_field_dispatches(200)) == 60
    assert db.update_field_dispatch(999999, {"status": "進行中"}) == 0
    assert db.get_field_dispatch(999999) is None

    # save_quote with None / NaN / bad strings must not crash or store NULL
    db.save_quote(
        {
            "quote_no": "Q-NAN-001",
            "customer_name": "Test",
            "subtotal": None,
            "discount_total": float("nan"),
            "tax_total": "bad",
            "grand_total": float("inf"),
            "items": [],
        }
    )
    saved = db.list_quotes(5)[0]
    assert saved["subtotal"] == 0.0
    assert saved["discount_total"] == 0.0
    assert saved["tax_total"] == 0.0
    assert saved["grand_total"] == 0.0

    # count_hr_alerts must count accurately even with >300 pending leaves
    with db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO hr_leaves (emp_id, emp_name, leave_type, start_date, end_date, days, reason, status, created_at)
            VALUES (?, ?, '年假', '2026-12-25', '2026-12-25', 1.0, '', '待審批', '2026-12-25T00:00:00')
            """,
            [(f"BULK-{i}", f"Bulk {i}") for i in range(260)],
        )
    _, pending = db.count_hr_alerts()
    assert pending == 320  # 60 from threads + 260 bulk


# ---------------------------------------------------------------------------
# 5. HRService: CSV formula injection, multiline/NUL CSV import,
#    empty month_ym payroll bug, Excel sheet title '[...]' & XML control char crash
# ---------------------------------------------------------------------------
def test_hr_service_csv_injection_multiline_payroll_and_excel_safety(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = HRService(temp_db, mock_llm, mock_config)

    # Employee with CSV formula payload & XML illegal control characters
    temp_db.upsert_hr_employee(
        {
            "emp_id": "EMP-INJ",
            "name": "=CMD|' /C calc'!A0",
            "department": "工程部\x00\x0b\x1f",
            "position": "@SUM(A1:A2)",
            "employment_type": "全職",
            "base_salary": 12000.0,
            "notes": "+1+1",
        }
    )
    temp_db.add_hr_leave(
        {
            "emp_id": "EMP-INJ",
            "emp_name": "=CMD|' /C calc'!A0",
            "leave_type": "事假",
            "start_date": "2025-01-10",
            "end_date": "2025-01-12",
            "days": 3.0,
            "status": "已批准",
        }
    )

    # 1. CSV export must neutralize formula injection payloads
    csv_out = tmp_path / "emps.csv"
    svc.export_employees_csv(csv_out)
    csv_text = csv_out.read_text(encoding="utf-8-sig")
    assert ",=CMD|" not in csv_text
    assert ",@SUM(" not in csv_text

    # 2. CSV import with multiline quoted cell & embedded NUL byte must succeed cleanly
    multiline_csv = tmp_path / "multiline.csv"
    multiline_csv.write_bytes(
        '工號,姓名,部門,月薪,備註\nEMP-ML,王大明,工程部,18000,"第一行\n第二行\x00結尾"\n'.encode("utf-8-sig")
    )
    imported = svc.import_employees_csv(multiline_csv)
    assert imported == 1
    emps = {e["emp_id"]: e for e in temp_db.list_hr_employees()}
    assert "EMP-ML" in emps
    assert "第二行" in emps["EMP-ML"]["notes"]

    # 3. Empty month_ym must NOT match historical 2025 leaves
    rows_empty = svc.calculate_payroll("")
    inj_row_empty = next(r for r in rows_empty if r.emp_id == "EMP-INJ")
    assert inj_row_empty.unpaid_leave_days == 0.0

    # 4. export_payroll_report with '[05]' in month_ym and XML control chars in employee must not crash openpyxl
    rows = svc.calculate_payroll("2026-12")
    xlsx_p, html_p = svc.export_payroll_report("2026-[05]", rows, tmp_path / "payroll_out")
    assert xlsx_p.exists() and html_p.exists()
    wb = openpyxl.load_workbook(xlsx_p)
    assert wb.active is not None
    wb.close()


# ---------------------------------------------------------------------------
# 6. FieldDispatchService: path traversal in kind, missing task_id,
#    malformed remote checkins, XML control chars & remote URL in completion report
# ---------------------------------------------------------------------------
def test_field_dispatch_security_and_edge_cases(
    temp_db: WorkbenchDB, mock_config: AppConfig, tmp_path: Path
):
    svc = FieldDispatchService(temp_db, mock_config)
    img = tmp_path / "photo.png"
    img.write_bytes(_TINY_PNG)

    # 1. Nonexistent task_id must raise ValueError and NOT copy photo
    with pytest.raises(ValueError):
        svc.attach_checkin_photo(999777, img, kind="checkin")

    # 2. Path traversal in kind must stay strictly inside data/checkins/
    tid = temp_db.add_field_dispatch(
        {
            "task_date": "2026-12-25",
            "site_name": "測試工地\x00\x07",
            "service_item": "空調維護\x1f",
            "assignee_name": "技師A",
            "checkin_photo": "https://cdn.example.com/remote.jpg",
            "supervisor_note": "ok\x0b",
        }
    )
    dest = svc.attach_checkin_photo(tid, img, kind="../../evil_escape")
    assert dest.resolve().parent == svc._photo_storage_dir().resolve()
    assert dest.exists()

    # 3. review_task updates local SQLite cleanly
    ok, msg = svc.review_task(tid, approved=True, note="ok")
    assert ok is True and "已驗收通過" in msg

    # 4. export_completion_report with XML control chars + remote https:// photo URL must not crash
    xlsx_p, html_p = svc.export_completion_report(tmp_path / "dispatch_out")
    assert xlsx_p.exists() and html_p.exists()


# ---------------------------------------------------------------------------
# 7. QuoteGeneratorService: bare comma in DOCX price/cost, inf/nan qty,
#    multi-currency cost_price conversion, tax_rate=0 in Excel, NUL in CSV, reserved proposal name
# ---------------------------------------------------------------------------
def test_quote_generator_edge_cases_and_crashes(
    temp_db: WorkbenchDB, mock_llm: LLMAdapter, mock_config: AppConfig, tmp_path: Path
):
    svc = QuoteGeneratorService(temp_db, mock_llm, mock_config)

    # 1. DOCX price table containing bare comma "," in price/cost cells must NOT crash with ValueError
    docx_p = tmp_path / "comma_price.docx"
    doc = Document()
    tbl = doc.add_table(rows=3, cols=4)
    for i, h in enumerate(["品名/規格", "單位", "單價（拿貨價）", "市場價 (HKD)"]):
        tbl.rows[0].cells[i].text = h
    tbl.rows[1].cells[0].text = "故障列 Model: BAD-1"
    tbl.rows[1].cells[1].text = "台"
    tbl.rows[1].cells[2].text = ","
    tbl.rows[1].cells[3].text = ",,,"
    tbl.rows[2].cells[0].text = "正常產品 Model: OK-1"
    tbl.rows[2].cells[1].text = "台"
    tbl.rows[2].cells[2].text = "N/A, TBD"
    tbl.rows[2].cells[3].text = "HKD 1,250.50"
    doc.save(str(docx_p))

    preview = svc.preview_products_docx(docx_p)
    assert len(preview["products"]) == 1
    assert preview["products"][0]["sku"] == "OK-1"
    assert preview["products"][0]["unit_price"] == 1250.50

    # 2. Excel import with tax_rate = 0 (tax-exempt) must preserve 0.0 instead of overwriting with default 0.05
    xlsx_p = tmp_path / "tax_zero.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["sku", "品名", "單價", "tax_rate", "max_discount"])
    ws.append(["ZERO-1", "免稅服務", 500, 0, 0])
    wb.save(str(xlsx_p))
    assert svc.import_products_excel(xlsx_p) == 1
    p_zero = temp_db.get_product("ZERO-1")
    assert p_zero is not None
    assert p_zero["tax_rate"] == 0.0
    assert p_zero["max_discount"] == 0.0

    # 3. calculate_quote with inf / nan qty must NOT crash with OverflowError
    draft_inf = svc.calculate_quote(
        "測試客戶",
        [
            {"sku_or_name": "ZERO-1", "qty": float("inf")},
            {"sku_or_name": "ZERO-1", "qty": float("nan")},
        ],
    )
    assert draft_inf.grand_total == 0.0
    assert len(draft_inf.warnings) >= 2

    # 4. Multi-currency cost_price conversion: 1000 HKD (cost 800 HKD) quoted in USD must NOT false-alarm below cost
    temp_db.upsert_products(
        [
            {
                "sku": "FX-001",
                "name": "跨幣別產品",
                "unit_price": 1000.0,
                "cost_price": 800.0,
                "currency": "HKD",
                "tax_rate": 0.0,
            }
        ]
    )
    mock_config.default_currency = "USD"
    draft_fx = svc.calculate_quote(
        "海外客戶",
        [{"sku_or_name": "FX-001", "qty": 1, "discount_rate": 0.0}],
        auto_convert_currency=True,
    )
    assert not any("低於成本底線" in w for w in draft_fx.warnings), f"False below-cost warning: {draft_fx.warnings}"

    # 5. CSV with embedded NUL byte must not crash import_products_csv
    nul_csv = tmp_path / "nul_products.csv"
    nul_csv.write_bytes(b"sku,name,unit_price\nNUL-1,Clean\x00Item,100\n")
    assert svc.import_products_csv(nul_csv) == 1

    # 6. generate_client_proposal with Windows reserved customer name ("CON") must sanitize filename safely
    draft_con = svc.calculate_quote("CON", [{"sku_or_name": "ZERO-1", "qty": 1}])
    p_docx, p_html = svc.generate_client_proposal(draft_con, output_dir=tmp_path / "prop_out")
    assert p_docx.exists() and p_html.exists()
    assert not p_docx.stem.upper().startswith("CON.")


# ---------------------------------------------------------------------------
# 8. File Parsers: directory passed to convert_legacy_doc_to_docx & NUL-byte CSV
# ---------------------------------------------------------------------------
def test_file_parsers_directory_and_nul_csv(tmp_path: Path):
    fake_dir = tmp_path / "dir.doc"
    fake_dir.mkdir()
    assert convert_legacy_doc_to_docx(fake_dir, tmp_path / "out") is None

    nul_csv = tmp_path / "has_nul.csv"
    nul_csv.write_bytes("欄位1,欄位2\n值A\x00,值B\n".encode("utf-8"))
    parsed = parse_document(nul_csv)
    assert "值A" in parsed.text and "值B" in parsed.text
