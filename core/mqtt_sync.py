"""Cross-network 4G/5G MQTT Sync Client for AIWORK (EMQX Cloud Serverless / HiveMQ / Mosquitto).

Uses TLS on port 8883 from the PC desktop app, paired with MQTT over WebSockets (WSS port 8084)
in the mobile PWA so field staff can check in with photos, submit site inspection reports, and
request leave over 4G/5G without any company server or domain name.

Topic layout (isolated by uppercase company_bind_code):
- aiwork/{CODE}/profile       (Retained, PC -> Phone)  company profile, industry theme, tabs, employees
- aiwork/{CODE}/dispatches    (Retained, PC -> Phone)  today's field dispatch list
- aiwork/{CODE}/certs         (Retained, PC -> Phone)  60-day cert expiry alerts
- aiwork/{CODE}/leaves_status (Retained, PC -> Phone)  recent leave approval statuses
- aiwork/{CODE}/up/checkin    (Phone -> PC)            check-in / check-out + compressed JPEG base64
- aiwork/{CODE}/up/field_report (Phone -> PC)          engineering site inspection report + photo
- aiwork/{CODE}/up/leave      (Phone -> PC)            employee leave submission
"""

from __future__ import annotations

import base64
import io
import json
import math
import os
import secrets
import ssl
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from core.config import AppConfig, INDUSTRY_PROFILES
from core.db import WorkbenchDB
from core.paths import get_data_dir
from core.version import DEFAULT_UPDATE_REPO

DEFAULT_MQTT_HOST = "s6c2e6c2.aka.ap-southeast-1.emqxsl.com"
DEFAULT_MQTT_PORT = 8883
DEFAULT_MQTT_WS_PORT = 8084
DEFAULT_MQTT_USERNAME = "triomate"
DEFAULT_MQTT_PASSWORD = "momo123456"

# Backward-compatible aliases
DEFAULT_PUBLIC_MQTT_HOST = DEFAULT_MQTT_HOST
DEFAULT_PUBLIC_MQTT_PORT = DEFAULT_MQTT_PORT
DEFAULT_PUBLIC_MQTT_WS_PORT = DEFAULT_MQTT_WS_PORT

MOBILE_THEME_BY_PROFILE: dict[str, dict[str, Any]] = {
    "cleaning": {
        "brand_color": "#0F766E",
        "accent_color": "#0D9488",
        "subtitle": "清潔外勤 · 拍照打卡與排班",
        "dispatch_title": "今日清潔派班",
        "tabs": ["dispatch", "leave"],
    },
    "engineering": {
        "brand_color": "#0F2A4A",
        "accent_color": "#2563EB",
        "subtitle": "工程機電 · 現場回報與證照管理",
        "dispatch_title": "工地派工與現場打卡",
        "tabs": ["inspect", "certs", "leave"],
    },
    "property": {
        "brand_color": "#1E3A8A",
        "accent_color": "#4F46E5",
        "subtitle": "物業設施 · 巡查派班與驗收",
        "dispatch_title": "物業外勤派班",
        "tabs": ["dispatch", "inspect", "certs", "leave"],
    },
    "general": {
        "brand_color": "#1E293B",
        "accent_color": "#2563EB",
        "subtitle": "企業行政 · 員工請假與公告",
        "dispatch_title": "外勤任務",
        "tabs": ["leave", "certs"],
    },
    "full": {
        "brand_color": "#0F2A4A",
        "accent_color": "#2563EB",
        "subtitle": "全功能企業手機工作台",
        "dispatch_title": "外勤派班與打卡",
        "tabs": ["dispatch", "inspect", "certs", "leave"],
    },
}


def build_mobile_profile_payload(config: AppConfig) -> dict[str, Any]:
    """Return adaptive mobile UI layout, theme, and visible tabs for the company's industry profile."""
    prof = (config.industry_profile or "full").strip().lower()
    enabled = sorted(config.get_enabled_module_keys())
    if prof == "custom":
        tabs: list[str] = []
        if "dispatch" in enabled:
            tabs.append("dispatch")
        if "image" in enabled:
            tabs.append("inspect")
        if "hr" in enabled:
            tabs.extend(["certs", "leave"])
        if not tabs:
            tabs = ["leave"]
        theme = {
            "brand_color": "#0F2A4A",
            "accent_color": "#2563EB",
            "subtitle": "企業自訂手機工作台",
            "dispatch_title": "外勤派班與打卡",
            "tabs": tabs,
        }
    else:
        theme = MOBILE_THEME_BY_PROFILE.get(prof, MOBILE_THEME_BY_PROFILE["full"])

    prof_label = INDUSTRY_PROFILES.get(prof, INDUSTRY_PROFILES["full"])[0].split("（")[0]
    return {
        "ok": True,
        "owner_id": config.ensure_company_instance_id(),
        "company_name": config.company_name,
        "industry_profile": prof,
        "industry_label": prof_label,
        "enabled_modules": enabled,
        "theme": theme,
    }


_BIND_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def generate_unique_bind_code(prefix: str = "CO") -> str:
    """Generate an unambiguous 8-char uppercase company bind code (e.g. CO7K9M2P)."""
    clean_prefix = "".join(ch for ch in (prefix or "CO").upper() if ch.isalnum())[:3] or "CO"
    rand_len = max(5, 8 - len(clean_prefix))
    return clean_prefix + "".join(secrets.choice(_BIND_CODE_ALPHABET) for _ in range(rand_len))


def is_bind_code_claimed_by_other(
    payload_bytes: bytes,
    my_owner_id: str,
    my_company_name: str = "",
) -> tuple[bool, str]:
    """Check whether a retained MQTT owner/profile payload belongs to a different company.

    Returns (is_conflict, other_company_name).
    """
    if not payload_bytes:
        return False, ""
    try:
        data = json.loads(payload_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            return False, ""
    except Exception:
        return False, ""

    remote_owner = str(data.get("owner_id") or "").strip()
    remote_company = str(data.get("company_name") or "").strip()
    my_id = (my_owner_id or "").strip()
    my_comp = (my_company_name or "").strip()

    if remote_owner:
        if my_id and remote_owner == my_id:
            return False, ""
        return True, remote_company or "其他公司"

    # Legacy retained profile published before owner_id existed: allow seamless upgrade for same company name
    if remote_company:
        if my_comp and remote_company == my_comp:
            return False, ""
        return True, remote_company
    return False, ""


def check_bind_code_availability(
    code: str,
    config: AppConfig,
    timeout_seconds: float = 3.5,
    listen_seconds: float = 1.2,
) -> tuple[bool, str, bool]:
    """Probe the MQTT broker to check if another company already owns `code`.

    Returns (available, message, verified_online).
    """
    norm = _normalize_bind_code(code)
    my_owner_id = config.ensure_company_instance_id()
    probe_cfg = AppConfig(
        company_bind_code=norm,
        company_instance_id=my_owner_id,
        company_name=config.company_name,
        mqtt_broker_host=config.mqtt_broker_host,
        mqtt_broker_port=config.mqtt_broker_port,
        mqtt_ws_port=config.mqtt_ws_port,
        mqtt_username=config.mqtt_username,
        mqtt_password=config.mqtt_password,
    )
    helper = MqttSyncClient(db=None, config=probe_cfg)
    prefix = compute_topic_prefix(norm)
    host = helper.effective_host
    port = helper.effective_port

    try:
        client = helper._create_paho_client("aiwork-codecheck")
        connected = threading.Event()
        subbed = threading.Event()
        conflict_evt = threading.Event()
        state: dict[str, Any] = {"conn_ok": False, "conflict_name": ""}

        def _on_connect(cl, _ud, _flags, reason_code, _props=None):
            if getattr(reason_code, "is_failure", False) or str(reason_code) not in ("Success", "0"):
                state["conn_ok"] = False
                connected.set()
                return
            state["conn_ok"] = True
            cl.subscribe([(f"{prefix}/owner", 1), (f"{prefix}/profile", 1)])
            connected.set()

        def _on_subscribe(_cl, _ud, _mid, _reason_codes, _props=None):
            subbed.set()

        def _on_message(_cl, _ud, msg):
            is_other, other_name = is_bind_code_claimed_by_other(
                msg.payload, my_owner_id, config.company_name
            )
            if is_other:
                state["conflict_name"] = other_name
                conflict_evt.set()

        client.on_connect = _on_connect
        client.on_subscribe = _on_subscribe
        client.on_message = _on_message
        client.connect(host, port, keepalive=15)
        client.loop_start()
        try:
            if not connected.wait(timeout_seconds) or not state["conn_ok"]:
                return True, "目前無法連線至雲端伺服器檢查重複碼，啟動手機同步時將自動複核。", False
            subbed.wait(1.5)
            conflict_evt.wait(listen_seconds)
        finally:
            try:
                client.loop_stop()
            except Exception:
                pass
            try:
                client.disconnect()
            except Exception:
                pass

        if state["conflict_name"]:
            return (
                False,
                f"綁定碼「{norm}」已被其他公司（{state['conflict_name']}）佔用，不可重複使用！請更換其他綁定碼或點擊「隨機產生」。",
                True,
            )
        return True, f"綁定碼「{norm}」可使用（尚無其他公司佔用）。", True
    except Exception:
        return True, "目前無法連線至雲端伺服器檢查重複碼，啟動手機同步時將自動複核。", False


def normalize_bind_code(code: str) -> str:
    clean = (code or "").strip().upper()
    clean = "".join(ch for ch in clean if ch.isalnum() or ch in ("-", "_"))
    return clean or "AIWORK88"


_normalize_bind_code = normalize_bind_code


def _fnv1a_32_hex(text: str) -> str:
    """Deterministic 32-bit FNV-1a hex digest (identical in Python and browser JS)."""
    h = 0x811C9DC5
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return f"{h:08x}"


def compute_topic_prefix(bind_code: str) -> str:
    code = _normalize_bind_code(bind_code)
    tag = _fnv1a_32_hex(f"aiwork-v2:{code}")
    return f"aiwork/v2/{code}-{tag}"


def build_mobile_bind_url(config: AppConfig) -> str:
    """Build employee one-scan QR / direct bind URL without exposing technical MQTT fields."""
    repo = (config.update_repo or DEFAULT_UPDATE_REPO).strip().strip("/")
    if "/" in repo:
        owner, repo_name = repo.split("/", 1)
        base_url = f"https://{owner.lower()}.github.io/{repo_name}/mobile.html"
    else:
        base_url = "https://gintokiollos.github.io/AIWORK/mobile.html"

    code = _normalize_bind_code(config.company_bind_code)
    host = (config.mqtt_broker_host or "").strip()
    if not host or host == DEFAULT_PUBLIC_MQTT_HOST:
        return f"{base_url}#c={code}"

    # Private broker configured in .env: pack into opaque base64url token so workers never see credentials
    payload = {
        "c": code,
        "b": host,
        "p": int(config.mqtt_ws_port or DEFAULT_PUBLIC_MQTT_WS_PORT),
        "u": (config.mqtt_username or "").strip(),
        "w": (config.mqtt_password or "").strip(),
    }
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    token = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    return f"{base_url}#q={token}"


def make_bind_qr_png(url: str, scale: int = 7) -> bytes:
    """Render a scannable PNG QR code for the employee mobile bind URL."""
    import segno

    qr = segno.make(url, error="m")
    buf = io.BytesIO()
    qr.save(buf, kind="png", scale=scale, border=2, dark="#0F2A4A", light="#FFFFFF")
    return buf.getvalue()


class MqttSyncClient:
    """Thread-safe paho-mqtt v2 client bridging PC SQLite with 4G/5G mobile PWA."""

    MAX_PHOTO_B64_CHARS = 3_000_000  # ~2.2 MB decoded cap per photo

    def __init__(
        self,
        db: Optional[WorkbenchDB],
        config: AppConfig,
        on_data_changed: Optional[Callable[[], None]] = None,
        on_status_changed: Optional[Callable[[bool, str], None]] = None,
    ) -> None:
        self.db = db
        self.config = config
        self.on_data_changed = on_data_changed
        self.on_status_changed = on_status_changed
        self._client: Any = None
        self._connected = False
        self._subscribed_prefix = ""
        self._connected_host = ""
        self._lock = threading.Lock()

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def effective_host(self) -> str:
        return (self.config.mqtt_broker_host or "").strip() or DEFAULT_MQTT_HOST

    @property
    def effective_port(self) -> int:
        if (self.config.mqtt_broker_host or "").strip():
            return int(self.config.mqtt_broker_port or DEFAULT_MQTT_PORT)
        return DEFAULT_MQTT_PORT

    @property
    def effective_username(self) -> str:
        if (self.config.mqtt_broker_host or "").strip() and (self.config.mqtt_broker_host or "").strip() != DEFAULT_MQTT_HOST:
            return (self.config.mqtt_username or "").strip()
        return (self.config.mqtt_username or "").strip() or DEFAULT_MQTT_USERNAME

    @property
    def effective_password(self) -> str:
        if (self.config.mqtt_broker_host or "").strip() and (self.config.mqtt_broker_host or "").strip() != DEFAULT_MQTT_HOST:
            return (self.config.mqtt_password or "").strip()
        return (self.config.mqtt_password or "").strip() or DEFAULT_MQTT_PASSWORD

    @property
    def topic_prefix(self) -> str:
        return compute_topic_prefix(self.config.company_bind_code)

    def needs_reconnect(self) -> bool:
        """True when active MQTT session is subscribed to a stale bind code or broker host."""
        if not self._connected:
            return False
        return self._subscribed_prefix != self.topic_prefix or self._connected_host != self.effective_host

    def _create_paho_client(self, client_id_prefix: str = "aiwork-pc"):
        import paho.mqtt.client as mqtt

        cid = f"{client_id_prefix}-{uuid.uuid4().hex[:8]}"
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=cid,
            protocol=mqtt.MQTTv311,
        )
        user = self.effective_username
        pwd = self.effective_password
        if user:
            client.username_pw_set(user, pwd)
        if self.effective_port in (8883, 8084):
            ctx = ssl.create_default_context()
            client.tls_set_context(ctx)
        return client

    def test_connection(self, timeout_seconds: float = 8.0) -> tuple[bool, str]:
        host = self.effective_host
        port = self.effective_port
        try:
            client = self._create_paho_client("aiwork-probe")
            done = threading.Event()
            result = {"ok": False, "msg": "連線逾時，請檢查網址、連接埠與帳密。"}

            def _on_connect(_cl, _ud, _flags, reason_code, _props=None):
                if getattr(reason_code, "is_failure", False) or str(reason_code) not in ("Success", "0"):
                    result["ok"] = False
                    result["msg"] = f"MQTT 驗證或連線失敗：{reason_code}"
                else:
                    result["ok"] = True
                    result["msg"] = f"MQTT TLS 連線成功！（{host}:{port}）"
                done.set()

            client.on_connect = _on_connect
            client.connect(host, port, keepalive=15)
            client.loop_start()
            done.wait(timeout_seconds)
            client.loop_stop()
            try:
                client.disconnect()
            except Exception:
                pass
            return result["ok"], result["msg"]
        except Exception as exc:
            return False, f"無法連線至 MQTT Broker：{exc}"

    def start(self, timeout_seconds: float = 10.0, check_duplicate: bool = True) -> tuple[bool, str]:
        with self._lock:
            if self._connected and self._client is not None:
                return True, f"雲端手機同步運行中（綁定碼：{_normalize_bind_code(self.config.company_bind_code)}）"

        host = self.effective_host
        port = self.effective_port
        norm_code = _normalize_bind_code(self.config.company_bind_code)
        had_owner_id = bool((self.config.company_instance_id or "").strip())
        my_owner_id = self.config.ensure_company_instance_id()
        if not had_owner_id and not os.environ.get("PYTEST_CURRENT_TEST"):
            try:
                self.config.save_to_env()
            except Exception:
                pass

        try:
            client = self._create_paho_client("aiwork-pc")
            ready = threading.Event()
            subbed_owner = threading.Event()
            conflict_evt = threading.Event()
            conn_err = {"msg": ""}
            conflict_state = {"name": ""}
            claiming_phase = {"active": bool(check_duplicate)}

            def _on_connect(cl, _ud, _flags, reason_code, _props=None):
                if getattr(reason_code, "is_failure", False) or str(reason_code) not in ("Success", "0"):
                    self._connected = False
                    conn_err["msg"] = f"MQTT 連線遭拒：{reason_code}"
                    ready.set()
                    return
                self._connected = True
                prefix = self.topic_prefix
                self._subscribed_prefix = prefix
                self._connected_host = host
                if claiming_phase["active"]:
                    cl.subscribe([(f"{prefix}/owner", 1), (f"{prefix}/profile", 1)])
                else:
                    cl.subscribe([
                        (f"{prefix}/up/checkin", 1),
                        (f"{prefix}/up/field_report", 1),
                        (f"{prefix}/up/leave", 1),
                    ])
                ready.set()

            def _on_subscribe(_cl, _ud, _mid, _reason_codes, _props=None):
                subbed_owner.set()

            def _on_disconnect(_cl, _ud, _flags, _rc, _props=None):
                self._connected = False
                if self.on_status_changed and not claiming_phase["active"]:
                    try:
                        self.on_status_changed(False, "MQTT 跨網已斷線")
                    except Exception:
                        pass

            def _on_message(_cl, _ud, msg):
                if msg.topic.endswith("/owner") or msg.topic.endswith("/profile"):
                    if claiming_phase["active"]:
                        is_other, other_name = is_bind_code_claimed_by_other(
                            msg.payload, my_owner_id, self.config.company_name
                        )
                        if is_other:
                            conflict_state["name"] = other_name
                            conflict_evt.set()
                    return
                self.handle_incoming_message(msg.topic, msg.payload)

            client.on_connect = _on_connect
            client.on_subscribe = _on_subscribe
            client.on_disconnect = _on_disconnect
            client.on_message = _on_message
            client.connect(host, port, keepalive=45)
            client.loop_start()

            if not ready.wait(timeout_seconds):
                client.loop_stop()
                return False, "MQTT 連線逾時，請確認網路與防火牆允許 8883 埠。"
            if not self._connected:
                client.loop_stop()
                return False, conn_err["msg"] or "MQTT 連線失敗。"

            if check_duplicate:
                subbed_owner.wait(1.5)
                conflict_evt.wait(1.2)
                claiming_phase["active"] = False
                if conflict_state["name"]:
                    self._connected = False
                    try:
                        client.loop_stop()
                        client.disconnect()
                    except Exception:
                        pass
                    msg = (
                        f"綁定碼「{norm_code}」已被其他公司（{conflict_state['name']}）佔用，"
                        "已自動阻擋連線！請至「系統設定」更換專屬綁定碼或點擊「隨機產生」。"
                    )
                    if self.on_status_changed:
                        try:
                            self.on_status_changed(False, msg)
                        except Exception:
                            pass
                    return False, msg
                # Claim verified: unsubscribe owner/profile echo and subscribe to uplink channels
                prefix = self.topic_prefix
                client.unsubscribe([f"{prefix}/owner", f"{prefix}/profile"])
                client.subscribe([
                    (f"{prefix}/up/checkin", 1),
                    (f"{prefix}/up/field_report", 1),
                    (f"{prefix}/up/leave", 1),
                ])

            with self._lock:
                self._client = client
            if self.on_status_changed:
                try:
                    self.on_status_changed(True, f"MQTT 跨網已連線（{host}）")
                except Exception:
                    pass
            # Persist our unique owner claim on the broker so no other company can hijack this bind code
            self._publish_json(
                "owner",
                {
                    "owner_id": my_owner_id,
                    "company_name": self.config.company_name,
                    "bind_code": norm_code,
                    "claimed_at": datetime.now().isoformat(timespec="seconds"),
                },
                retain=True,
            )
            self.publish_all_state()
            return True, f"已連線 EMQX MQTT（{host}:{port}），員工 4G/5G 手機可即時同步！"
        except Exception as exc:
            self._connected = False
            return False, f"啟動 MQTT 失敗：{exc}"

    def stop(self) -> None:
        with self._lock:
            cl = self._client
            self._client = None
            self._connected = False
        if cl is not None:
            try:
                cl.loop_stop()
            except Exception:
                pass
            try:
                cl.disconnect()
            except Exception:
                pass

    def _publish_json(self, suffix: str, payload: Any, retain: bool = True) -> None:
        with self._lock:
            cl = self._client
            connected = self._connected
        if not connected or cl is None:
            return
        topic = f"{self.topic_prefix}/{suffix}"
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        cl.publish(topic, raw, qos=1, retain=retain)

    def publish_dispatches(self) -> None:
        """Publish only the retained dispatches list (avoids redundant full-state broadcasts)."""
        if not self._connected or self.db is None:
            return
        from services.field_dispatch import parse_photo_paths

        tasks = []
        for t in self.db.list_field_dispatches(80):
            in_photos = parse_photo_paths(t.get("checkin_photo"))
            out_photos = parse_photo_paths(t.get("checkout_photo"))
            tasks.append({
                "task_id": t["task_id"],
                "task_date": t["task_date"],
                "time_slot": t["time_slot"],
                "site_name": t["site_name"],
                "site_address": t.get("site_address", ""),
                "service_item": t["service_item"],
                "assignee_name": t["assignee_name"],
                "status": t["status"],
                "checkin_time": t.get("checkin_time", ""),
                "checkout_time": t.get("checkout_time", ""),
                "supervisor_note": t.get("supervisor_note", ""),
                "has_checkin_photo": bool(in_photos),
                "has_checkout_photo": bool(out_photos),
                "checkin_photo_count": len(in_photos),
                "checkout_photo_count": len(out_photos),
            })
        self._publish_json("dispatches", {"company": self.config.company_name, "tasks": tasks}, retain=True)

    def publish_leaves(self) -> None:
        """Publish only the retained recent leave approval statuses."""
        if not self._connected or self.db is None:
            return
        self._publish_json("leaves_status", {"leaves": self.db.list_hr_leaves(30)}, retain=True)

    def publish_all_state(self) -> None:
        """Publish retained company profile, employees, dispatches, cert alerts, and leave statuses."""
        if not self._connected or self.db is None:
            return
        profile = build_mobile_profile_payload(self.config)
        profile["employees"] = [
            {"emp_id": e["emp_id"], "name": e["name"], "department": e.get("department", "")}
            for e in self.db.list_hr_employees()
            if e.get("status") != "離職"
        ]
        self._publish_json("profile", profile, retain=True)
        self.publish_dispatches()

        from core.llm_adapter import LLMAdapter
        from services.hr_service import HRService

        alerts = HRService(self.db, LLMAdapter(self.config), self.config).get_cert_alerts(within_days=60)
        self._publish_json(
            "certs",
            {
                "alerts": [
                    {
                        "emp_name": a.emp_name,
                        "department": a.department,
                        "cert_type": a.cert_type,
                        "expiry_date": a.expiry_date,
                        "days_left": a.days_left,
                        "level": a.level,
                    }
                    for a in alerts
                ]
            },
            retain=True,
        )
        self.publish_leaves()

    def _save_base64_photo(self, photo_b64: str, prefix: str, ext: str = ".jpg") -> str:
        photo_b64 = (photo_b64 or "").strip()
        if not photo_b64 or len(photo_b64) > self.MAX_PHOTO_B64_CHARS:
            return ""
        if "," in photo_b64:
            photo_b64 = photo_b64.split(",", 1)[1]
        if not photo_b64 or len(photo_b64) > self.MAX_PHOTO_B64_CHARS:
            return ""
        ext = ext if ext in (".jpg", ".jpeg", ".png", ".webp") else ".jpg"
        try:
            img_bytes = base64.b64decode(photo_b64, validate=True)
        except Exception:
            return ""
        if not img_bytes:
            return ""
        photo_dir = get_data_dir() / "checkins"
        photo_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = photo_dir / f"{prefix}_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
        dest.write_bytes(img_bytes)
        return str(dest)

    def handle_incoming_message(self, topic: str, payload_bytes: bytes) -> bool:
        """Process an incoming mobile MQTT payload safely (callable directly in unit tests)."""
        try:
            data = json.loads(payload_bytes.decode("utf-8"))
            if not isinstance(data, dict):
                return False
        except Exception:
            return False

        now_txt = datetime.now().strftime("%Y-%m-%d %H:%M")

        if topic.endswith("/up/checkin"):
            from services.field_dispatch import encode_photo_paths, parse_photo_paths

            try:
                task_id = int(data.get("task_id") or 0)
            except (TypeError, ValueError):
                return False
            existing_task = self.db.get_field_dispatch(task_id) if task_id > 0 else None
            if existing_task is None:
                return False
            kind = "checkout" if data.get("kind") == "checkout" else "checkin"
            ext = str(data.get("ext") or ".jpg")

            raw_b64_list: list[str] = []
            if isinstance(data.get("photos_base64"), list):
                raw_b64_list.extend(str(x or "") for x in data["photos_base64"])
            if data.get("photo_base64"):
                raw_b64_list.append(str(data.get("photo_base64") or ""))

            saved_paths: list[str] = []
            for idx, b64_item in enumerate(raw_b64_list[:12]):
                p = self._save_base64_photo(b64_item, f"mqtt_task{task_id}_{kind}_{idx + 1}", ext)
                if p:
                    saved_paths.append(p)

            updates: dict[str, Any] = {"sync_state": "MQTT 4G/5G 即時上傳"}
            col = "checkin_photo" if kind == "checkin" else "checkout_photo"
            if kind == "checkin":
                updates["checkin_time"] = now_txt
                updates["status"] = "進行中"
            else:
                updates["checkout_time"] = now_txt
                updates["status"] = "待驗收"
            if saved_paths:
                merged = parse_photo_paths(existing_task.get(col)) + saved_paths
                updates[col] = encode_photo_paths(merged)
            worker_name = str(data.get("worker_name") or "").strip()
            note = str(data.get("note") or "").strip()
            if worker_name and note and worker_name not in note:
                updates["gps_note"] = f"{worker_name} · {note}"
            elif note:
                updates["gps_note"] = note
            elif worker_name:
                updates["gps_note"] = f"{worker_name} · 手機打卡"
            self.db.update_field_dispatch(task_id, updates)
            self.publish_dispatches()
            if self.on_data_changed:
                try:
                    self.on_data_changed()
                except Exception:
                    pass
            return True

        if topic.endswith("/up/field_report"):
            from services.field_dispatch import encode_photo_paths

            site = str(data.get("site_name") or "").strip()
            if not site:
                return False
            reporter = str(data.get("reporter") or "現場人員").strip() or "現場人員"
            desc = str(data.get("description") or "").strip()
            raw_b64_list: list[str] = []
            if isinstance(data.get("photos_base64"), list):
                raw_b64_list.extend(str(x or "") for x in data["photos_base64"])
            if data.get("photo_base64"):
                raw_b64_list.append(str(data.get("photo_base64") or ""))
            saved_paths: list[str] = []
            for idx, b64_item in enumerate(raw_b64_list[:12]):
                p = self._save_base64_photo(b64_item, f"mqtt_inspect_{idx + 1}", ".jpg")
                if p:
                    saved_paths.append(p)
            self.db.add_field_dispatch({
                "task_date": datetime.now().date().isoformat(),
                "time_slot": datetime.now().strftime("%H:%M"),
                "site_name": site,
                "service_item": f"[現場巡查回報] {desc or '照片紀錄'}",
                "assignee_name": reporter,
                "status": "待驗收",
                "checkin_time": now_txt,
                "checkin_photo": encode_photo_paths(saved_paths),
                "gps_note": "手機 4G/5G MQTT 巡查回報",
                "sync_state": "MQTT 4G/5G 即時上傳",
            })
            self.publish_dispatches()
            if self.on_data_changed:
                try:
                    self.on_data_changed()
                except Exception:
                    pass
            return True

        if topic.endswith("/up/leave"):
            emp_name = str(data.get("emp_name") or "").strip()
            if not emp_name:
                return False
            emp_id = str(data.get("emp_id") or "").strip() or "MOBILE"
            try:
                days_val = float(data.get("days", 1.0))
                if not math.isfinite(days_val) or days_val <= 0:
                    return False
            except (TypeError, ValueError):
                return False
            self.db.add_hr_leave({
                "emp_id": emp_id,
                "emp_name": emp_name,
                "leave_type": str(data.get("leave_type") or "年假"),
                "start_date": str(data.get("start_date") or datetime.now().date().isoformat()),
                "end_date": str(data.get("end_date") or datetime.now().date().isoformat()),
                "days": days_val,
                "reason": str(data.get("reason") or "手機 4G/5G 提交"),
                "status": "待審批",
            })
            self.publish_leaves()
            if self.on_data_changed:
                try:
                    self.on_data_changed()
                except Exception:
                    pass
            return True

        return False
