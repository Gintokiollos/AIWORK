"""End-to-end tests for the embedded LAN (Same Wi-Fi) Mobile Web App & API Server."""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path

from core.config import AppConfig
from core.db import WorkbenchDB
from core.lan_mobile_server import LanMobileServer
from services.field_dispatch import FieldDispatchService


# Minimal 1x1 PNG bytes
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _get(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read()


def _post_json(url: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def test_lan_mobile_server_pwa_photo_checkin_and_leave(
    temp_db: WorkbenchDB, mock_config: AppConfig, tmp_path: Path
):
    dispatch_svc = FieldDispatchService(temp_db, mock_config)
    dispatch_svc.load_sample_data()
    tasks = temp_db.list_field_dispatches()
    tid = int(tasks[-1]["task_id"])

    srv = LanMobileServer(temp_db, mock_config, host="127.0.0.1", port=0)
    srv.start()
    try:
        base = srv.local_url

        # 1. Mobile PWA HTML & manifest
        code, html_bytes = _get(f"{base}/")
        assert code == 200
        assert "綁定您的公司" in html_bytes.decode("utf-8")

        # 1b. Wrong bind code rejected with 403; right bind code returns industry-adaptive layout
        mock_config.company_bind_code = "CLEAN88"
        mock_config.industry_profile = "cleaning"
        try:
            _post_json(f"{base}/api/v1/bind", {"code": "WRONGCODE"})
            assert False, "Expected 403 for wrong bind code"
        except urllib.error.HTTPError as e:
            assert e.code == 403

        b_code, bind_clean = _post_json(f"{base}/api/v1/bind", {"code": "clean88"})
        assert b_code == 200 and bind_clean["ok"] is True
        assert bind_clean["industry_profile"] == "cleaning"
        assert bind_clean["theme"]["tabs"] == ["dispatch", "leave"]

        # Switch company template to engineering -> mobile layout adapts automatically
        mock_config.industry_profile = "engineering"
        b_code2, bind_eng = _post_json(f"{base}/api/v1/bind", {"code": "CLEAN88"})
        assert b_code2 == 200
        assert bind_eng["theme"]["tabs"] == ["inspect", "certs", "leave"]

        # Engineering mobile field report with photo
        b64_ins = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")
        r_code, ins_resp = _post_json(
            f"{base}/api/v1/field_report",
            {"site_name": "政府大樓機房", "reporter": "陳工", "description": "冷氣滴水", "photo_base64": b64_ins},
        )
        assert r_code == 200 and ins_resp["ok"] is True

        code, mf_bytes = _get(f"{base}/manifest.json")
        assert code == 200
        assert json.loads(mf_bytes)["display"] == "standalone"

        # 2. Health & dispatches list
        code, health_b = _get(f"{base}/api/v1/health")
        assert code == 200 and json.loads(health_b)["status"] == "ok"

        code, disp_b = _get(f"{base}/api/v1/dispatches")
        assert code == 200 and len(json.loads(disp_b)["tasks"]) == 4

        # 3. Mobile photo check-in upload -> saved to disk & DB updated
        b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii")
        code, chk_resp = _post_json(
            f"{base}/api/v1/checkin",
            {"task_id": tid, "kind": "checkin", "photo_base64": b64_img, "ext": ".png", "note": "手機現場打卡"},
        )
        assert code == 200 and chk_resp["ok"] is True

        updated = next(t for t in temp_db.list_field_dispatches() if t["task_id"] == tid)
        assert updated["status"] == "進行中"
        assert updated["checkin_photo"] and Path(updated["checkin_photo"]).exists()

        # Verify uploaded photo is served back via /photos/<name>
        photo_name = Path(updated["checkin_photo"]).name
        p_code, p_bytes = _get(f"{base}/photos/{photo_name}")
        assert p_code == 200 and p_bytes == _TINY_PNG

        # 4. Mobile leave submission -> written into hr_leaves as 待審批
        code, lv_resp = _post_json(
            f"{base}/api/v1/leaves",
            {
                "emp_id": "EMP-001",
                "emp_name": "陳志明",
                "leave_type": "年假",
                "start_date": "2026-12-28",
                "end_date": "2026-12-29",
                "days": 2.0,
                "reason": "手機端提交年假",
            },
        )
        assert code == 200 and lv_resp["ok"] is True

        code, leaves_b = _get(f"{base}/api/v1/leaves")
        leaves = json.loads(leaves_b)["leaves"]
        assert any(lv["emp_name"] == "陳志明" and lv["status"] == "待審批" for lv in leaves)
    finally:
        srv.stop()
        assert srv.is_running is False
