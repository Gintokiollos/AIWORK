"""Module 9 Service: Local Network CCTV Auto-Discovery, Stream Reader & Multi-Screen Allocator.

Discovers ONVIF (UDP 3702) and RTSP/HTTP IP cameras on the local subnet, persists them in SQLite,
and computes optimal multi-monitor layouts (e.g., 10 cameras on 10 screens -> 1x1 each;
fewer screens -> automatic 1分2 / 1分4 / 1分6 / 1分9 / 1分16 splits).
"""

from __future__ import annotations

import ipaddress
import math
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit, urlunsplit

from core.config import AppConfig
from core.db import WorkbenchDB

_WS_DISCOVERY_MULTICAST = ("239.255.255.250", 3702)
_RTSP_PORTS: Tuple[int, ...] = (554, 8554)
_HTTP_CAM_PORTS: Tuple[int, ...] = (8080, 8081)
_RTSP_FALLBACK_PATHS: Tuple[str, ...] = (
    "Streaming/Channels/102",              # Hikvision sub-stream
    "cam/realmonitor?channel=1&subtype=1", # Dahua sub-stream
    "stream2",                             # TP-Link Tapo / VIGI
    "live/ch00_0",                         # Generic ONVIF / Uniview
)

DEMO_CAMERA_PRESETS: List[Tuple[str, str, str]] = [
    ("CAM-01 正門大堂", "192.168.1.101", "1F 主入口"),
    ("CAM-02 停車場閘口", "192.168.1.102", "B1 車道"),
    ("CAM-03 電梯廳 A 座", "192.168.1.103", "1F 電梯間"),
    ("CAM-04 天台機房", "192.168.1.104", "RF 設備層"),
    ("CAM-05 貨運裝卸區", "192.168.1.105", "後門車位"),
    ("CAM-06 三樓辦公走廊", "192.168.1.106", "3F 東翼"),
    ("CAM-07 主配電室", "192.168.1.107", "B1 機電房"),
    ("CAM-08 西側外圍走道", "192.168.1.108", "室外圍牆"),
    ("CAM-09 垃圾房與清潔間", "192.168.1.109", "後勤通道"),
    ("CAM-10 物業值班前台", "192.168.1.110", "1F 服務台"),
]


@dataclass
class ScreenAllocation:
    """Represents one physical monitor and the cameras + grid split assigned to it."""

    screen_index: int
    rows: int
    cols: int
    split_label: str  # e.g. "1分1", "1分2", "1分4", "1分6", "1分9", "1分16"
    cameras: List[Dict[str, Any]]


def compute_split_grid(cam_count: int) -> Tuple[int, int, str]:
    """Return standard CCTV split grid (rows, cols, human label) for a single screen."""
    n = max(1, int(cam_count))
    if n <= 1:
        return 1, 1, "1分1"
    if n == 2:
        return 1, 2, "1分2"
    if n <= 4:
        return 2, 2, "1分4"
    if n <= 6:
        return 2, 3, "1分6"
    if n <= 9:
        return 3, 3, "1分9"
    if n <= 16:
        return 4, 4, "1分16"
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    return rows, cols, f"1分{rows * cols}"


def compute_screen_allocation(
    cameras: List[Dict[str, Any]],
    screen_count: int,
) -> List[ScreenAllocation]:
    """Allocate N cameras across S physical monitors cleanly.

    - If S >= N (e.g. 10 cameras & 10 screens): 1 camera per screen (1分1 full screen).
    - If S < N: evenly distribute cameras across all S screens and apply standard
      1分2 / 1分4 / 1分6 / 1分9 / 1分16 splits on each monitor.
    """
    cams = [c for c in cameras if c]
    if not cams:
        return []
    screens = max(1, int(screen_count))
    n = len(cams)

    if screens >= n:
        return [
            ScreenAllocation(
                screen_index=i,
                rows=1,
                cols=1,
                split_label="1分1",
                cameras=[cam],
            )
            for i, cam in enumerate(cams)
        ]

    base, rem = divmod(n, screens)
    allocs: List[ScreenAllocation] = []
    cursor = 0
    for s_idx in range(screens):
        cnt = base + (1 if s_idx < rem else 0)
        chunk = cams[cursor : cursor + cnt]
        cursor += cnt
        rows, cols, label = compute_split_grid(len(chunk))
        allocs.append(
            ScreenAllocation(
                screen_index=s_idx,
                rows=rows,
                cols=cols,
                split_label=label,
                cameras=chunk,
            )
        )
    return allocs


def summarize_allocation(allocs: List[ScreenAllocation]) -> str:
    """Plain-language summary like '10 螢幕各 1分1' or '3 螢幕（1分4 / 1分4 / 1分4）'."""
    if not allocs:
        return "尚未分配"
    labels = [a.split_label for a in allocs]
    if len(set(labels)) == 1:
        return f"{len(allocs)} 螢幕各 {labels[0]}"
    return f"{len(allocs)} 螢幕（{' / '.join(labels)}）"


def detect_local_ipv4() -> str:
    """Detect primary LAN IPv4 address without making external HTTP calls."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        s.close()
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return ""


def build_stream_url(
    ip: str,
    port: int,
    protocol: str = "RTSP",
    username: str = "",
    password: str = "",
    path: str = "",
) -> str:
    auth = ""
    if username.strip():
        u = quote(username.strip(), safe="")
        p = quote(password.strip(), safe="")
        auth = f"{u}:{p}@" if p else f"{u}@"
    proto = protocol.strip().upper()
    if proto == "HTTP":
        rel = path.lstrip("/") if path else "video"
        return f"http://{auth}{ip}:{port}/{rel}"
    rel = path.lstrip("/") if path else _RTSP_FALLBACK_PATHS[0]
    return f"rtsp://{auth}{ip}:{port}/{rel}"


def inject_url_credentials(url: str, username: str = "", password: str = "") -> str:
    """Inject runtime username/password into a credential-free rtsp/http URL."""
    s = str(url or "").strip()
    if not username.strip() or not s.startswith(("rtsp://", "http://", "https://")):
        return s
    parts = urlsplit(s)
    if parts.username:
        return s
    u = quote(username.strip(), safe="")
    p = quote(password.strip(), safe="")
    auth = f"{u}:{p}@" if p else f"{u}@"
    raw_host = parts.hostname or ""
    host = f"[{raw_host}]" if ":" in raw_host else raw_host
    netloc = f"{auth}{host}:{parts.port}" if parts.port else f"{auth}{host}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def build_candidate_rtsp_urls(cam: Dict[str, Any]) -> List[str]:
    """Return ordered list of RTSP URLs to try (configured URL first, then Hikvision/Dahua/TP-Link fallbacks)."""
    raw_url = str(cam.get("stream_url") or "").strip()
    user = str(cam.get("username") or "").strip()
    pwd = str(cam.get("password") or "").strip()
    primary = inject_url_credentials(raw_url, user, pwd)
    urls = [primary] if primary else []

    parts = urlsplit(raw_url)
    host = parts.hostname or str(cam.get("ip_address") or "").strip()
    port = parts.port or int(cam.get("port") or 554)
    if host and raw_url.startswith("rtsp://"):
        for rel in _RTSP_FALLBACK_PATHS:
            cand = build_stream_url(host, port, "RTSP", user, pwd, path=rel)
            if cand not in urls:
                urls.append(cand)
    return urls


def probe_rtsp_handshake(ip: str, port: int, timeout: float = 0.35) -> bool:
    """Verify the remote TCP port actually speaks RTSP (filters out non-camera services)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect((ip, port))
        req = f"OPTIONS rtsp://{ip}:{port}/ RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: AIWORK\r\n\r\n".encode("ascii")
        s.sendall(req)
        banner = s.recv(64)
        return banner.startswith(b"RTSP/")
    except OSError:
        return False
    finally:
        s.close()


def discover_onvif_devices(timeout: float = 1.5) -> Dict[str, str]:
    """Send ONVIF WS-Discovery UDP multicast probe; returns {ip: model_hint}."""
    found: Dict[str, str] = {}
    msg_id = f"uuid:{uuid.uuid4()}"
    probe_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
        'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
        'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
        'xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
        "<e:Header>"
        f"<w:MessageID>{msg_id}</w:MessageID>"
        "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
        "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
        "</e:Header>"
        "<e:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></e:Body>"
        "</e:Envelope>"
    ).encode("utf-8")

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.settimeout(timeout)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        sock.sendto(probe_xml, _WS_DISCOVERY_MULTICAST)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.05, deadline - time.monotonic())
            sock.settimeout(remaining)
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                break
            except OSError:
                break
            ip = addr[0]
            txt = data.decode("utf-8", errors="ignore")
            m = re.search(r"onvif://www\.onvif\.org/name/([^\s<]+)", txt)
            model = m.group(1).replace("%20", " ") if m else "ONVIF 網路攝影機"
            found[ip] = model
    except OSError:
        pass
    finally:
        sock.close()
    return found


def _probe_tcp_port(ip: str, port: int, timeout: float = 0.25) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((ip, port)) == 0
    except OSError:
        return False
    finally:
        s.close()


class CCTVWallService:
    """Manages LAN camera discovery, SQLite persistence, demo cameras, and layout allocation."""

    def __init__(self, db: WorkbenchDB, config: Optional[AppConfig] = None) -> None:
        self.db = db
        self.config = config

    def list_cameras(self) -> List[Dict[str, Any]]:
        return self.db.list_cctv_cameras(enabled_only=False)

    def add_camera(self, cam: Dict[str, Any]) -> int:
        return self.db.upsert_cctv_camera(cam)

    def delete_camera(self, cam_id: int) -> None:
        self.db.delete_cctv_camera(cam_id)

    def load_demo_cameras(self, count: int = 10) -> List[Dict[str, Any]]:
        """Populate realistic demo cameras so users can test multi-screen 1分1/1分2/1分4 allocation anytime."""
        n = max(1, min(len(DEMO_CAMERA_PRESETS), int(count)))
        for idx in range(n):
            name, ip, loc = DEMO_CAMERA_PRESETS[idx]
            self.db.upsert_cctv_camera(
                {
                    "name": name,
                    "ip_address": ip,
                    "port": 554,
                    "stream_url": f"demo://cam-{idx + 1:02d}",
                    "location": loc,
                    "protocol": "DEMO",
                    "enabled": True,
                }
            )
        return self.list_cameras()

    def discover_lan_cameras(
        self,
        username: str = "",
        password: str = "",
        subnet_cidr: str = "",
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[Dict[str, Any]]:
        """Auto-discover reachable ONVIF & verified RTSP/HTTP IP cameras on the local network."""
        eff_user = username.strip() or (self.config.cctv_default_user.strip() if self.config else "")
        eff_pass = password.strip() or (self.config.cctv_default_password.strip() if self.config else "")

        if progress_cb:
            progress_cb(5, 100, "正在透過 ONVIF 搜尋同網段監控鏡頭…")

        onvif_map = discover_onvif_devices(timeout=1.4)
        discovered: Dict[str, Dict[str, Any]] = {}

        for ip, model in onvif_map.items():
            port = 554 if _probe_tcp_port(ip, 554, 0.3) else 8554
            discovered[ip] = {
                "name": f"{model} ({ip.split('.')[-1]})",
                "ip_address": ip,
                "port": port,
                "stream_url": build_stream_url(ip, port, "RTSP"),
                "username": eff_user,
                "password": eff_pass,
                "location": "區域網路自動發現",
                "protocol": "ONVIF/RTSP",
                "enabled": True,
            }

        if cancel_check and cancel_check():
            return list(discovered.values())

        local_ip = detect_local_ipv4()
        target_cidr = subnet_cidr.strip()
        if not target_cidr and local_ip:
            parts = local_ip.split(".")
            if len(parts) == 4:
                target_cidr = f"{parts[0]}.{parts[1]}.{parts[2]}.0/24"

        if target_cidr:
            try:
                net = ipaddress.ip_network(target_cidr, strict=False)
                hosts = [str(h) for h in net.hosts() if str(h) != local_ip and str(h) not in discovered]
            except ValueError:
                hosts = []

            total = max(1, len(hosts))
            if progress_cb:
                progress_cb(20, 100, f"正在掃描區網 {target_cidr}（共 {len(hosts)} 個位址）…")

            def _scan_one(ip_str: str) -> Optional[Dict[str, Any]]:
                if cancel_check and cancel_check():
                    return None
                for port in _RTSP_PORTS:
                    if probe_rtsp_handshake(ip_str, port, timeout=0.25):
                        return {
                            "name": f"監控鏡頭 {ip_str.split('.')[-1]}",
                            "ip_address": ip_str,
                            "port": port,
                            "stream_url": build_stream_url(ip_str, port, "RTSP"),
                            "username": eff_user,
                            "password": eff_pass,
                            "location": "區域網路自動發現",
                            "protocol": "RTSP",
                            "enabled": True,
                        }
                for port in _HTTP_CAM_PORTS:
                    if _probe_tcp_port(ip_str, port, timeout=0.2):
                        cand_url = build_stream_url(ip_str, port, "HTTP", eff_user, eff_pass)
                        try:
                            if grab_single_http_jpeg(cand_url, timeout=1.0):
                                return {
                                    "name": f"網路鏡頭 {ip_str.split('.')[-1]}",
                                    "ip_address": ip_str,
                                    "port": port,
                                    "stream_url": build_stream_url(ip_str, port, "HTTP"),
                                    "username": eff_user,
                                    "password": eff_pass,
                                    "location": "區域網路自動發現",
                                    "protocol": "HTTP",
                                    "enabled": True,
                                }
                        except Exception:
                            pass
                return None

            done = 0
            with ThreadPoolExecutor(max_workers=48) as pool:
                futures = [pool.submit(_scan_one, h) for h in hosts]
                for fut in as_completed(futures):
                    if cancel_check and cancel_check():
                        break
                    res = fut.result()
                    if res:
                        discovered[res["ip_address"]] = res
                    done += 1
                    if progress_cb and done % 24 == 0:
                        pct = 20 + int(75 * (done / total))
                        progress_cb(pct, 100, f"掃描區網中… 已發現 {len(discovered)} 支鏡頭")

        saved_list: List[Dict[str, Any]] = []
        for cam in discovered.values():
            cid = self.db.upsert_cctv_camera(cam)
            cam["cam_id"] = cid
            saved_list.append(cam)

        if progress_cb:
            progress_cb(100, 100, f"區網掃描完成，共連上 {len(saved_list)} 支監控鏡頭。")
        return saved_list


def grab_single_http_jpeg(url: str, timeout: float = 3.0) -> Optional[bytes]:
    """Fetch a single JPEG frame from an HTTP snapshot or MJPEG stream."""
    req = urllib.request.Request(url, headers={"User-Agent": "AIWORK-CCTV/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if "multipart" not in ctype:
            raw = resp.read(2_000_000)
            if raw.startswith(b"\xff\xd8"):
                return raw
            return None
        buf = bytearray()
        for _ in range(64):
            chunk = resp.read(8192)
            if not chunk:
                break
            buf.extend(chunk)
            start = buf.find(b"\xff\xd8")
            if start >= 0:
                end = buf.find(b"\xff\xd9", start + 2)
                if end >= 0:
                    return bytes(buf[start : end + 2])
    return None


def start_rtsp_mjpeg_process(url: str) -> Optional[subprocess.Popen]:
    """Spawn ffmpeg to decode RTSP into a lightweight 2 FPS MJPEG stdout stream."""
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return None
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-loglevel",
        "error",
        "-rtsp_transport",
        "tcp",
        "-rw_timeout",
        "3000000",
        "-i",
        url,
        "-vf",
        "fps=2,scale=640:-1",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-",
    ]
    kwargs: Dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    return subprocess.Popen(cmd, **kwargs)
