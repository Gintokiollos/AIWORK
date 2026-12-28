"""Unit tests for MqttSyncClient (incoming check-in photos, field reports, leaves, and malformed payloads)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.mqtt_sync import MqttSyncClient
from services.field_dispatch import FieldDispatchService

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def test_mqtt_incoming_checkin_report_leave_and_bad_payloads(
    temp_db: WorkbenchDB, mock_config: AppConfig
):
    dispatch_svc = FieldDispatchService(temp_db, mock_config)
    dispatch_svc.load_sample_data()
    tid = int(temp_db.list_field_dispatches()[-1]["task_id"])

    called = {"n": 0}
    client = MqttSyncClient(
        temp_db,
        mock_config,
        on_data_changed=lambda: called.__setitem__("n", called["n"] + 1),
    )
    prefix = client.topic_prefix

    # Malformed / non-dict / invalid task_id must be rejected safely
    assert client.handle_incoming_message(f"{prefix}/up/checkin", b"not-json") is False
    assert client.handle_incoming_message(f"{prefix}/up/checkin", b"[1,2]") is False
    assert client.handle_incoming_message(f"{prefix}/up/checkin", json.dumps({"task_id": 99999}).encode()) is False

    # Valid photo check-in over MQTT
    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")
    ok = client.handle_incoming_message(
        f"{prefix}/up/checkin",
        json.dumps({"task_id": tid, "kind": "checkin", "photo_base64": b64_img, "ext": ".png", "note": "4G打卡"}).encode(),
    )
    assert ok is True
    updated = temp_db.get_field_dispatch(tid)
    assert updated is not None and updated["status"] == "進行中"
    assert updated["checkin_photo"] and Path(updated["checkin_photo"]).exists()

    # Valid engineering field report over MQTT
    ok_rep = client.handle_incoming_message(
        f"{prefix}/up/field_report",
        json.dumps({"site_name": "澳門科學館機房", "reporter": "林工", "description": "冰水機異常", "photo_base64": b64_img}).encode(),
    )
    assert ok_rep is True
    assert any(t["site_name"] == "澳門科學館機房" for t in temp_db.list_field_dispatches(20))

    # Valid leave submission over MQTT + invalid negative days rejected
    assert client.handle_incoming_message(
        f"{prefix}/up/leave",
        json.dumps({"emp_name": "陳志明", "days": -2}).encode(),
    ) is False
    ok_lv = client.handle_incoming_message(
        f"{prefix}/up/leave",
        json.dumps({"emp_id": "EMP-001", "emp_name": "陳志明", "leave_type": "年假", "days": 1.5}).encode(),
    )
    assert ok_lv is True
    assert any(lv["emp_name"] == "陳志明" and lv["status"] == "待審批" for lv in temp_db.list_hr_leaves(20))
    assert called["n"] == 3


def test_mqtt_config_roundtrip_encrypts_password(tmp_path: Path):
    env_p = tmp_path / ".env"
    cfg = AppConfig(
        mqtt_broker_host="example.emqxsl.com",
        mqtt_broker_port=8883,
        mqtt_ws_port=8084,
        mqtt_username="triomate",
        mqtt_password="secret_pw_123",
    )
    cfg.save_to_env(env_p)
    raw = env_p.read_text(encoding="utf-8")
    assert "secret_pw_123" not in raw  # DPAPI encrypted on Windows
    loaded = AppConfig.load(env_path=env_p)
    assert loaded.mqtt_broker_host == "example.emqxsl.com"
    assert loaded.mqtt_broker_port == 8883
    assert loaded.mqtt_ws_port == 8084
    assert loaded.mqtt_username == "triomate"
    assert loaded.mqtt_password == "secret_pw_123"


def test_mqtt_and_service_multi_photo_checkout_append_and_report(tmp_path: Path):
    from services.field_dispatch import FieldDispatchService, parse_photo_paths

    db = WorkbenchDB(tmp_path / "multi_photo.db")
    cfg = AppConfig(company_name="澳門清潔公司", company_bind_code="CLN99")
    svc = FieldDispatchService(db, cfg)
    tid = db.add_field_dispatch({
        "task_date": "2026-12-28",
        "time_slot": "09:00-12:00",
        "site_name": "皇朝廣場大堂",
        "service_item": "深層清潔",
        "assignee_name": "陳大文",
        "status": "進行中",
    })

    # 1. PC multi-select batch upload (2 photos)
    p1 = tmp_path / "c1.png"
    p2 = tmp_path / "c2.png"
    p1.write_bytes(_TINY_PNG)
    p2.write_bytes(_TINY_PNG)
    saved = svc.attach_checkin_photos(tid, [p1, p2], kind="checkout")
    assert len(saved) == 2

    # 2. Mobile MQTT uploads a 3rd photo sequentially -> must append, not overwrite
    cli = MqttSyncClient(db, cfg)
    ok = cli.handle_incoming_message(
        "aiwork/CLN99/up/checkin",
        json.dumps({
            "task_id": tid,
            "kind": "checkout",
            "photo_base64": "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode(),
            "ext": ".png",
        }).encode("utf-8"),
    )
    assert ok is True

    # 3. Mobile MQTT uploads a 4th & 5th photo via photos_base64 array
    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode()
    ok2 = cli.handle_incoming_message(
        "aiwork/CLN99/up/checkin",
        json.dumps({
            "task_id": tid,
            "kind": "checkout",
            "photos_base64": [b64_img, b64_img],
            "ext": ".png",
        }).encode("utf-8"),
    )
    assert ok2 is True

    task = db.get_field_dispatch(tid)
    assert task is not None
    all_out = parse_photo_paths(task["checkout_photo"])
    assert len(all_out) == 5
    assert all(Path(p).exists() for p in all_out)

    # 4. Completion HTML report must embed all 5 checkout photos
    _xlsx, html_p = svc.export_completion_report(tmp_path / "out")
    html_txt = html_p.read_text(encoding="utf-8")
    assert html_txt.count("<img ") == 5


def test_mqtt_oversized_photo_rejected_and_field_report_multi_photo(tmp_path: Path):
    from services.field_dispatch import parse_photo_paths

    db = WorkbenchDB(tmp_path / "cap_report.db")
    cfg = AppConfig(company_name="澳門工程", company_bind_code="ENG01", mqtt_broker_host="b1.emqxsl.com")
    cli = MqttSyncClient(db, cfg)

    # Oversized base64 (>3MB chars) must be rejected without writing a file
    huge = "A" * (MqttSyncClient.MAX_PHOTO_B64_CHARS + 10)
    assert cli._save_base64_photo(huge, "huge_test", ".jpg") == ""

    # Single /up/field_report with 3 photos creates ONE dispatch row with 3 photos
    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode()
    ok = cli.handle_incoming_message(
        "aiwork/ENG01/up/field_report",
        json.dumps({
            "site_name": "氹仔工地 B 區",
            "reporter": "陳工",
            "description": "配電箱驗收",
            "photos_base64": [b64_img, b64_img, b64_img],
        }).encode("utf-8"),
    )
    assert ok is True
    rows = db.list_field_dispatches()
    assert len(rows) == 1
    assert len(parse_photo_paths(rows[0]["checkin_photo"])) == 3

    # needs_reconnect detects bind_code or broker change when connected
    cli._connected = True
    cli._subscribed_prefix = cli.topic_prefix
    cli._connected_host = cli.effective_host
    assert cli.needs_reconnect() is False
    cfg.company_bind_code = "ENG02"
    assert cli.needs_reconnect() is True


def test_field_dispatch_view_multi_photo_gallery_dialog(tmp_path: Path):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from services.field_dispatch import FieldDispatchService
    from ui.views.field_dispatch_view import FieldDispatchView, _PhotoGalleryDialog

    app = QApplication.instance() or QApplication([])
    db = WorkbenchDB(tmp_path / "ui_gallery.db")
    cfg = AppConfig(company_name="測試清潔", company_bind_code="CLN10", update_repo="Alice/MyAIWORK")
    svc = FieldDispatchService(db, cfg)
    tid = db.add_field_dispatch({
        "task_date": "2026-12-28",
        "time_slot": "09:00-12:00",
        "site_name": "星皓廣場",
        "service_item": "深層清潔",
        "assignee_name": "王師傅",
        "status": "進行中",
    })
    p1 = tmp_path / "g1.png"
    p2 = tmp_path / "g2.png"
    p3 = tmp_path / "g3.png"
    for p in (p1, p2, p3):
        p.write_bytes(_TINY_PNG)
    svc.attach_checkin_photos(tid, [p1, p2, p3], kind="checkout")

    view = FieldDispatchView(svc)
    try:
        view.on_refresh()
        view.table.selectRow(0)
        view._on_row_selected(0)
        assert "共 3 張" in view.lbl_out_title.text()
        assert len(view.img_checkout._photo_paths) == 3

        dlg = _PhotoGalleryDialog(view.img_checkout._photo_paths, "完工驗收照", parent=view)
        assert "第 3 / 3 張" in dlg._lbl_info.text()
        dlg._prev()
        assert "第 2 / 3 張" in dlg._lbl_info.text()
        dlg._next()
        assert "第 3 / 3 張" in dlg._lbl_info.text()
        dlg.close()

        # Dynamic mobile URL must follow cfg.update_repo (short #c= when zero-config, #q= when private broker)
        view._on_copy_mqtt_mobile_url()
        assert QApplication.clipboard().text() == "https://alice.github.io/MyAIWORK/mobile.html#c=CLN10"
        cfg.mqtt_broker_host = "broker.example.com"
        view._on_copy_mqtt_mobile_url()
        assert QApplication.clipboard().text().startswith("https://alice.github.io/MyAIWORK/mobile.html#q=")
    finally:
        view.stop_mqtt_sync()
        view.close()
        app.processEvents()


def test_qr_code_generation_and_no_mqtt_fields_in_mobile_html():
    from core.mqtt_sync import build_mobile_bind_url, make_bind_qr_png

    cfg = AppConfig(company_name="澳門清潔", company_bind_code="CLEAN88", update_repo="Gintokiollos/AIWORK")
    url = build_mobile_bind_url(cfg)
    assert url == "https://gintokiollos.github.io/AIWORK/mobile.html#c=CLEAN88"
    png_bytes = make_bind_qr_png(url)
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png_bytes) > 200

    html_src = (Path(__file__).resolve().parent.parent / "docs" / "mobile.html").read_text(encoding="utf-8")
    for forbidden in ("mqttHost", "mqttPort", "mqttUser", "mqttPass", "WSS Port", "MQTT 密碼"):
        assert forbidden not in html_src, f"Mobile HTML should not expose {forbidden} to cleaners"
    assert "IDLE_REAUTH_MS" in html_src and "touchMobileActivity" in html_src


def test_sliding_session_persistence_and_idle_expiry(tmp_path: Path):
    from datetime import datetime, timedelta

    env_p = tmp_path / ".env"
    t0 = datetime(2026, 12, 1, 10, 0, 0)
    cfg = AppConfig(company_bind_code="KEEP99", mobile_sync_enabled=True)
    cfg.touch_activity(save=True, env_path=env_p, now=t0)

    loaded = AppConfig.load(env_path=env_p)
    assert loaded.mobile_sync_enabled is True
    assert loaded.last_active_at == t0.isoformat(timespec="seconds")

    # Continuous usage within 30 days -> NOT expired
    assert loaded.is_idle_expired(max_idle_days=30, now=t0 + timedelta(days=29, hours=23)) is False
    # Slide forward on day 20 -> still valid on day 45
    loaded.touch_activity(save=True, env_path=env_p, now=t0 + timedelta(days=20))
    assert loaded.is_idle_expired(max_idle_days=30, now=t0 + timedelta(days=45)) is False
    # Untouched for > 30 days -> requires re-verification
    assert loaded.is_idle_expired(max_idle_days=30, now=t0 + timedelta(days=51)) is True
