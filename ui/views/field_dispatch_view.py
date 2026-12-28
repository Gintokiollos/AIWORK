"""Module 8 View: Field Dispatch, Shift Scheduling & Worker Photo Check-in via EMQX MQTT (4G/5G)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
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

from core.mqtt_sync import MqttSyncClient
from core.paths import get_exports_dir
from core.sanitize import is_safe_http_url
from core.version import DEFAULT_UPDATE_REPO
from services.field_dispatch import FieldDispatchService, parse_photo_paths
from ui.views.base_view import BaseModuleView
from ui.workers import TaskWorker
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class _ClickableThumb(QLabel):
    """Compact photo thumbnail that supports multiple photos and opens a gallery popup when clicked."""

    clicked = Signal()

    def __init__(self, empty_text: str, w: int = 112, h: int = 84, parent: QWidget | None = None) -> None:
        super().__init__(empty_text, parent)
        self._empty_text = empty_text
        self._photo_paths: list[str] = []
        self._photo_path = ""
        self.setFixedSize(w, h)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            "border: 1px dashed #94A3B8; border-radius: 8px; color: #64748B; "
            "font-size: 8.5pt; padding: 4px; background: #F8FAFC;"
        )

    def mousePressEvent(self, event) -> None:
        if self._photo_paths:
            self.clicked.emit()
        super().mousePressEvent(event)

    def set_photo(self, path_str: str) -> int:
        paths = parse_photo_paths(path_str)
        self._photo_paths = []
        self._photo_path = ""
        if not paths:
            self.setPixmap(QPixmap())
            self.setText(self._empty_text)
            self.setToolTip("")
            return 0

        valid_local: list[str] = []
        has_remote = False
        remote_url = ""
        for raw in paths:
            if is_safe_http_url(raw):
                has_remote = True
                remote_url = raw
                continue
            if "\x00" in raw:
                continue
            try:
                p = Path(raw)
                if p.exists() and p.is_file():
                    valid_local.append(str(p))
            except (OSError, ValueError):
                continue

        if valid_local:
            self._photo_paths = valid_local
            self._photo_path = valid_local[-1]
            pm = QPixmap(self._photo_path)
            if not pm.isNull():
                self.setPixmap(
                    pm.scaled(
                        self.width() - 6,
                        self.height() - 6,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                cnt = len(valid_local)
                self.setToolTip(f"共 {cnt} 張照片，點擊開啟全部大圖檢視" if cnt > 1 else "點擊檢視大圖")
                return cnt

        if has_remote:
            self.setPixmap(QPixmap())
            self.setText("雲端打卡照")
            self.setToolTip(remote_url)
            return len(paths)

        self.setPixmap(QPixmap())
        self.setText(self._empty_text)
        self.setToolTip("")
        return 0


class _PhotoGalleryDialog(QDialog):
    """Multi-photo full-size preview dialog with Previous / Next controls."""

    def __init__(self, paths: list[str], title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._paths = [p for p in paths if Path(p).exists()]
        self._title = title
        self._idx = max(0, len(self._paths) - 1)
        self.resize(780, 600)

        lay = QVBoxLayout(self)
        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: #0F172A; border-radius: 8px;")
        lay.addWidget(self._img_lbl, 1)

        nav = QHBoxLayout()
        self._btn_prev = QPushButton("◀ 上一張")
        self._btn_prev.clicked.connect(self._prev)
        self._lbl_info = QLabel()
        self._lbl_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._btn_next = QPushButton("下一張 ▶")
        self._btn_next.clicked.connect(self._next)
        nav.addWidget(self._btn_prev)
        nav.addWidget(self._lbl_info, 1)
        nav.addWidget(self._btn_next)
        lay.addLayout(nav)

        self._render()

    def _prev(self) -> None:
        if self._idx > 0:
            self._idx -= 1
            self._render()

    def _next(self) -> None:
        if self._idx < len(self._paths) - 1:
            self._idx += 1
            self._render()

    def _render(self) -> None:
        if not self._paths:
            return
        p = Path(self._paths[self._idx])
        self.setWindowTitle(f"{self._title}（第 {self._idx + 1} / {len(self._paths)} 張）— {p.name}")
        pm = QPixmap(str(p))
        if not pm.isNull():
            self._img_lbl.setPixmap(
                pm.scaled(740, 510, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
        self._lbl_info.setText(f"第 {self._idx + 1} / {len(self._paths)} 張  ·  {p.name}")
        self._btn_prev.setEnabled(self._idx > 0)
        self._btn_next.setEnabled(self._idx < len(self._paths) - 1)


class _DispatchDialog(QDialog):
    """Create a new field shift dispatch assignment."""

    def __init__(self, staff_names: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("新增外勤派班任務")
        self.resize(420, 340)

        lay = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.date_edit = QLineEdit(date.today().isoformat())
        self.slot_edit = QComboBox()
        self.slot_edit.setEditable(True)
        self.slot_edit.addItems(["08:30-11:30", "09:00-12:00", "13:30-16:30", "17:00-20:00", "全日班 09:00-18:00"])

        self.site_edit = QLineEdit()
        self.site_edit.setPlaceholderText("例如：皇朝廣場商廈大堂、南灣寫字樓")
        self.addr_edit = QLineEdit()
        self.addr_edit.setPlaceholderText("詳細地址或樓層（選填）")
        self.item_edit = QLineEdit("日常清潔與消毒")

        self.assignee_combo = QComboBox()
        self.assignee_combo.setEditable(True)
        if staff_names:
            self.assignee_combo.addItems(staff_names)
        else:
            self.assignee_combo.addItems(["陳秀英（清潔組 A）", "王志豪（清潔組 B）"])

        form.addRow("派班日期*：", self.date_edit)
        form.addRow("作業時段：", self.slot_edit)
        form.addRow("服務地點*：", self.site_edit)
        form.addRow("詳細地址：", self.addr_edit)
        form.addRow("清潔／作業項目：", self.item_edit)
        form.addRow("指派員工*：", self.assignee_combo)
        lay.addLayout(form)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._validate_accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _validate_accept(self) -> None:
        if not self.site_edit.text().strip() or not self.assignee_combo.currentText().strip():
            show_friendly_error(self, "欄位未填寫", "請填寫「服務地點」與「指派員工」。")
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "task_date": self.date_edit.text().strip() or date.today().isoformat(),
            "time_slot": self.slot_edit.currentText().strip(),
            "site_name": self.site_edit.text().strip(),
            "site_address": self.addr_edit.text().strip(),
            "service_item": self.item_edit.text().strip(),
            "assignee_name": self.assignee_combo.currentText().strip(),
            "status": "待出發",
        }


class FieldDispatchView(BaseModuleView):
    """Clean 2-pane MQTT-powered field dispatch & photo check-in workspace."""

    _mqtt_refresh_signal = Signal()
    _mqtt_status_signal = Signal(bool, str)

    def __init__(self, service: FieldDispatchService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._mqtt_worker: TaskWorker | None = None
        self._mqtt_sync = MqttSyncClient(
            self.service.db,
            self.service.config,
            on_data_changed=self._mqtt_refresh_signal.emit,
            on_status_changed=self._mqtt_status_signal.emit,
        )
        self._mqtt_refresh_signal.connect(self.on_refresh)
        self._mqtt_status_signal.connect(self._on_mqtt_status_changed)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "外勤派班與照片打卡：點綠色「啟動 MQTT 4G/5G 手機端」即可透過雲端 MQTT 與員工手機即時互傳派班、現場拍照打卡與主管驗收結果。"
            )
        )

        # ---- Top Bar: Clean MQTT-only controls ----
        bar = FlowLayout(h_spacing=8, v_spacing=6)

        btn_new = QPushButton("新增派班任務")
        btn_new.setProperty("primary", True)
        btn_new.clicked.connect(self._on_new_dispatch)
        bar.addWidget(btn_new)

        self.btn_mqtt_sync = QPushButton("啟動 MQTT 4G/5G 手機端")
        self.btn_mqtt_sync.setCheckable(True)
        self.btn_mqtt_sync.setProperty("teal", True)
        self.btn_mqtt_sync.setToolTip("透過 EMQX Cloud MQTT 與員工 4G/5G 手機即時雙向同步派班、拍照打卡與請假")
        self.btn_mqtt_sync.toggled.connect(self._on_toggle_mqtt)
        bar.addWidget(self.btn_mqtt_sync)

        btn_more = QPushButton("⋯ 更多操作")
        btn_more.setProperty("ghost", True)
        menu = QMenu(self)
        menu.addAction("複製 4G/5G 手機直連網址", self._on_copy_mqtt_mobile_url)
        menu.addAction("立即推送最新派班至 MQTT", self.publish_mqtt_if_connected)
        menu.addSeparator()
        menu.addAction("本機上傳到場打卡照（可多選）…", lambda: self._on_upload_photo("checkin"))
        menu.addAction("本機上傳完工驗收照（可多選）…", lambda: self._on_upload_photo("checkout"))
        menu.addAction("載入清潔公司範例派班", self.on_load_sample_data)
        menu.addAction("匯出客戶完工驗收報告 (Excel + 網頁)", self._on_export_report)
        menu.addSeparator()
        menu.addAction("刪除選取派班單", self._on_delete_dispatch)
        btn_more.setMenu(menu)
        bar.addWidget(btn_more)

        self.sync_badge = QLabel()
        bar.addWidget(self.sync_badge)

        self.btn_toggle_right = QPushButton("收合驗收面板")
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(True)
        self.btn_toggle_right.setProperty("ghost", True)
        self.btn_toggle_right.toggled.connect(self._toggle_right_pane)
        bar.addWidget(self.btn_toggle_right)
        root.addLayout(bar)

        # ---- Main 2-Pane Splitter ----
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.table = QTableWidget(0, 8)
        configure_accessible_table(self.table)
        self.table.setHorizontalHeaderLabels(
            ["單號", "日期", "時段", "服務地點", "作業項目", "指派員工", "狀態", "打卡紀錄"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.currentCellChanged.connect(lambda r, *_: self._on_row_selected(r))
        self.splitter.addWidget(self.table)

        # Right pane: Clean metadata + review controls + compact bottom-left checkout thumbnail box
        self.right_pane = QGroupBox("派班詳情與主管驗收")
        r_lay = QVBoxLayout(self.right_pane)
        r_lay.setSpacing(10)

        self.lbl_meta = QLabel("點選左側任一派班單查看詳情與進行驗收。")
        self.lbl_meta.setWordWrap(True)
        r_lay.addWidget(self.lbl_meta)

        # Compact check-in preview row
        in_row = QHBoxLayout()
        in_col = QVBoxLayout()
        self.lbl_in_title = QLabel("到場打卡照")
        self.lbl_in_title.setStyleSheet("font-size: 9pt; font-weight: 700; color: #475569;")
        self.img_checkin = _ClickableThumb("尚未打卡", w=120, h=86)
        self.img_checkin.clicked.connect(lambda: self._open_full_photo(self.img_checkin._photo_paths, "到場打卡照"))
        in_col.addWidget(self.lbl_in_title)
        in_col.addWidget(self.img_checkin)
        in_row.addLayout(in_col)
        in_row.addStretch(1)
        r_lay.addLayout(in_row)

        r_lay.addStretch(1)

        # Bottom-left compact checkout acceptance photo tile + right-side supervisor sign-off controls
        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(10)

        out_col = QVBoxLayout()
        out_col.setSpacing(4)
        self.lbl_out_title = QLabel("完工驗收照")
        self.lbl_out_title.setStyleSheet("font-size: 9pt; font-weight: 700; color: #0F766E;")
        self.img_checkout = _ClickableThumb("尚未上傳\n完工照", w=116, h=84)
        self.img_checkout.clicked.connect(lambda: self._open_full_photo(self.img_checkout._photo_paths, "完工驗收照"))
        out_col.addWidget(self.lbl_out_title)
        out_col.addWidget(self.img_checkout)
        bottom_row.addLayout(out_col, 0)

        review_col = QVBoxLayout()
        review_col.setSpacing(6)
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("輸入主管驗收備註…")
        review_col.addStretch(1)
        review_col.addWidget(self.note_edit)

        rev_btns = QHBoxLayout()
        rev_btns.setSpacing(6)
        btn_ok = QPushButton("主管驗收通過")
        btn_ok.setProperty("teal", True)
        btn_ok.clicked.connect(lambda: self._on_review(True))
        btn_redo = QPushButton("退回重做")
        btn_redo.setProperty("danger", True)
        btn_redo.clicked.connect(lambda: self._on_review(False))
        rev_btns.addWidget(btn_ok)
        rev_btns.addWidget(btn_redo)
        review_col.addLayout(rev_btns)
        bottom_row.addLayout(review_col, 1)

        r_lay.addLayout(bottom_row)

        self.splitter.addWidget(self.right_pane)
        self.splitter.setSizes([760, 355])
        root.addWidget(self.splitter, 1)

        self.on_refresh()

    def _open_full_photo(self, paths: list[str] | str, title: str) -> None:
        if isinstance(paths, str):
            paths = [paths] if paths else []
        valid = [p for p in paths if p and Path(p).exists()]
        if not valid:
            return
        dlg = _PhotoGalleryDialog(valid, title, parent=self)
        dlg.exec()

    def _update_photo_tiles(self, task: dict | None) -> None:
        if not task:
            self.img_checkin.set_photo("")
            self.img_checkout.set_photo("")
            self.lbl_in_title.setText("到場打卡照")
            self.lbl_out_title.setText("完工驗收照")
            return
        in_cnt = self.img_checkin.set_photo(task.get("checkin_photo", ""))
        out_cnt = self.img_checkout.set_photo(task.get("checkout_photo", ""))
        self.lbl_in_title.setText(f"到場打卡照（共 {in_cnt} 張）" if in_cnt > 1 else "到場打卡照")
        self.lbl_out_title.setText(f"完工驗收照（共 {out_cnt} 張）" if out_cnt > 1 else "完工驗收照")

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合驗收面板" if show else "顯示驗收面板")

    def _refresh_sync_badge(self) -> None:
        code = self.service.config.company_bind_code or "AIWORK88"
        if self._mqtt_sync.is_connected:
            self.sync_badge.setObjectName("OnlineBadgeOn")
            self.sync_badge.setText(f"MQTT 4G/5G 已連線 ｜ 綁定碼：{code}")
        elif self.service.config.is_mqtt_configured:
            self.sync_badge.setObjectName("OnlineBadgeOff")
            self.sync_badge.setText(f"MQTT 待啟動（綁定碼：{code}）")
        else:
            self.sync_badge.setObjectName("OnlineBadgeOff")
            self.sync_badge.setText("尚未設定 MQTT Broker（請至系統設定填入）")
        self.sync_badge.style().unpolish(self.sync_badge)
        self.sync_badge.style().polish(self.sync_badge)

    def _on_mqtt_status_changed(self, connected: bool, msg: str) -> None:
        self._refresh_sync_badge()
        if not connected and self.btn_mqtt_sync.isChecked():
            self.btn_mqtt_sync.setText("MQTT 已斷線（等待重連…）")
        elif connected and self.btn_mqtt_sync.isChecked():
            self.btn_mqtt_sync.setText("停止 MQTT 連線")
        if msg:
            self.status_message.emit(msg)

    def _on_toggle_mqtt(self, checked: bool) -> None:
        if checked:
            if self._mqtt_worker is not None and self._mqtt_worker.isRunning():
                return
            self.btn_mqtt_sync.setEnabled(False)
            self.btn_mqtt_sync.setText("連線 EMQX MQTT 中…")
            worker = TaskWorker(self._mqtt_sync.start, pass_callbacks=False)
            self._mqtt_worker = worker

            def _done(res: object) -> None:
                ok, msg = res if isinstance(res, tuple) and len(res) == 2 else (False, "MQTT 連線異常")
                self.btn_mqtt_sync.setEnabled(True)
                if ok:
                    self.btn_mqtt_sync.setText("停止 MQTT 連線")
                    self._refresh_sync_badge()
                    self.status_message.emit(str(msg))
                else:
                    self.btn_mqtt_sync.blockSignals(True)
                    self.btn_mqtt_sync.setChecked(False)
                    self.btn_mqtt_sync.setText("啟動 MQTT 4G/5G 手機端")
                    self.btn_mqtt_sync.blockSignals(False)
                    self._refresh_sync_badge()
                    show_friendly_error(self, "無法啟動 MQTT 跨網同步", str(msg))

            def _err(err_msg: str) -> None:
                self.btn_mqtt_sync.setEnabled(True)
                self.btn_mqtt_sync.blockSignals(True)
                self.btn_mqtt_sync.setChecked(False)
                self.btn_mqtt_sync.setText("啟動 MQTT 4G/5G 手機端")
                self.btn_mqtt_sync.blockSignals(False)
                self._refresh_sync_badge()
                show_friendly_error(self, "無法啟動 MQTT 跨網同步", err_msg)

            worker.finished_ok.connect(_done)
            worker.failed.connect(_err)
            worker.start()
        else:
            self.stop_mqtt_sync()

    def stop_mqtt_sync(self) -> None:
        self._mqtt_sync.stop()
        self.btn_mqtt_sync.setEnabled(True)
        self.btn_mqtt_sync.blockSignals(True)
        self.btn_mqtt_sync.setChecked(False)
        self.btn_mqtt_sync.setText("啟動 MQTT 4G/5G 手機端")
        self.btn_mqtt_sync.blockSignals(False)
        self._refresh_sync_badge()

    def publish_mqtt_if_connected(self) -> None:
        if self._mqtt_sync.is_connected:
            try:
                self._mqtt_sync.publish_all_state()
            except Exception:
                pass

    def _on_copy_mqtt_mobile_url(self) -> None:
        cfg = self.service.config
        if not cfg.is_mqtt_configured:
            show_friendly_error(self, "尚未設定 MQTT", "請先在「系統設定 → 進階設定」填寫 EMQX Broker 網址與帳密。")
            return
        frag = urlencode({
            "b": cfg.mqtt_broker_host.strip(),
            "p": str(cfg.mqtt_ws_port or 8084),
            "u": cfg.mqtt_username.strip(),
            "w": cfg.mqtt_password.strip(),
            "c": (cfg.company_bind_code or "AIWORK88").strip().upper(),
        })
        repo = (cfg.update_repo or DEFAULT_UPDATE_REPO).strip().strip("/")
        if "/" in repo:
            owner, repo_name = repo.split("/", 1)
            base_url = f"https://{owner.lower()}.github.io/{repo_name}/mobile.html"
        else:
            base_url = "https://gintokiollos.github.io/AIWORK/mobile.html"
        url = f"{base_url}#{frag}"
        QApplication.clipboard().setText(url)
        self.status_message.emit("已複製 4G/5G MQTT 手機直連網址（傳給員工點開即自動綁定）！")

    def on_config_changed(self) -> None:
        self._refresh_sync_badge()
        if self._mqtt_sync.is_connected and self._mqtt_sync.needs_reconnect():
            self.stop_mqtt_sync()
            self.btn_mqtt_sync.setChecked(True)
            return
        self.publish_mqtt_if_connected()

    def on_refresh(self) -> None:
        self._refresh_sync_badge()
        prev_task = self._current_task()
        prev_id = prev_task.get("task_id") if prev_task else None
        tasks = self.service.db.list_field_dispatches(200)
        self.table.blockSignals(True)
        self.table.setRowCount(len(tasks))
        restored_row = -1
        for r, t in enumerate(tasks):
            if prev_id is not None and t.get("task_id") == prev_id:
                restored_row = r
            in_t = str(t.get("checkin_time") or "")
            out_t = str(t.get("checkout_time") or "")
            chk_txt = f"到場 {in_t[11:] or '-'} / 完工 {out_t[11:] or '-'}" if (in_t or out_t) else "尚未打卡"
            vals = [
                f"#{t['task_id']}",
                t["task_date"],
                t["time_slot"],
                t["site_name"],
                t["service_item"],
                t["assignee_name"],
                t["status"],
                chk_txt,
            ]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(str(v))
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, t)
                if c == 6:
                    if v == "已驗收通過":
                        it.setBackground(QColor("#DCFCE7"))
                        it.setForeground(QColor("#166534"))
                    elif v == "待驗收":
                        it.setBackground(QColor("#FEF3C7"))
                        it.setForeground(QColor("#92400E"))
                    elif v == "退回重做":
                        it.setBackground(QColor("#FEE2E2"))
                        it.setForeground(QColor("#991B1B"))
                self.table.setItem(r, c, it)
        if restored_row >= 0:
            self.table.selectRow(restored_row)
        elif prev_id is not None:
            self.table.clearSelection()
            self.table.setCurrentCell(-1, -1)
        self.table.blockSignals(False)
        self.emit_count_summary(f"外勤派班任務：{len(tasks)} 筆")
        if not tasks or (prev_id is not None and restored_row < 0):
            self._clear_detail_pane()
        elif restored_row >= 0:
            cur_t = tasks[restored_row]
            self.lbl_meta.setText(
                f"單號 #{cur_t['task_id']}｜{cur_t['site_name']}（{cur_t['assignee_name']}）\n"
                f"狀態：{cur_t['status']}｜同步：{cur_t.get('sync_state', '本機儲存')}"
            )
            if not self.note_edit.hasFocus():
                self.note_edit.setText(str(cur_t.get("supervisor_note") or ""))
            self._update_photo_tiles(cur_t)

    def _clear_detail_pane(self) -> None:
        self.lbl_meta.setText("點選左側任一派班單查看詳情與進行驗收。")
        self.note_edit.clear()
        self._update_photo_tiles(None)

    def _current_task(self) -> dict | None:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _on_row_selected(self, row: int) -> None:
        if row < 0:
            self._clear_detail_pane()
            return
        t = self._current_task()
        if not t:
            self._clear_detail_pane()
            return
        self.lbl_meta.setText(
            f"單號 #{t['task_id']}｜{t['site_name']}（{t['assignee_name']}）\n"
            f"狀態：{t['status']}｜同步：{t.get('sync_state', '本機儲存')}"
        )
        self.note_edit.setText(str(t.get("supervisor_note") or ""))
        self._update_photo_tiles(t)

    def on_load_sample_data(self) -> None:
        cnt = self.service.load_sample_data()
        self.on_refresh()
        self.publish_mqtt_if_connected()
        self.status_message.emit(f"已載入 {cnt} 筆清潔公司外勤派班範例。")

    def _on_new_dispatch(self) -> None:
        emps = self.service.db.list_hr_employees()
        names = [f"{e['name']}（{e.get('department', '')}）" for e in emps if e.get("status") != "離職"]
        dlg = _DispatchDialog(names, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.service.db.add_field_dispatch(dlg.get_data())
            self.on_refresh()
            self.publish_mqtt_if_connected()
            self.status_message.emit("已建立外勤派班任務。")

    def _on_upload_photo(self, kind: str) -> None:
        t = self._current_task()
        if not t:
            show_friendly_error(self, "未選取派班單", "請先在左側表格點選一筆派班任務。")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "選取員工打卡照片（可按 Ctrl/Shift 多選）", "", "圖片檔案 (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if not paths:
            return
        try:
            self.service.attach_checkin_photos(int(t["task_id"]), [Path(p) for p in paths], kind=kind)
        except Exception as exc:
            show_friendly_error(self, "上傳打卡照片失敗", str(exc))
            return
        self.on_refresh()
        self.publish_mqtt_if_connected()
        label = "到場" if kind == "checkin" else "完工"
        self.status_message.emit(f"已為派單 #{t['task_id']} 附上 {len(paths)} 張{label}打卡照片。")

    def _on_review(self, approved: bool) -> None:
        t = self._current_task()
        if not t:
            show_friendly_error(self, "未選取派班單", "請先點選一筆派班任務再進行驗收。")
            return
        _ok, msg = self.service.review_task(int(t["task_id"]), approved=approved, note=self.note_edit.text())
        self.on_refresh()
        self.publish_mqtt_if_connected()
        self.status_message.emit(msg)

    def _on_delete_dispatch(self) -> None:
        t = self._current_task()
        if not t:
            return
        if QMessageBox.question(self, "確認刪除", f"確定要刪除派單 #{t['task_id']} 嗎？") == QMessageBox.StandardButton.Yes:
            self.service.db.delete_field_dispatch(int(t["task_id"]))
            self.on_refresh()
            self.publish_mqtt_if_connected()

    def _on_export_report(self) -> None:
        xlsx_p, html_p = self.service.export_completion_report(get_exports_dir() / "dispatch")
        self._last_output_path = xlsx_p
        show_export_success_dialog(
            self,
            "驗收報告已匯出",
            "已產出外勤派班與照片打卡驗收報告（Excel + 網頁圖文版）。",
            xlsx_p,
            preview_file=html_p,
        )
