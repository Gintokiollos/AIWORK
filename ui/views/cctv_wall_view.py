"""Module 9 View: Local Network CCTV Video Wall & Multi-Screen Auto Allocator."""

from __future__ import annotations

import os
import threading
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.cctv_wall import (
    CCTVWallService,
    NVR_BRAND_TEMPLATES,
    ScreenAllocation,
    build_candidate_rtsp_urls,
    build_stream_url,
    compute_screen_allocation,
    compute_split_grid,
    grab_single_http_jpeg,
    inject_url_credentials,
    start_rtsp_mjpeg_process,
    summarize_allocation,
)
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_friendly_error,
)
from ui.workers import TaskWorker

# Hold references to any still-exiting camera threads so Qt never aborts on QThread GC
_RETIRED_CCTV_THREADS: List["_CameraStreamThread"] = []


def _retire_camera_threads(threads: List["_CameraStreamThread"], total_budget_sec: float = 0.8) -> None:
    """Stop camera threads in parallel with a bounded wait budget; detach any slow stragglers safely."""
    for th in threads:
        th.stop_stream()
    deadline = time.monotonic() + total_budget_sec
    for th in threads:
        rem_ms = max(0, int((deadline - time.monotonic()) * 1000))
        if rem_ms > 0:
            th.wait(rem_ms)
        if th.isRunning():
            th.setParent(None)
            _RETIRED_CCTV_THREADS.append(th)
            th.finished.connect(
                lambda t=th: _RETIRED_CCTV_THREADS.remove(t) if t in _RETIRED_CCTV_THREADS else None
            )
            if not th.isRunning() and th in _RETIRED_CCTV_THREADS:
                _RETIRED_CCTV_THREADS.remove(th)
    threads.clear()


def _render_demo_frame(name: str, location: str, ip: str, tick: int) -> QImage:
    """Render a realistic live-ticking simulated CCTV monitor frame."""
    img = QImage(640, 360, QImage.Format.Format_RGB32)
    img.fill(QColor("#0B1324"))
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    # Subtle architectural surveillance grid lines
    p.setPen(QColor("#172540"))
    for x in range(0, 640, 64):
        p.drawLine(x, 0, x, 360)
    for y in range(0, 360, 60):
        p.drawLine(0, y, 640, y)

    # Simulated corridor / perspective box
    p.setPen(QColor("#243B64"))
    p.drawRect(90, 66, 460, 228)
    p.drawLine(0, 0, 90, 66)
    p.drawLine(640, 0, 550, 66)
    p.drawLine(0, 360, 90, 294)
    p.drawLine(640, 360, 550, 294)

    # Top translucent HUD bar
    p.fillRect(0, 0, 640, 42, QColor(15, 23, 42, 210))
    p.setPen(QColor("#F8FAFC"))
    p.setFont(QFont("Microsoft JhengHei", 13, QFont.Weight.Bold))
    p.drawText(16, 28, name)

    # Blinking LIVE indicator
    dot_color = QColor("#22C55E") if tick % 2 == 0 else QColor("#15803D")
    p.setBrush(dot_color)
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(548, 14, 12, 12)
    p.setPen(QColor("#86EFAC"))
    p.setFont(QFont("Consolas", 11, QFont.Weight.Bold))
    p.drawText(566, 26, "LIVE")

    # Center camera zone label
    p.setPen(QColor("#94A3B8"))
    p.setFont(QFont("Microsoft JhengHei", 15, QFont.Weight.Bold))
    p.drawText(img.rect(), Qt.AlignmentFlag.AlignCenter, f"{location or '監控區域'}\n{ip}")

    # Bottom timestamp bar
    p.fillRect(0, 322, 640, 38, QColor(15, 23, 42, 210))
    p.setPen(QColor("#CBD5E1"))
    p.setFont(QFont("Consolas", 11))
    now_str = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
    p.drawText(16, 346, f"{now_str}   |   示範監控畫面")
    p.end()
    return img


class _CameraStreamThread(QThread):
    """Background frame grabber supporting demo://, http(s):// MJPEG/JPEG, and rtsp:// via ffmpeg."""

    frame_ready = Signal(QImage)
    status_changed = Signal(str)

    def __init__(self, cam: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.cam = dict(cam)
        self._stop_evt = threading.Event()
        self._proc: Any = None

    def stop_stream(self) -> None:
        self._stop_evt.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass

    def run(self) -> None:
        url = str(self.cam.get("stream_url") or "").strip()
        name = str(self.cam.get("name") or "監控鏡頭")
        loc = str(self.cam.get("location") or "")
        ip = str(self.cam.get("ip_address") or "")

        if url.startswith("demo://"):
            self.status_changed.emit("連線中")
            tick = 0
            while not self._stop_evt.is_set():
                self.frame_ready.emit(_render_demo_frame(name, loc, ip, tick))
                tick += 1
                self._stop_evt.wait(1.0)
            return

        if url.startswith(("http://", "https://")):
            eff_url = inject_url_credentials(
                url, str(self.cam.get("username") or ""), str(self.cam.get("password") or "")
            )
            self.status_changed.emit("連線中")
            while not self._stop_evt.is_set():
                try:
                    raw = grab_single_http_jpeg(eff_url, timeout=2.5)
                    if raw:
                        img = QImage.fromData(raw, "JPEG")
                        if not img.isNull():
                            self.frame_ready.emit(img)
                            self.status_changed.emit("連線中")
                    else:
                        self.status_changed.emit("等待畫面")
                except Exception:
                    self.status_changed.emit("重連中")
                self._stop_evt.wait(0.8)
            return

        if url.startswith("rtsp://"):
            candidates = build_candidate_rtsp_urls(self.cam)
            cand_idx = 0
            while not self._stop_evt.is_set() and candidates:
                eff_url = candidates[cand_idx % len(candidates)]
                proc = start_rtsp_mjpeg_process(eff_url)
                if proc is None or proc.stdout is None:
                    self.status_changed.emit("無法解碼")
                    return
                self._proc = proc
                self.status_changed.emit("連線中")
                buf = bytearray()
                got_frame = False
                try:
                    while not self._stop_evt.is_set():
                        chunk = proc.stdout.read(8192)
                        if not chunk:
                            break
                        buf.extend(chunk)
                        while True:
                            s_idx = buf.find(b"\xff\xd8")
                            if s_idx < 0:
                                if len(buf) > 512_000:
                                    buf.clear()
                                break
                            e_idx = buf.find(b"\xff\xd9", s_idx + 2)
                            if e_idx < 0:
                                break
                            jpg = bytes(buf[s_idx : e_idx + 2])
                            del buf[: e_idx + 2]
                            img = QImage.fromData(jpg, "JPEG")
                            if not img.isNull():
                                got_frame = True
                                self.frame_ready.emit(img)
                except Exception:
                    pass
                finally:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    self._proc = None
                if not self._stop_evt.is_set():
                    if not got_frame:
                        cand_idx += 1  # Try next brand RTSP sub-stream path
                    self.status_changed.emit("重連中")
                    self._stop_evt.wait(2.0)
            return

        self.status_changed.emit("網址無效")


class _CameraTile(QFrame):
    """Single camera monitor cell with live frame display and double-click full zoom."""

    double_clicked = Signal(dict)

    def __init__(self, cam: Dict[str, Any], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.cam = dict(cam)
        self._last_pixmap: Optional[QPixmap] = None
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "QFrame { background: #0B1324; border: 1px solid #1E293B; border-radius: 8px; }"
        )
        self.setMinimumSize(160, 110)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(4, 0, 4, 0)
        self.lbl_name = QLabel(str(cam.get("name") or "監控鏡頭"))
        self.lbl_name.setStyleSheet("color: #F8FAFC; font-size: 9pt; font-weight: 700; border: none;")
        self.lbl_state = QLabel("連線中…")
        self.lbl_state.setStyleSheet("color: #86EFAC; font-size: 8.5pt; border: none;")
        hdr.addWidget(self.lbl_name, 1)
        hdr.addWidget(self.lbl_state, 0)
        lay.addLayout(hdr)

        self.lbl_video = QLabel("正在連線畫面…")
        self.lbl_video.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_video.setMinimumSize(120, 80)
        self.lbl_video.setStyleSheet("color: #94A3B8; font-size: 9pt; background: #060B16; border: none;")
        from PySide6.QtWidgets import QSizePolicy
        self.lbl_video.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        lay.addWidget(self.lbl_video, 1)

    def update_frame(self, img: QImage) -> None:
        self._last_pixmap = QPixmap.fromImage(img)
        self._rescale()

    def set_status_text(self, status: str) -> None:
        self.lbl_state.setText(status)
        color = "#86EFAC" if status == "連線中" else "#FCD34D"
        self.lbl_state.setStyleSheet(f"color: {color}; font-size: 8.5pt; border: none;")

    def _rescale(self) -> None:
        if self._last_pixmap is None or self._last_pixmap.isNull():
            return
        sz = self.lbl_video.size()
        if sz.width() > 10 and sz.height() > 10:
            self.lbl_video.setPixmap(
                self._last_pixmap.scaled(
                    sz,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rescale()

    def mouseDoubleClickEvent(self, event) -> None:
        self.double_clicked.emit(self.cam)
        super().mouseDoubleClickEvent(event)


class _ScreenWallWindow(QWidget):
    """Dedicated monitor wall window positioned onto a specific physical screen."""

    closed = Signal(object)

    def __init__(self, alloc: ScreenAllocation, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.alloc = alloc
        self._tiles: List[_CameraTile] = []
        self._threads: List[_CameraStreamThread] = []
        self.setWindowTitle(
            f"監控電視牆 — 螢幕 {alloc.screen_index + 1}（{alloc.split_label} · {len(alloc.cameras)} 支鏡頭）"
        )
        self.setStyleSheet("background: #060B16; color: #F8FAFC;")

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        bar = QHBoxLayout()
        lbl = QLabel(
            f"螢幕 {alloc.screen_index + 1} ｜ 自動分割：{alloc.split_label}（共 {len(alloc.cameras)} 支鏡頭 · 按 ESC 關閉）"
        )
        lbl.setStyleSheet("color: #CBD5E1; font-size: 9.5pt; font-weight: 700;")
        btn_close = QPushButton("關閉此螢幕")
        btn_close.setStyleSheet(
            "background: #1E293B; color: #F8FAFC; border: 1px solid #334155; "
            "border-radius: 6px; padding: 4px 12px;"
        )
        btn_close.clicked.connect(self.close)
        bar.addWidget(lbl, 1)
        bar.addWidget(btn_close, 0)
        root.addLayout(bar)

        grid = QGridLayout()
        grid.setSpacing(6)
        for idx, cam in enumerate(alloc.cameras):
            r = idx // alloc.cols
            c = idx % alloc.cols
            tile = _CameraTile(cam, self)
            grid.addWidget(tile, r, c)
            self._tiles.append(tile)
            if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                th = _CameraStreamThread(cam, self)
                th.frame_ready.connect(tile.update_frame)
                th.status_changed.connect(tile.set_status_text)
                th.start()
                self._threads.append(th)
        root.addLayout(grid, 1)

        QShortcut(QKeySequence("Escape"), self, activated=self.close)

    def stop_streams(self) -> None:
        _retire_camera_threads(self._threads)

    def closeEvent(self, event) -> None:
        self.stop_streams()
        self.closed.emit(self)
        super().closeEvent(event)


class _AddCameraDialog(QDialog):
    """Simple dialog to manually add a local IP camera."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("手動新增監控鏡頭")
        self.resize(420, 280)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：一樓正門大堂")
        self.ip_edit = QLineEdit()
        self.ip_edit.setPlaceholderText("例如：192.168.1.108")
        self.loc_edit = QLineEdit()
        self.loc_edit.setPlaceholderText("例如：A 座入口（選填）")
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("留空自動組合，或貼上 rtsp:// / http:// 畫面網址")
        self.user_edit = QLineEdit()
        self.user_edit.setPlaceholderText("鏡頭帳號（無密碼可留空）")
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.pass_edit.setPlaceholderText("鏡頭密碼（無密碼可留空）")

        form.addRow("鏡頭名稱*：", self.name_edit)
        form.addRow("IP 位址*：", self.ip_edit)
        form.addRow("安裝位置：", self.loc_edit)
        form.addRow("畫面網址：", self.url_edit)
        form.addRow("帳號（選填）：", self.user_edit)
        form.addRow("密碼（選填）：", self.pass_edit)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._validate)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _validate(self) -> None:
        if not self.name_edit.text().strip() or (not self.ip_edit.text().strip() and not self.url_edit.text().strip()):
            show_friendly_error(self, "資料未填寫", "請至少填寫「鏡頭名稱」與「IP 位址」或「畫面網址」。")
            return
        self.accept()

    def get_camera(self) -> Dict[str, Any]:
        ip = self.ip_edit.text().strip()
        user = self.user_edit.text().strip()
        pwd = self.pass_edit.text().strip()
        url = self.url_edit.text().strip() or build_stream_url(ip, 554, "RTSP", user, pwd)
        proto = "HTTP" if url.startswith(("http://", "https://")) else "RTSP"
        return {
            "name": self.name_edit.text().strip(),
            "ip_address": ip or "自訂",
            "port": 80 if proto == "HTTP" else 554,
            "stream_url": url,
            "username": user,
            "password": pwd,
            "location": self.loc_edit.text().strip(),
            "protocol": proto,
            "enabled": True,
        }


class CCTVWallView(BaseModuleView):
    """Module 9: Auto-discover local LAN CCTV cameras and allocate them across connected monitors."""

    def __init__(self, service: CCTVWallService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self._cameras: List[Dict[str, Any]] = []
        self._tiles: List[_CameraTile] = []
        self._threads: List[_CameraStreamThread] = []
        self._wall_windows: List[_ScreenWallWindow] = []
        self._scan_worker: Optional[TaskWorker] = None
        self._forced_split: str = "auto"

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "監控電視牆：點「自動搜尋區網鏡頭」會自動連上同網段所有可用監控鏡頭；點「一鍵分配到全部螢幕」會依螢幕數量自動全屏或 1分2／1分4／1分9 分配顯示。"
            )
        )

        # ---- Top Control Bar ----
        bar = FlowLayout(h_spacing=8, v_spacing=6)

        self.btn_scan = QPushButton("自動搜尋區網鏡頭")
        self.btn_scan.setProperty("primary", True)
        self.btn_scan.clicked.connect(self._on_scan_lan)
        bar.addWidget(self.btn_scan)

        self.btn_allocate = QPushButton("一鍵分配到全部螢幕")
        self.btn_allocate.setProperty("teal", True)
        self.btn_allocate.clicked.connect(self._on_allocate_screens)
        bar.addWidget(self.btn_allocate)

        self.btn_close_walls = QPushButton("關閉外接螢幕牆")
        self.btn_close_walls.setProperty("danger", True)
        self.btn_close_walls.setVisible(False)
        self.btn_close_walls.clicked.connect(lambda _checked=False: self.close_external_walls(resume_embedded=True))
        bar.addWidget(self.btn_close_walls)

        self.split_combo = QComboBox()
        self.split_combo.addItem("本頁分割：自動", "auto")
        self.split_combo.addItem("1分1（單畫面）", "1x1")
        self.split_combo.addItem("1分2（二分割）", "1x2")
        self.split_combo.addItem("1分4（四宮格）", "2x2")
        self.split_combo.addItem("1分6（六宮格）", "2x3")
        self.split_combo.addItem("1分9（九宮格）", "3x3")
        self.split_combo.addItem("1分16（十六宮格）", "4x4")
        self.split_combo.currentIndexChanged.connect(self._on_split_changed)
        bar.addWidget(self.split_combo)

        btn_more = QPushButton("⋯ 更多操作")
        btn_more.setProperty("ghost", True)
        menu = QMenu(self)
        menu.addAction("批量接入 NVR 錄影主機（多路展開）…", self._on_add_nvr)
        menu.addAction("手動新增單支監控鏡頭…", self._on_add_camera)
        menu.addAction("設定區網鏡頭預設帳密…", self._on_default_creds)
        menu.addAction("載入 10 支鏡頭示範牆", lambda: self._on_load_demo(10))
        menu.addAction("載入 4 支鏡頭示範牆（1分4）", lambda: self._on_load_demo(4))
        menu.addSeparator()
        menu.addAction("刪除選取鏡頭", self._on_delete_selected)
        menu.addAction("清除所有示範鏡頭", self._on_clear_demo)
        btn_more.setMenu(menu)
        bar.addWidget(btn_more)

        self.lbl_summary = QLabel()
        self.lbl_summary.setObjectName("OnlineBadgeOff")
        bar.addWidget(self.lbl_summary)
        root.addLayout(bar)

        # ---- Main 2-Pane Splitter ----
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.wall_host = QFrame()
        self.wall_host.setStyleSheet("QFrame { background: #0F172A; border-radius: 10px; }")
        self.wall_grid = QGridLayout(self.wall_host)
        self.wall_grid.setContentsMargins(8, 8, 8, 8)
        self.wall_grid.setSpacing(6)
        self.splitter.addWidget(self.wall_host)

        right_box = QGroupBox("已連線鏡頭清單與螢幕分配")
        r_lay = QVBoxLayout(right_box)
        self.cam_table = QTableWidget(0, 3)
        configure_accessible_table(self.cam_table)
        self.cam_table.setHorizontalHeaderLabels(["鏡頭名稱", "狀態", "分配螢幕"])
        self.cam_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cam_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cam_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        r_lay.addWidget(self.cam_table, 1)
        self.splitter.addWidget(right_box)
        self.splitter.setSizes([820, 320])

        root.addWidget(self.splitter, 1)
        self.on_refresh()

    def _detected_screen_count(self) -> int:
        return max(1, len(QGuiApplication.screens()))

    def _stop_embedded_streams(self) -> None:
        _retire_camera_threads(self._threads)

    def _on_wall_window_closed(self, win: object) -> None:
        if win in self._wall_windows:
            self._wall_windows.remove(win)  # type: ignore[arg-type]
        if not self._wall_windows:
            self.btn_close_walls.setVisible(False)
            if self._cameras and not self._threads:
                self._rebuild_embedded_wall()

    def close_external_walls(self, resume_embedded: bool = True) -> None:
        for win in list(self._wall_windows):
            if not resume_embedded:
                try:
                    win.closed.disconnect(self._on_wall_window_closed)
                except Exception:
                    pass
            win.close()
        self._wall_windows.clear()
        self.btn_close_walls.setVisible(False)

    def stop_all_streams(self) -> None:
        self._stop_embedded_streams()
        for win in list(self._wall_windows):
            win.closed.disconnect(self._on_wall_window_closed)
            win.close()
        self._wall_windows.clear()
        self.btn_close_walls.setVisible(False)

    def _clear_wall_grid(self) -> None:
        self._stop_embedded_streams()
        self._tiles.clear()
        while self.wall_grid.count():
            item = self.wall_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

    def on_refresh(self) -> None:
        self._cameras = self.service.list_cameras()
        screen_cnt = self._detected_screen_count()
        allocs = compute_screen_allocation(self._cameras, screen_cnt)
        alloc_map: Dict[int, str] = {}
        for a in allocs:
            for cam in a.cameras:
                alloc_map[int(cam["cam_id"])] = f"螢幕 {a.screen_index + 1}（{a.split_label}）"

        self.cam_table.setRowCount(len(self._cameras))
        for r, cam in enumerate(self._cameras):
            cid = int(cam["cam_id"])
            vals = [
                str(cam.get("name") or ""),
                "待連線",
                alloc_map.get(cid, "螢幕 1"),
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, cam)
                self.cam_table.setItem(r, c, it)

        summary_txt = summarize_allocation(allocs)
        self.lbl_summary.setText(f"螢幕：{screen_cnt} 個 ｜ 鏡頭：{len(self._cameras)} 支 ｜ {summary_txt}")
        self.emit_count_summary(f"監控鏡頭：{len(self._cameras)} 支（{screen_cnt} 個螢幕）")
        self._rebuild_embedded_wall()

    def _rebuild_embedded_wall(self) -> None:
        self._clear_wall_grid()
        if not self._cameras:
            empty = QLabel("尚未連上任何監控鏡頭\n請點上方「自動搜尋區網鏡頭」，或在「⋯ 更多操作」載入 10 支鏡頭示範牆。")
            empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
            empty.setStyleSheet("color: #94A3B8; font-size: 11pt; padding: 40px;")
            self.wall_grid.addWidget(empty, 0, 0)
            return

        if self._forced_split == "auto":
            rows, cols, _ = compute_split_grid(len(self._cameras))
        else:
            r_s, c_s = self._forced_split.split("x")
            rows, cols = int(r_s), int(c_s)

        max_cells = rows * cols
        shown = self._cameras[:max_cells]
        is_offscreen = os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen"

        for r_i in range(rows):
            self.wall_grid.setRowStretch(r_i, 1)
        for c_i in range(cols):
            self.wall_grid.setColumnStretch(c_i, 1)

        for idx, cam in enumerate(shown):
            r = idx // cols
            c = idx % cols
            tile = _CameraTile(cam, self.wall_host)
            tile.double_clicked.connect(self._open_single_zoom)
            self.wall_grid.addWidget(tile, r, c)
            self._tiles.append(tile)

            if is_offscreen:
                if str(cam.get("stream_url") or "").startswith("demo://"):
                    tile.update_frame(
                        _render_demo_frame(
                            str(cam.get("name") or ""),
                            str(cam.get("location") or ""),
                            str(cam.get("ip_address") or ""),
                            idx,
                        )
                    )
                    tile.set_status_text("連線中")
                    it_st = self.cam_table.item(idx, 1)
                    if it_st:
                        it_st.setText("連線中")
            else:
                th = _CameraStreamThread(cam, self)
                th.frame_ready.connect(tile.update_frame)
                th.status_changed.connect(lambda st, row_i=idx, t_w=tile: self._on_cam_status(row_i, t_w, st))
                th.start()
                self._threads.append(th)

    def _on_cam_status(self, row_idx: int, tile: _CameraTile, status: str) -> None:
        tile.set_status_text(status)
        if 0 <= row_idx < self.cam_table.rowCount():
            it = self.cam_table.item(row_idx, 1)
            if it:
                it.setText(status)

    def _on_split_changed(self) -> None:
        self._forced_split = str(self.split_combo.currentData() or "auto")
        self._rebuild_embedded_wall()

    def _open_single_zoom(self, cam: Dict[str, Any]) -> None:
        alloc = ScreenAllocation(screen_index=0, rows=1, cols=1, split_label="1分1", cameras=[cam])
        win = _ScreenWallWindow(alloc)
        win.closed.connect(self._on_wall_window_closed)
        win.resize(960, 580)
        win.show()
        self._wall_windows.append(win)
        self.btn_close_walls.setVisible(True)

    def _on_scan_lan(self) -> None:
        if self._scan_worker is not None and self._scan_worker.isRunning():
            return
        self.btn_scan.setEnabled(False)
        self.btn_scan.setText("搜尋區網鏡頭中…")
        worker = TaskWorker(self.service.discover_lan_cameras)
        self._scan_worker = worker
        self.task_started.emit(worker)

        def _done(found: object) -> None:
            self.btn_scan.setEnabled(True)
            self.btn_scan.setText("自動搜尋區網鏡頭")
            cnt = len(found) if isinstance(found, list) else 0
            self.on_refresh()
            if cnt > 0:
                self.status_message.emit(f"已自動連上 {cnt} 支本地網路監控鏡頭。")
            else:
                self.status_message.emit("目前區網未偵測到開放串流的監控鏡頭，可手動新增或載入示範牆測試。")

        def _err(msg: str) -> None:
            self.btn_scan.setEnabled(True)
            self.btn_scan.setText("自動搜尋區網鏡頭")
            show_friendly_error(self, "搜尋鏡頭失敗", msg)

        def _cancelled() -> None:
            self.btn_scan.setEnabled(True)
            self.btn_scan.setText("自動搜尋區網鏡頭")
            self.status_message.emit("已取消搜尋區網鏡頭。")

        worker.finished_ok.connect(_done)
        worker.failed.connect(_err)
        worker.cancelled.connect(_cancelled)
        worker.start()

    def _on_allocate_screens(self) -> None:
        if not self._cameras:
            show_friendly_error(self, "尚未連線鏡頭", "請先點「自動搜尋區網鏡頭」，或從「⋯ 更多操作」載入示範鏡頭。")
            return
        self.close_external_walls(resume_embedded=False)
        # Pause embedded wall streams so we never open duplicate ffmpeg processes per camera
        self._stop_embedded_streams()
        screens = QGuiApplication.screens()
        allocs = compute_screen_allocation(self._cameras, len(screens))
        for alloc in allocs:
            win = _ScreenWallWindow(alloc)
            win.closed.connect(self._on_wall_window_closed)
            if alloc.screen_index < len(screens):
                geom = screens[alloc.screen_index].availableGeometry()
                win.setGeometry(geom)
            win.show()
            self._wall_windows.append(win)
        self.btn_close_walls.setVisible(True)
        self.status_message.emit(f"已將 {len(self._cameras)} 支鏡頭自動分配完成：{summarize_allocation(allocs)}。")

    def _on_default_creds(self) -> None:
        cfg = self.service.config
        if cfg is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("設定區網鏡頭預設帳密")
        dlg.resize(360, 170)
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        u_edit = QLineEdit(cfg.cctv_default_user)
        u_edit.setPlaceholderText("例如：admin")
        p_edit = QLineEdit(cfg.cctv_default_password)
        p_edit.setEchoMode(QLineEdit.EchoMode.Password)
        p_edit.setPlaceholderText("將以系統級加密儲存")
        form.addRow("預設帳號：", u_edit)
        form.addRow("預設密碼：", p_edit)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cfg.cctv_default_user = u_edit.text().strip()
            cfg.cctv_default_password = p_edit.text().strip()
            if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
                cfg.save_to_env()
            self.status_message.emit("已保存區網鏡頭預設帳密，之後自動搜尋會自動套用。")

    def _on_add_nvr(self) -> None:
        cfg = self.service.config
        dlg = QDialog(self)
        dlg.setWindowTitle("批量接入 NVR 錄影主機（多路展開）")
        dlg.resize(410, 270)
        lay = QVBoxLayout(dlg)
        form = QFormLayout()
        ip_edit = QLineEdit()
        ip_edit.setPlaceholderText("例如：192.168.1.200")
        brand_combo = QComboBox()
        for key, (label, _tpl) in NVR_BRAND_TEMPLATES.items():
            brand_combo.addItem(label, key)
        ch_combo = QComboBox()
        ch_combo.setEditable(True)
        ch_combo.addItems(["4", "8", "10", "16", "32"])
        ch_combo.setCurrentText("8")
        prefix_edit = QLineEdit("NVR")
        user_edit = QLineEdit(cfg.cctv_default_user if cfg else "")
        user_edit.setPlaceholderText("預設套用系統已存帳號（例如 admin）")
        pass_edit = QLineEdit(cfg.cctv_default_password if cfg else "")
        pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        pass_edit.setPlaceholderText("預設套用系統已存密碼（加密保存）")

        form.addRow("NVR 主機 IP*：", ip_edit)
        form.addRow("主機品牌：", brand_combo)
        form.addRow("展開通道數：", ch_combo)
        form.addRow("名稱前綴：", prefix_edit)
        form.addRow("帳號：", user_edit)
        form.addRow("密碼：", pass_edit)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(dlg.accept)
        btns.rejected.connect(dlg.reject)
        lay.addWidget(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ip = ip_edit.text().strip()
        if not ip:
            show_friendly_error(self, "未填寫 IP", "請填寫 NVR 主機 IP 位址。")
            return
        try:
            cnt = max(1, min(64, int(ch_combo.currentText().strip() or "8")))
        except ValueError:
            cnt = 8
        added = self.service.expand_nvr_channels(
            ip=ip,
            channel_count=cnt,
            brand=str(brand_combo.currentData() or "hikvision"),
            username=user_edit.text().strip(),
            password=pass_edit.text().strip(),
            name_prefix=prefix_edit.text().strip() or "NVR",
        )
        self.on_refresh()
        self.status_message.emit(f"已展開 NVR（{ip}）共 {len(added)} 路監控通道，點「一鍵分配到全部螢幕」即可顯示。")

    def _on_add_camera(self) -> None:
        dlg = _AddCameraDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.service.add_camera(dlg.get_camera())
            self.on_refresh()
            self.status_message.emit("已新增監控鏡頭並保存。")

    def _on_load_demo(self, count: int) -> None:
        self.service.load_demo_cameras(count)
        self.on_refresh()
        self.status_message.emit(f"已載入 {count} 支示範監控鏡頭。")

    def _on_clear_demo(self) -> None:
        self.service.db.clear_demo_cctv_cameras()
        self.on_refresh()
        self.status_message.emit("已清除示範鏡頭。")

    def _on_delete_selected(self) -> None:
        row = self.cam_table.currentRow()
        if row < 0:
            return
        it = self.cam_table.item(row, 0)
        cam = it.data(Qt.ItemDataRole.UserRole) if it else None
        if not cam:
            return
        if QMessageBox.question(self, "確認刪除", f"確定要移除鏡頭「{cam['name']}」嗎？") == QMessageBox.StandardButton.Yes:
            self.service.delete_camera(int(cam["cam_id"]))
            self.on_refresh()
