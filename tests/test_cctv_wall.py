"""Unit & UI tests for Module 9: Local Network CCTV Video Wall & Multi-Screen Auto Allocator."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from core.db import WorkbenchDB
from services.cctv_wall import (
    CCTVWallService,
    build_stream_url,
    compute_screen_allocation,
    compute_split_grid,
    summarize_allocation,
)
from ui.views.cctv_wall_view import CCTVWallView


def test_compute_split_grid_standard_cctv_layouts():
    assert compute_split_grid(1) == (1, 1, "1分1")
    assert compute_split_grid(2) == (1, 2, "1分2")
    assert compute_split_grid(3) == (2, 2, "1分4")
    assert compute_split_grid(4) == (2, 2, "1分4")
    assert compute_split_grid(5) == (2, 3, "1分6")
    assert compute_split_grid(6) == (2, 3, "1分6")
    assert compute_split_grid(9) == (3, 3, "1分9")
    assert compute_split_grid(10) == (4, 4, "1分16")


def test_compute_screen_allocation_10_cams_across_various_screen_counts():
    cams = [{"cam_id": i + 1, "name": f"CAM-{i + 1:02d}"} for i in range(10)]

    # 10 cameras on 10 screens -> 10 screens, 1x1 (1分1) each
    a10 = compute_screen_allocation(cams, 10)
    assert len(a10) == 10
    assert all(a.split_label == "1分1" and len(a.cameras) == 1 for a in a10)
    assert "10 螢幕各 1分1" in summarize_allocation(a10)

    # 10 cameras on 5 screens -> 5 screens, 1x2 (1分2) each
    a5 = compute_screen_allocation(cams, 5)
    assert len(a5) == 5
    assert all(a.split_label == "1分2" and len(a.cameras) == 2 for a in a5)

    # 10 cameras on 3 screens -> 4, 3, 3 cameras -> all 1分4
    a3 = compute_screen_allocation(cams, 3)
    assert len(a3) == 3
    assert [len(a.cameras) for a in a3] == [4, 3, 3]
    assert all(a.split_label == "1分4" for a in a3)

    # 10 cameras on 1 screen -> 1 screen with 1分16
    a1 = compute_screen_allocation(cams, 1)
    assert len(a1) == 1 and a1[0].split_label == "1分16" and len(a1[0].cameras) == 10

    # 4 cameras on 1 screen -> 1分4
    a4_1 = compute_screen_allocation(cams[:4], 1)
    assert len(a4_1) == 1 and a4_1[0].split_label == "1分4"


def test_cctv_service_persistence_and_view_rendering(tmp_path: Path):
    app = QApplication.instance() or QApplication([])
    db = WorkbenchDB(tmp_path / "cctv.db")
    svc = CCTVWallService(db)

    # Build stream URL with credentials safely escaped
    url = build_stream_url("192.168.1.50", 554, "RTSP", "admin", "p@ss/1")
    assert url.startswith("rtsp://admin:p%40ss%2F1@192.168.1.50:554/")

    cams = svc.load_demo_cameras(4)
    assert len(cams) == 4

    view = CCTVWallView(svc)
    try:
        view.resize(1180, 720)
        view.show()
        app.processEvents()
        assert view.cam_table.rowCount() == 4
        assert len(view._tiles) == 4
        assert "鏡頭：4 支" in view.lbl_summary.text()

        # Allocate onto screen(s), close single window -> list & button must clean up automatically
        view._on_allocate_screens()
        assert len(view._wall_windows) >= 1
        assert view.btn_close_walls.isVisible() or not view.btn_close_walls.isHidden()
        view._wall_windows[0].close()
        app.processEvents()
        assert len(view._wall_windows) == 0
        assert view.btn_close_walls.isHidden()
    finally:
        view.stop_all_streams()
        view.close()
        app.processEvents()


def test_cctv_password_encrypted_at_rest_and_candidate_rtsp_urls(tmp_path: Path):
    import sqlite3
    from services.cctv_wall import build_candidate_rtsp_urls

    db_path = tmp_path / "cctv_sec.db"
    db = WorkbenchDB(db_path)
    db.upsert_cctv_camera({
        "name": "海康正門",
        "ip_address": "192.168.1.66",
        "port": 554,
        "stream_url": "rtsp://admin:SuperSecret99@192.168.1.66:554/Streaming/Channels/102",
        "protocol": "RTSP",
    })

    # Verify raw SQLite row does NOT contain plaintext password in stream_url or password column
    conn = sqlite3.connect(str(db_path))
    row = conn.execute("SELECT stream_url, username, password FROM cctv_cameras").fetchone()
    conn.close()
    assert row is not None
    assert "SuperSecret99" not in row[0]
    assert row[1] == "admin"
    assert "SuperSecret99" not in row[2]

    # Loaded camera decrypts password cleanly & builds multi-brand fallback URLs
    cams = db.list_cctv_cameras()
    assert len(cams) == 1
    assert cams[0]["password"] == "SuperSecret99"
    cands = build_candidate_rtsp_urls(cams[0])
    assert len(cands) >= 3
    assert any("Streaming/Channels/102" in u and "SuperSecret99" in u for u in cands)
    assert any("cam/realmonitor" in u for u in cands)
    assert any("stream2" in u for u in cands)


def test_cctv_over_16_grid_and_rtsp_handshake_and_http_jpeg_probe():
    import socket
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from services.cctv_wall import grab_single_http_jpeg, probe_rtsp_handshake

    # 20 cameras on 1 screen -> consistent 4x5 (1分20)
    assert compute_split_grid(20) == (4, 5, "1分20")

    # Local fake RTSP server vs non-RTSP server
    rtsp_srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    rtsp_srv.bind(("127.0.0.1", 0))
    rtsp_port = rtsp_srv.getsockname()[1]
    rtsp_srv.listen(1)

    def _serve_rtsp():
        conn, _ = rtsp_srv.accept()
        conn.recv(256)
        conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\n\r\n")
        conn.close()
        rtsp_srv.close()

    t1 = threading.Thread(target=_serve_rtsp, daemon=True)
    t1.start()
    assert probe_rtsp_handshake("127.0.0.1", rtsp_port, timeout=1.0) is True
    t1.join(timeout=2)

    # Local HTTP server serving HTML (not JPEG) vs valid JPEG
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/jpg":
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.end_headers()
                self.wfile.write(b"\xff\xd8\xff\xe0TESTJPEG\xff\xd9")
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html>router admin</html>")

        def log_message(self, *args):
            pass

    httpd = HTTPServer(("127.0.0.1", 0), _Handler)
    hport = httpd.server_address[1]
    th = threading.Thread(target=httpd.serve_forever, daemon=True)
    th.start()
    try:
        assert grab_single_http_jpeg(f"http://127.0.0.1:{hport}/html", timeout=1.0) is None
        jpg = grab_single_http_jpeg(f"http://127.0.0.1:{hport}/jpg", timeout=1.0)
        assert jpg is not None and jpg.startswith(b"\xff\xd8")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_onvif_get_stream_uri_and_nvr_multi_channel_expansion(tmp_path: Path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from services.cctv_wall import query_onvif_stream_uris

    class _MockOnvifHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length).decode("utf-8", errors="ignore")
            host_port = f"127.0.0.1:{self.server.server_address[1]}"
            if "GetCapabilities" in body:
                xml = (
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    f"<s:Body><Capabilities><tt:Media><tt:XAddr>http://{host_port}/onvif/media</tt:XAddr></tt:Media></Capabilities></s:Body>"
                    "</s:Envelope>"
                )
            elif "GetProfiles" in body:
                xml = (
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    "<s:Body><trt:GetProfilesResponse>"
                    '<trt:Profiles token="ch1_main"><tt:Name>CH1_Main</tt:Name><tt:VideoSourceConfiguration><tt:SourceToken>src1</tt:SourceToken></tt:VideoSourceConfiguration><tt:VideoEncoderConfiguration><tt:Resolution><tt:Width>1920</tt:Width></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>'
                    '<trt:Profiles token="ch1_sub"><tt:Name>CH1_Sub</tt:Name><tt:VideoSourceConfiguration><tt:SourceToken>src1</tt:SourceToken></tt:VideoSourceConfiguration><tt:VideoEncoderConfiguration><tt:Resolution><tt:Width>640</tt:Width></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>'
                    '<trt:Profiles token="ch2_sub"><tt:Name>CH2_Sub</tt:Name><tt:VideoSourceConfiguration><tt:SourceToken>src2</tt:SourceToken></tt:VideoSourceConfiguration><tt:VideoEncoderConfiguration><tt:Resolution><tt:Width>640</tt:Width></tt:Resolution></tt:VideoEncoderConfiguration></trt:Profiles>'
                    "</trt:GetProfilesResponse></s:Body></s:Envelope>"
                )
            else:
                tok = "ch2" if "ch2_sub" in body else "ch1"
                xml = (
                    '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                    'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                    'xmlns:tt="http://www.onvif.org/ver10/schema">'
                    f"<s:Body><trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>rtsp://192.168.1.99:554/{tok}_sub</tt:Uri></trt:MediaUri></trt:GetStreamUriResponse></s:Body>"
                    "</s:Envelope>"
                )
            self.send_response(200)
            self.send_header("Content-Type", "application/soap+xml")
            self.end_headers()
            self.wfile.write(xml.encode("utf-8"))

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _MockOnvifHandler)
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        uris = query_onvif_stream_uris(f"http://127.0.0.1:{port}/onvif/device", "admin", "secret123", timeout=2.0)
        assert len(uris) == 2
        # Must prefer sub-stream (640px) over main-stream (1920px) for src1, plus src2
        assert uris[0][1].endswith("/ch1_sub")
        assert uris[1][1].endswith("/ch2_sub")
    finally:
        srv.shutdown()
        srv.server_close()

    # Test NVR multi-channel expansion across brands (Hikvision 8ch + Dahua 4ch)
    db = WorkbenchDB(tmp_path / "nvr.db")
    svc = CCTVWallService(db)
    hik = svc.expand_nvr_channels("192.168.1.200", channel_count=8, brand="hikvision", username="admin", password="pw", try_onvif=False)
    assert len(hik) == 8
    assert hik[0]["stream_url"].endswith("/Streaming/Channels/102")
    assert hik[7]["stream_url"].endswith("/Streaming/Channels/802")

    dh = svc.expand_nvr_channels("192.168.1.201", channel_count=4, brand="dahua", username="admin", password="pw", try_onvif=False)
    assert len(dh) == 4
    assert "channel=4&subtype=1" in dh[3]["stream_url"]
