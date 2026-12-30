"""Tests for company_bind_code uniqueness / duplicate-company blocking over MQTT."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication, QMessageBox

from types import SimpleNamespace

from core.config import AppConfig
from core.mqtt_sync import (
    MqttSyncClient,
    build_mobile_profile_payload,
    generate_unique_bind_code,
    is_bind_code_claimed_by_other,
)
from ui.widgets.settings_dialog import SettingsDialog


def test_company_instance_id_persists_in_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COMPANY_INSTANCE_ID", raising=False)
    monkeypatch.delenv("COMPANY_BIND_CODE", raising=False)
    env_p = tmp_path / ".env"

    cfg = AppConfig(company_bind_code="CLEAN99")
    owner_id = cfg.ensure_company_instance_id()
    assert len(owner_id) == 16
    cfg.save_to_env(env_p)

    monkeypatch.delenv("COMPANY_INSTANCE_ID", raising=False)
    reloaded = AppConfig.load(env_path=env_p)
    assert reloaded.company_instance_id == owner_id
    assert reloaded.company_bind_code == "CLEAN99"


def test_generate_unique_bind_code_and_profile_owner_id() -> None:
    codes = {generate_unique_bind_code("CO") for _ in range(20)}
    assert len(codes) == 20
    for c in codes:
        assert len(c) == 8
        assert c.startswith("CO")
        assert c.isalnum() and c == c.upper()

    cfg = AppConfig(company_name="三三德久有限公司", company_bind_code="TRIO88")
    payload = build_mobile_profile_payload(cfg)
    assert payload["owner_id"] == cfg.company_instance_id
    assert len(payload["owner_id"]) == 16


def test_is_bind_code_claimed_by_other_all_cases() -> None:
    my_id = "aaaa1111bbbb2222"
    other_id = "cccc3333dddd4444"

    # Own company -> NOT a conflict
    own_payload = json.dumps({"owner_id": my_id, "company_name": "本公司"}).encode("utf-8")
    assert is_bind_code_claimed_by_other(own_payload, my_id) == (False, "")

    # Another company -> CONFLICT
    other_payload = json.dumps({"owner_id": other_id, "company_name": "友商工程有限公司"}).encode("utf-8")
    assert is_bind_code_claimed_by_other(other_payload, my_id) == (True, "友商工程有限公司")

    # Legacy retained profile without owner_id:
    # - Different company name -> CONFLICT
    legacy_payload = json.dumps({"company_name": "舊版清潔公司", "ok": True}).encode("utf-8")
    assert is_bind_code_claimed_by_other(legacy_payload, my_id, "本公司") == (True, "舊版清潔公司")
    # - Same company name upgrading from v1.0.26 -> ALLOWED (seamless reclaim)
    assert is_bind_code_claimed_by_other(legacy_payload, my_id, "舊版清潔公司") == (False, "")

    # Empty / cleared retained payload -> Available
    assert is_bind_code_claimed_by_other(b"", my_id) == (False, "")
    assert is_bind_code_claimed_by_other(b"not-json", my_id) == (False, "")


def test_mqtt_sync_start_blocks_duplicate_bind_code_without_publishing(monkeypatch: pytest.MonkeyPatch) -> None:
    published: list[tuple[str, bytes]] = []
    disconnected = {"called": False}

    class FakePahoClient:
        def __init__(self) -> None:
            self.on_connect = None
            self.on_subscribe = None
            self.on_disconnect = None
            self.on_message = None

        def connect(self, _host, _port, keepalive=45):
            pass

        def loop_start(self):
            if self.on_connect:
                self.on_connect(self, None, None, "Success")

        def subscribe(self, topics):
            if self.on_subscribe:
                self.on_subscribe(self, None, 1, [1])
            # Broker delivers another company's retained owner claim
            for t, _qos in topics:
                if t.endswith("/owner") and self.on_message:
                    payload = json.dumps({"owner_id": "other-company-9999", "company_name": "競品清潔公司"}).encode("utf-8")
                    self.on_message(self, None, SimpleNamespace(topic=t, payload=payload))

        def unsubscribe(self, _topics):
            pass

        def publish(self, topic, payload, qos=1, retain=False):
            published.append((topic, payload))

        def loop_stop(self):
            pass

        def disconnect(self):
            disconnected["called"] = True

    cfg = AppConfig(company_name="三三德久有限公司", company_bind_code="CLEAN88", company_instance_id="my-company-1111")
    sync = MqttSyncClient(db=None, config=cfg)
    monkeypatch.setattr(sync, "_create_paho_client", lambda *_a, **_kw: FakePahoClient())

    ok, msg = sync.start(timeout_seconds=3.0, check_duplicate=True)
    assert ok is False
    assert "競品清潔公司" in msg
    assert disconnected["called"] is True
    assert published == []  # MUST NOT overwrite the other company's channel!


def test_settings_dialog_bind_code_generator_and_conflict_blocks_save(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = QApplication.instance() or QApplication([])
    cfg = AppConfig(ai_mode="mock", company_bind_code="AIWORK88")
    dlg = SettingsDialog(cfg)

    # Clicking random generator fills a new 8-char code
    dlg._on_generate_bind_code()
    gen_code = dlg.bind_code_edit.text().strip()
    assert len(gen_code) == 8 and gen_code != "AIWORK88"

    # Conflict check result must warn user and MUST NOT accept/save dialog
    warned = {"called": False}
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a, **_kw: warned.update(called=True))
    saved = {"called": False}
    monkeypatch.setattr(dlg, "_commit_save", lambda: saved.update(called=True))

    dlg._on_bind_code_checked(
        "TAKEN88",
        (False, "綁定碼「TAKEN88」已被其他公司佔用", True),
        save_after=True,
    )
    assert warned["called"] is True
    assert saved["called"] is False
    assert "已被其他公司佔用" in dlg.bind_code_status_lbl.text()

    dlg.close()
    app.processEvents()
