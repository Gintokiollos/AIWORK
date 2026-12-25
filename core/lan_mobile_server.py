"""Embedded LAN (Same Wi-Fi) Mobile Web App & API Server for AIWORK.

Zero external dependencies (Python stdlib http.server + socket + base64).
Lets iPhone / Android staff on the same Wi-Fi open http://<LAN_IP>:<port> in Safari/Chrome
(and Add to Home Screen as a PWA) to:
  - View today's field dispatch tasks
  - Take & upload check-in / check-out photos directly to data/checkins/
  - Submit leave applications straight to HR for supervisor approval
"""

from __future__ import annotations

import base64
import json
import math
import mimetypes
import socket
import sys
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

from core.config import AppConfig, INDUSTRY_PROFILES
from core.db import WorkbenchDB
from core.paths import get_data_dir
from core.sanitize import is_safe_http_url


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
        "company_name": config.company_name,
        "industry_profile": prof,
        "industry_label": prof_label,
        "enabled_modules": enabled,
        "theme": theme,
    }


def _get_mobile_web_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        cand = Path(sys._MEIPASS) / "ui" / "mobile_web"
        if cand.exists():
            return cand
    return Path(__file__).resolve().parent.parent / "ui" / "mobile_web"


MOBILE_WEB_DIR = _get_mobile_web_dir()


def get_lan_ip() -> str:
    """Detect the host's primary LAN IPv4 address (falls back to 127.0.0.1)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        s.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip:
            return ip
    except Exception:
        pass
    return "127.0.0.1"


class LanMobileServer:
    """Background ThreadingHTTPServer exposing mobile PWA + JSON API on local Wi-Fi."""

    def __init__(
        self,
        db: WorkbenchDB,
        config: AppConfig,
        host: str = "0.0.0.0",
        port: int = 8765,
        on_data_changed: Optional[Callable[[], None]] = None,
    ) -> None:
        self.db = db
        self.config = config
        self.host = host
        self.port = port
        self.on_data_changed = on_data_changed
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def is_running(self) -> bool:
        return self._httpd is not None and self._thread is not None and self._thread.is_alive()

    @property
    def actual_port(self) -> int:
        if self._httpd is not None:
            return int(self._httpd.server_address[1])
        return self.port

    @property
    def lan_url(self) -> str:
        return f"http://{get_lan_ip()}:{self.actual_port}"

    @property
    def local_url(self) -> str:
        return f"http://127.0.0.1:{self.actual_port}"

    def start(self) -> str:
        if self.is_running:
            return self.lan_url

        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass  # silence console noise in windowed GUI mode

            def _send_json(self, code: int, payload: Any) -> None:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)

            def _send_bytes(self, code: int, body: bytes, content_type: str) -> None:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self) -> dict[str, Any]:
                try:
                    length = int(self.headers.get("Content-Length", "0") or "0")
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if length < 0 or length > 25 * 1024 * 1024:
                    raise ValueError("payload size out of range")
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                parsed_obj = json.loads(raw.decode("utf-8"))
                if not isinstance(parsed_obj, dict):
                    raise ValueError("JSON body must be an object")
                return parsed_obj

            def do_OPTIONS(self) -> None:  # noqa: N802
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                if path in ("/", "/index.html"):
                    html_file = MOBILE_WEB_DIR / "index.html"
                    if html_file.exists():
                        self._send_bytes(200, html_file.read_bytes(), "text/html; charset=utf-8")
                    else:
                        self._send_json(404, {"error": "mobile index.html missing"})
                    return

                if path == "/manifest.json":
                    manifest = {
                        "name": f"{server_ref.config.company_name} 手機工作台",
                        "short_name": "AIWORK手機",
                        "start_url": "/",
                        "display": "standalone",
                        "background_color": "#0F2A4A",
                        "theme_color": "#0F2A4A",
                    }
                    self._send_json(200, manifest)
                    return

                if path == "/api/v1/health":
                    self._send_json(
                        200,
                        {
                            "status": "ok",
                            "company": server_ref.config.company_name,
                            "industry_profile": server_ref.config.industry_profile,
                            "time": datetime.now().isoformat(timespec="seconds"),
                        },
                    )
                    return

                if path == "/api/v1/profile":
                    qs = parse_qs(parsed.query)
                    code = (qs.get("code", [""])[0] or "").strip().upper()
                    expected = (server_ref.config.company_bind_code or "").strip().upper() or "AIWORK88"
                    if not code or code != expected:
                        self._send_json(403, {"ok": False, "error": "公司綁定碼不正確"})
                        return
                    self._send_json(200, build_mobile_profile_payload(server_ref.config))
                    return

                if path == "/api/v1/certs":
                    from services.hr_service import HRService
                    from core.llm_adapter import LLMAdapter

                    alerts = HRService(server_ref.db, LLMAdapter(server_ref.config), server_ref.config).get_cert_alerts(within_days=60)
                    self._send_json(
                        200,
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
                    )
                    return

                if path == "/api/v1/dispatches":
                    tasks = server_ref.db.list_field_dispatches(100)
                    for t in tasks:
                        for k in ("checkin_photo", "checkout_photo"):
                            raw_val = str(t.get(k) or "").strip()
                            photo_url = ""
                            if raw_val:
                                if is_safe_http_url(raw_val):
                                    photo_url = raw_val
                                elif "\x00" not in raw_val:
                                    try:
                                        p = Path(raw_val)
                                        if p.exists() and p.is_file():
                                            photo_url = f"/photos/{p.name}"
                                    except (OSError, ValueError):
                                        photo_url = ""
                            t[f"{k}_url"] = photo_url
                    self._send_json(200, {"company": server_ref.config.company_name, "tasks": tasks})
                    return

                if path == "/api/v1/employees":
                    emps = [
                        {
                            "emp_id": e["emp_id"],
                            "name": e["name"],
                            "department": e.get("department", ""),
                        }
                        for e in server_ref.db.list_hr_employees()
                        if e.get("status") != "離職"
                    ]
                    self._send_json(200, {"employees": emps})
                    return

                if path == "/api/v1/leaves":
                    self._send_json(200, {"leaves": server_ref.db.list_hr_leaves(50)})
                    return

                if path.startswith("/photos/"):
                    raw_name = unquote(path[len("/photos/"):])
                    if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name or "\x00" in raw_name:
                        self._send_json(404, {"error": "photo not found"})
                        return
                    try:
                        photo_dir = (get_data_dir() / "checkins").resolve()
                        photo_p = (photo_dir / Path(raw_name).name).resolve()
                        exists = photo_p.parent == photo_dir and photo_p.exists() and photo_p.is_file()
                    except (OSError, ValueError):
                        exists = False
                    if exists:
                        ctype, _ = mimetypes.guess_type(str(photo_p))
                        self._send_bytes(200, photo_p.read_bytes(), ctype or "image/jpeg")
                    else:
                        self._send_json(404, {"error": "photo not found"})
                    return

                self._send_json(404, {"error": "not found"})

            def do_POST(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                path = parsed.path

                try:
                    data = self._read_json()
                except Exception as exc:
                    self._send_json(400, {"error": f"invalid json: {exc}"})
                    return

                if path == "/api/v1/bind":
                    code = str(data.get("code") or "").strip().upper()
                    expected = (server_ref.config.company_bind_code or "").strip().upper() or "AIWORK88"
                    if not code or code != expected:
                        self._send_json(403, {"ok": False, "error": "綁定碼錯誤，請向主管確認貴司專屬綁定碼"})
                        return
                    self._send_json(200, build_mobile_profile_payload(server_ref.config))
                    return

                if path == "/api/v1/field_report":
                    site = str(data.get("site_name") or "").strip()
                    reporter = str(data.get("reporter") or "現場人員").strip()
                    desc = str(data.get("description") or "").strip()
                    photo_b64 = str(data.get("photo_base64") or "").strip()
                    if not site:
                        self._send_json(400, {"error": "請填寫工地／大樓名稱"})
                        return
                    saved_path = ""
                    if photo_b64:
                        if "," in photo_b64:
                            photo_b64 = photo_b64.split(",", 1)[1]
                        try:
                            img_bytes = base64.b64decode(photo_b64, validate=True)
                        except Exception:
                            self._send_json(400, {"error": "invalid base64 photo"})
                            return
                        if img_bytes:
                            photo_dir = get_data_dir() / "checkins"
                            photo_dir.mkdir(parents=True, exist_ok=True)
                            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                            dest = photo_dir / f"inspect_{stamp}_{uuid.uuid4().hex[:6]}.jpg"
                            dest.write_bytes(img_bytes)
                            saved_path = str(dest)
                    now_txt = datetime.now().strftime("%Y-%m-%d %H:%M")
                    tid = server_ref.db.add_field_dispatch(
                        {
                            "task_date": datetime.now().date().isoformat(),
                            "time_slot": datetime.now().strftime("%H:%M"),
                            "site_name": site,
                            "service_item": f"[現場巡查回報] {desc or '照片紀錄'}",
                            "assignee_name": reporter,
                            "status": "待驗收",
                            "checkin_time": now_txt,
                            "checkin_photo": saved_path,
                            "gps_note": "手機端巡查即時回報",
                            "sync_state": "手機 Wi-Fi 即時上傳",
                        }
                    )
                    if server_ref.on_data_changed:
                        try:
                            server_ref.on_data_changed()
                        except Exception:
                            pass
                    self._send_json(200, {"ok": True, "task_id": tid})
                    return

                if path == "/api/v1/checkin":
                    try:
                        task_id = int(data.get("task_id") or 0)
                    except (TypeError, ValueError):
                        self._send_json(400, {"error": "invalid task_id"})
                        return
                    kind = "checkout" if data.get("kind") == "checkout" else "checkin"
                    note = str(data.get("note") or "").strip()
                    photo_b64 = str(data.get("photo_base64") or "").strip()
                    ext = str(data.get("ext") or ".jpg").strip().lower()
                    if ext not in (".jpg", ".jpeg", ".png", ".webp"):
                        ext = ".jpg"

                    if task_id <= 0:
                        self._send_json(400, {"error": "missing task_id"})
                        return

                    if server_ref.db.get_field_dispatch(task_id) is None:
                        self._send_json(404, {"ok": False, "error": "找不到該派單任務"})
                        return

                    saved_path = ""
                    if photo_b64:
                        if "," in photo_b64:
                            photo_b64 = photo_b64.split(",", 1)[1]
                        try:
                            img_bytes = base64.b64decode(photo_b64, validate=True)
                        except Exception:
                            self._send_json(400, {"error": "invalid base64 photo"})
                            return
                        if img_bytes:
                            photo_dir = get_data_dir() / "checkins"
                            photo_dir.mkdir(parents=True, exist_ok=True)
                            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                            dest = photo_dir / f"task{task_id}_{kind}_{stamp}_{uuid.uuid4().hex[:6]}{ext}"
                            dest.write_bytes(img_bytes)
                            saved_path = str(dest)

                    now_txt = datetime.now().strftime("%Y-%m-%d %H:%M")
                    updates: dict[str, Any] = {"sync_state": "手機 Wi-Fi 即時上傳"}
                    if kind == "checkin":
                        updates["checkin_time"] = now_txt
                        updates["status"] = "進行中"
                        if saved_path:
                            updates["checkin_photo"] = saved_path
                    else:
                        updates["checkout_time"] = now_txt
                        updates["status"] = "待驗收"
                        if saved_path:
                            updates["checkout_photo"] = saved_path
                    if note:
                        updates["gps_note"] = note

                    server_ref.db.update_field_dispatch(task_id, updates)
                    if server_ref.on_data_changed:
                        try:
                            server_ref.on_data_changed()
                        except Exception:
                            pass
                    self._send_json(200, {"ok": True, "task_id": task_id, "time": now_txt})
                    return

                if path == "/api/v1/leaves":
                    emp_id = str(data.get("emp_id") or "").strip() or "MOBILE"
                    emp_name = str(data.get("emp_name") or "").strip()
                    if not emp_name:
                        self._send_json(400, {"error": "請填寫或選擇員工姓名"})
                        return
                    try:
                        days_val = float(data.get("days", 1.0))
                        if not math.isfinite(days_val) or days_val <= 0:
                            raise ValueError("days must be positive")
                    except (TypeError, ValueError):
                        self._send_json(400, {"error": "請假天數格式錯誤"})
                        return
                    lid = server_ref.db.add_hr_leave(
                        {
                            "emp_id": emp_id,
                            "emp_name": emp_name,
                            "leave_type": str(data.get("leave_type") or "年假"),
                            "start_date": str(data.get("start_date") or datetime.now().date().isoformat()),
                            "end_date": str(data.get("end_date") or datetime.now().date().isoformat()),
                            "days": days_val,
                            "reason": str(data.get("reason") or "手機端提交"),
                            "status": "待審批",
                        }
                    )
                    if server_ref.on_data_changed:
                        try:
                            server_ref.on_data_changed()
                        except Exception:
                            pass
                    self._send_json(200, {"ok": True, "leave_id": lid})
                    return

                self._send_json(404, {"error": "not found"})

        self._httpd = ThreadingHTTPServer((self.host, self.port), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self.lan_url

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
