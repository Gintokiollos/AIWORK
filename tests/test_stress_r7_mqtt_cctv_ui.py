"""Round 7 Adversarial Stress Tests: CCTV ONVIF/NVR/Wall, Pure MQTT Multi-Photo, Sliding Session & Responsive Tables."""

from __future__ import annotations

import base64
import json
import os
import socket
import sqlite3
import threading
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QHeaderView, QTableWidget, QTableWidgetItem

from core.config import AppConfig
from core.db import WorkbenchDB
from core.mqtt_sync import MqttSyncClient, build_mobile_bind_url, compute_topic_prefix
from services.cctv_wall import (
    CCTVWallService,
    _wsse_security_header,
    build_candidate_rtsp_urls,
    compute_screen_allocation,
    compute_split_grid,
    grab_single_http_jpeg,
    inject_url_credentials,
    probe_rtsp_handshake,
    query_onvif_stream_uris,
)
from services.field_dispatch import FieldDispatchService, encode_photo_paths, parse_photo_paths
from ui.views.cctv_wall_view import CCTVWallView
from ui.views.field_dispatch_view import FieldDispatchView
from ui.widgets.common import configure_accessible_table

_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_stress_onvif_xml_injection_malformed_and_bad_xaddr():
    # 1. XML special chars in username must be escaped in WSSE SOAP header
    hdr = _wsse_security_header('admin&"<evil>', "p@ss<1>&2")
    assert "<evil>" not in hdr
    assert "&lt;evil&gt;" in hdr and "&amp;" in hdr

    # 2. Invalid / dangerous XAddr schemes must return [] immediately
    assert query_onvif_stream_uris("", "admin", "123") == []
    assert query_onvif_stream_uris("file:///C:/Windows/win.ini", "admin", "123") == []
    assert query_onvif_stream_uris("ftp://127.0.0.1/onvif", "admin", "123") == []

    # 3. Malformed XML + non-int Width + malicious file:// Media XAddr must NOT crash
    class _EvilOnvifHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", errors="ignore")
            if "GetCapabilities" in body:
                xml = (
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    "<s:Body><Capabilities><tt:Media><tt:XAddr>file:///etc/passwd</tt:XAddr></tt:Media></Capabilities></s:Body>"
                    "</s:Envelope>"
                )
            elif "GetProfiles" in body:
                xml = (
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    "<s:Body><trt:GetProfilesResponse>"
                    '<trt:Profiles token="bad&<tok>"><tt:Name>Broken</tt:Name>'
                    "<tt:VideoEncoderConfiguration><tt:Resolution><tt:Width>NaN</tt:Width></tt:Resolution></tt:VideoEncoderConfiguration>"
                    "</trt:Profiles></trt:GetProfilesResponse></s:Body></s:Envelope>"
                )
            else:
                xml = "<<<NOT VALID XML"
            self.send_response(200)
            self.send_header("Content-Type", "application/soap+xml")
            self.end_headers()
            self.wfile.write(xml.encode("utf-8"))

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _EvilOnvifHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        res = query_onvif_stream_uris(f"http://127.0.0.1:{port}/onvif/device", "a&b", "c<d", timeout=1.5)
        assert res == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_stress_cctv_allocation_extremes_and_ipv6_credentials(tmp_path: Path):
    # Extreme screen & camera counts
    assert compute_screen_allocation([], 4) == []
    assert compute_split_grid(0) == (1, 1, "1分1")
    assert compute_split_grid(-5) == (1, 1, "1分1")

    cams_25 = [{"cam_id": i, "name": f"C{i}"} for i in range(1, 26)]
    a_zero_scr = compute_screen_allocation(cams_25, 0)
    assert len(a_zero_scr) == 1 and a_zero_scr[0].rows * a_zero_scr[0].cols >= 25
    a_neg_scr = compute_screen_allocation(cams_25, -3)
    assert len(a_neg_scr) == 1

    a_100 = compute_screen_allocation([{"cam_id": i, "name": f"C{i}"} for i in range(1, 101)], 7)
    assert len(a_100) == 7
    assert sum(len(a.cameras) for a in a_100) == 100

    # IPv6 credential stripping & re-injection roundtrip
    db_path = tmp_path / "ipv6.db"
    db = WorkbenchDB(db_path)
    db.upsert_cctv_camera({
        "name": "IPv6 Cam",
        "ip_address": "::1",
        "port": 554,
        "stream_url": "rtsp://admin:p%40ss@[::1]:554/stream2",
        "protocol": "RTSP",
    })
    conn = sqlite3.connect(str(db_path))
    raw_url = conn.execute("SELECT stream_url FROM cctv_cameras").fetchone()[0]
    conn.close()
    assert raw_url == "rtsp://[::1]:554/stream2"
    loaded = db.list_cctv_cameras()[0]
    injected = inject_url_credentials(loaded["stream_url"], loaded["username"], loaded["password"])
    assert injected == "rtsp://admin:p%40ss@[::1]:554/stream2"
    cands = build_candidate_rtsp_urls(loaded)
    assert all("[::1]:554" in u for u in cands)

    # NVR expansion clamping (0 -> 1, 500 -> 64)
    svc = CCTVWallService(db)
    assert len(svc.expand_nvr_channels("192.168.1.220", channel_count=0, try_onvif=False)) == 1
    assert len(svc.expand_nvr_channels("192.168.1.221", channel_count=500, try_onvif=False)) == 64


def test_stress_rtsp_non_rtsp_port_and_corrupt_mjpeg():
    # Non-RTSP banner on TCP port must be rejected by probe_rtsp_handshake
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    p = srv.getsockname()[1]
    srv.listen(1)

    def _serve_ssh():
        c, _ = srv.accept()
        c.sendall(b"SSH-2.0-OpenSSH_8.9\r\n")
        c.close()
        srv.close()

    t = threading.Thread(target=_serve_ssh, daemon=True)
    t.start()
    assert probe_rtsp_handshake("127.0.0.1", p, timeout=1.0) is False
    t.join(timeout=2)

    # Corrupt MJPEG with SOI but no EOI must return None cleanly
    class _BadMjpeg(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.end_headers()
            self.wfile.write(b"--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8NOT_CLOSED_JPEG")

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), _BadMjpeg)
    hp = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        assert grab_single_http_jpeg(f"http://127.0.0.1:{hp}/mjpeg", timeout=1.0) is None
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_stress_mqtt_multi_photo_abuse_and_sliding_session_edge_cases(tmp_path: Path):
    # parse_photo_paths / encode_photo_paths edge cases
    assert parse_photo_paths(None) == []
    assert parse_photo_paths("") == []
    assert parse_photo_paths("[broken json") == ["[broken json"]
    many = [f"C:/p/{i}.jpg" for i in range(25)]
    encoded = encode_photo_paths(many)
    parsed = parse_photo_paths(encoded)
    assert len(parsed) == 12
    assert parsed[-1] == "C:/p/24.jpg"

    # MQTT fuzz payloads: non-UTF8, 50-item photos_base64 (capped at 12), path-traversal ext, NaN/Inf days
    db = WorkbenchDB(tmp_path / "mqtt_fuzz.db")
    cfg = AppConfig(company_bind_code="FUZZ 88/\\!@#")
    assert compute_topic_prefix(cfg.company_bind_code).startswith("aiwork/v2/FUZZ88-")
    cli = MqttSyncClient(db, cfg)
    assert cli.handle_incoming_message("aiwork/v2/x/up/checkin", b"\xff\xfe\xfd") is False

    tid = db.add_field_dispatch({
        "task_date": "2026-12-28",
        "time_slot": "09:00-12:00",
        "site_name": "壓測工地",
        "service_item": "清潔",
        "assignee_name": "測試員",
        "status": "待出發",
    })
    b64_img = "data:image/png;base64," + base64.b64encode(_TINY_PNG).decode()
    ok = cli.handle_incoming_message(
        f"{cli.topic_prefix}/up/checkin",
        json.dumps({
            "task_id": tid,
            "kind": "checkout",
            "photos_base64": [b64_img] * 20,
            "ext": "../../evil.exe",
            "worker_name": "王大明",
        }).encode("utf-8"),
    )
    assert ok is True
    task = db.get_field_dispatch(tid)
    assert task is not None
    paths = parse_photo_paths(task["checkout_photo"])
    assert len(paths) == 12
    assert all(p.endswith(".jpg") for p in paths)
    assert "王大明" in task["gps_note"]

    # NaN / Infinity / string days rejected
    for bad_days in ("NaN", "Infinity", -1, 0, "abc", None):
        assert cli.handle_incoming_message(
            f"{cli.topic_prefix}/up/leave",
            json.dumps({"emp_name": "張三", "days": bad_days}).encode("utf-8"),
        ) is False

    # Sliding session boundary & corrupt date handling
    t0 = datetime(2026, 12, 1, 12, 0, 0)
    cfg.last_active_at = "not-a-valid-iso-date"
    assert cfg.is_idle_expired(30, now=t0) is False
    cfg.last_active_at = (t0 + timedelta(days=5)).isoformat(timespec="seconds")  # clock skew in future
    assert cfg.is_idle_expired(30, now=t0) is False
    cfg.last_active_at = t0.isoformat(timespec="seconds")
    assert cfg.is_idle_expired(30, now=t0 + timedelta(days=30)) is False
    assert cfg.is_idle_expired(30, now=t0 + timedelta(days=30, seconds=1)) is True


def test_stress_cctv_view_and_responsive_table_rapid_resizes(tmp_path: Path):
    app = _qapp()
    db = WorkbenchDB(tmp_path / "ui_stress.db")
    cfg = AppConfig(company_name="壓測物業", company_bind_code="STRESS1")
    svc = CCTVWallService(db, cfg)
    view = CCTVWallView(svc)
    try:
        view.show()
        # Rapid operations on empty state must not crash
        view._on_delete_selected()
        view.close_external_walls()
        view.stop_all_streams()

        # Load 10 demo cams, rapidly switch all split modes & re-allocate twice
        svc.load_demo_cameras(10)
        view.on_refresh()
        for idx in range(view.split_combo.count()):
            view.split_combo.setCurrentIndex(idx)
            app.processEvents()
        view._on_allocate_screens()
        view._on_allocate_screens()  # Repeat allocation must cleanly replace without crashing
        assert len(view._wall_windows) >= 1
        view.stop_all_streams()
        view.stop_all_streams()  # Idempotent double stop
        assert len(view._wall_windows) == 0
    finally:
        view.close()

    # Responsive table stress: 0 cols, hidden cols, extreme narrow/wide resizes
    tbl = QTableWidget(2, 6)
    configure_accessible_table(tbl)
    tbl.setHorizontalHeaderLabels(["鏡頭", "秒數", "畫面描述", "旁白台詞", "畫面生成提示詞", "素材來源"])
    tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    tbl.setItem(0, 2, QTableWidgetItem("很長的描述文字測試截斷與自動縮放不會溢出"))
    tbl.show()
    for w in (120, 360, 1200, 520):
        tbl.resize(w, 260)
        for _ in range(3):
            app.processEvents()
        assert tbl.horizontalScrollBar().maximum() <= 2
    tbl.close()
