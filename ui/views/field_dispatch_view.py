"""Module 8 View: Field Dispatch, Shift Scheduling & Worker Photo Check-in (with reserved Server/Domain sync hooks)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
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

from core.lan_mobile_server import LanMobileServer
from core.paths import get_exports_dir
from core.sanitize import is_safe_http_url
from services.field_dispatch import FieldDispatchService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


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
    """Clean 2-pane + collapsible photo proof drawer for cleaning/field dispatch & check-ins."""

    def __init__(self, service: FieldDispatchService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self._lan_server = LanMobileServer(self.service.db, self.service.config, port=8765)
        self._lan_poll_timer = QTimer(self)
        self._lan_poll_timer.setInterval(4000)
        self._lan_poll_timer.timeout.connect(self.on_refresh)

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "外勤派班與照片打卡：建立清潔／外勤派班單，本機直接匯入員工到場／完工照片並由主管驗收；已預留 Server／域名 API 接口，日後填入網址即可對接員工手機端。"
            )
        )

        # ---- Top Bar: Single Primary CTA + Overflow + Server Sync Status Badge ----
        bar = FlowLayout(h_spacing=8, v_spacing=6)

        btn_new = QPushButton("新增派班任務")
        btn_new.setProperty("primary", True)
        btn_new.clicked.connect(self._on_new_dispatch)
        bar.addWidget(btn_new)

        btn_checkin = QPushButton("上傳到場打卡照…")
        btn_checkin.clicked.connect(lambda: self._on_upload_photo("checkin"))
        bar.addWidget(btn_checkin)

        btn_checkout = QPushButton("上傳完工打卡照…")
        btn_checkout.clicked.connect(lambda: self._on_upload_photo("checkout"))
        bar.addWidget(btn_checkout)

        self.btn_lan_server = QPushButton("啟動同 Wi-Fi 手機端")
        self.btn_lan_server.setCheckable(True)
        self.btn_lan_server.setProperty("teal", True)
        self.btn_lan_server.setToolTip("啟動本機區域網路服務，讓同一 Wi-Fi 的 iPhone / Android 手機直接開啟網頁拍照打卡與請假")
        self.btn_lan_server.toggled.connect(self._on_toggle_lan_server)
        bar.addWidget(self.btn_lan_server)

        btn_more = QPushButton("⋯ 更多與伺服器同步")
        btn_more.setProperty("ghost", True)
        menu = QMenu(self)
        menu.addAction("載入清潔公司範例派班", self.on_load_sample_data)
        menu.addAction("複製同 Wi-Fi 手機打卡網址", self._on_copy_lan_url)
        menu.addAction("在本機瀏覽器預覽手機版畫面", self._on_open_lan_browser)
        menu.addAction("匯出客戶完工驗收報告 (Excel + 網頁)", self._on_export_report)
        menu.addSeparator()
        menu.addAction("測試遠端同步伺服器連線 (API Health)", self._on_test_sync)
        menu.addAction("推送待出發派班至員工手機端 (POST /dispatch/push)", self._on_push_server)
        menu.addAction("從伺服器拉取員工手機打卡 (GET /checkin/pull)", self._on_pull_server)
        menu.addSeparator()
        menu.addAction("刪除選取派班單", self._on_delete_dispatch)
        btn_more.setMenu(menu)
        bar.addWidget(btn_more)

        self.sync_badge = QLabel()
        bar.addWidget(self.sync_badge)

        self.btn_toggle_right = QPushButton("收合打卡預覽")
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

        # Right collapsible photo proof & supervisor sign-off pane
        self.right_pane = QGroupBox("打卡照片與主管驗收")
        r_lay = QVBoxLayout(self.right_pane)
        r_lay.setSpacing(8)

        self.lbl_meta = QLabel("點選左側任一派班單查看打卡照片與進行驗收。")
        self.lbl_meta.setWordWrap(True)
        r_lay.addWidget(self.lbl_meta)

        r_lay.addWidget(QLabel("到場打卡照："))
        self.img_checkin = QLabel("尚未上傳到場照片")
        self.img_checkin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_checkin.setMinimumHeight(130)
        self.img_checkin.setStyleSheet("border: 1px dashed #94A3B8; border-radius: 6px; color: #64748B;")
        r_lay.addWidget(self.img_checkin)

        r_lay.addWidget(QLabel("完工驗收照："))
        self.img_checkout = QLabel("尚未上傳完工照片")
        self.img_checkout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_checkout.setMinimumHeight(130)
        self.img_checkout.setStyleSheet("border: 1px dashed #94A3B8; border-radius: 6px; color: #64748B;")
        r_lay.addWidget(self.img_checkout)

        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("輸入主管驗收備註（選填）…")
        r_lay.addWidget(self.note_edit)

        rev_row = QHBoxLayout()
        btn_ok = QPushButton("主管驗收通過")
        btn_ok.setProperty("teal", True)
        btn_ok.clicked.connect(lambda: self._on_review(True))
        btn_redo = QPushButton("退回重做")
        btn_redo.setProperty("danger", True)
        btn_redo.clicked.connect(lambda: self._on_review(False))
        rev_row.addWidget(btn_ok)
        rev_row.addWidget(btn_redo)
        r_lay.addLayout(rev_row)
        r_lay.addStretch(1)

        self.splitter.addWidget(self.right_pane)
        self.splitter.setSizes([760, 340])
        root.addWidget(self.splitter, 1)

        self.on_refresh()

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合打卡預覽" if show else "顯示打卡預覽")

    def _refresh_sync_badge(self) -> None:
        if self._lan_server.is_running:
            self.sync_badge.setObjectName("OnlineBadgeOn")
            code = self.service.config.company_bind_code or "AIWORK88"
            self.sync_badge.setText(f"手機網址：{self._lan_server.lan_url} ｜ 綁定碼：{code}")
        elif self.service.sync_client.is_configured:
            self.sync_badge.setObjectName("OnlineBadgeOn")
            self.sync_badge.setText(f"遠端同步已設定：{self.service.sync_client.base_url}")
        else:
            self.sync_badge.setObjectName("OnlineBadgeOff")
            self.sync_badge.setText("未開啟手機服務（按綠色按鈕啟動同 Wi-Fi 打卡）")
        self.sync_badge.style().unpolish(self.sync_badge)
        self.sync_badge.style().polish(self.sync_badge)

    def _on_toggle_lan_server(self, checked: bool) -> None:
        if checked:
            try:
                url = self._lan_server.start()
                self._lan_poll_timer.start()
                self.btn_lan_server.setText("停止手機打卡服務")
                self._refresh_sync_badge()
                self.status_message.emit(f"已啟動同 Wi-Fi 手機端：{url}（手機連同一 Wi-Fi 開啟瀏覽器輸入此網址即可拍照打卡與請假）")
            except Exception as exc:
                self.btn_lan_server.blockSignals(True)
                self.btn_lan_server.setChecked(False)
                self.btn_lan_server.blockSignals(False)
                show_friendly_error(self, "無法啟動手機服務", f"連接埠 8765 可能已被佔用或遭防火牆攔截：{exc}")
        else:
            self.stop_lan_server()

    def stop_lan_server(self) -> None:
        self._lan_poll_timer.stop()
        self._lan_server.stop()
        self.btn_lan_server.blockSignals(True)
        self.btn_lan_server.setChecked(False)
        self.btn_lan_server.setText("啟動同 Wi-Fi 手機端")
        self.btn_lan_server.blockSignals(False)
        self._refresh_sync_badge()

    def _on_copy_lan_url(self) -> None:
        if not self._lan_server.is_running:
            self.btn_lan_server.setChecked(True)
        if not self._lan_server.is_running:
            return
        url = self._lan_server.lan_url
        QApplication.clipboard().setText(url)
        self.status_message.emit(f"已複製手機打卡網址：{url}")

    def _on_open_lan_browser(self) -> None:
        if not self._lan_server.is_running:
            self.btn_lan_server.setChecked(True)
        if not self._lan_server.is_running:
            return
        QDesktopServices.openUrl(QUrl(self._lan_server.local_url))

    def on_config_changed(self) -> None:
        self._refresh_sync_badge()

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
            self._show_photo(self.img_checkin, cur_t.get("checkin_photo", ""), "尚未上傳到場照片")
            self._show_photo(self.img_checkout, cur_t.get("checkout_photo", ""), "尚未上傳完工照片")

    def _clear_detail_pane(self) -> None:
        self.lbl_meta.setText("點選左側任一派班單查看打卡照片與進行驗收。")
        self.note_edit.clear()
        self._show_photo(self.img_checkin, "", "尚未上傳到場照片")
        self._show_photo(self.img_checkout, "", "尚未上傳完工照片")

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
        self._show_photo(self.img_checkin, t.get("checkin_photo", ""), "尚未上傳到場照片")
        self._show_photo(self.img_checkout, t.get("checkout_photo", ""), "尚未上傳完工照片")

    def _show_photo(self, lbl: QLabel, path_str: str, empty_text: str) -> None:
        raw = str(path_str or "").strip()
        if not raw:
            lbl.setPixmap(QPixmap())
            lbl.setText(empty_text)
            return
        if is_safe_http_url(raw):
            lbl.setPixmap(QPixmap())
            lbl.setText("雲端打卡照片（匯出報告可檢視）")
            return
        if "\x00" not in raw:
            try:
                p = Path(raw)
                if p.exists() and p.is_file():
                    pm = QPixmap(str(p))
                    if not pm.isNull():
                        lbl.setPixmap(pm.scaled(280, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
                        return
            except (OSError, ValueError):
                pass
        lbl.setPixmap(QPixmap())
        lbl.setText(empty_text)

    def on_load_sample_data(self) -> None:
        cnt = self.service.load_sample_data()
        self.on_refresh()
        self.status_message.emit(f"已載入 {cnt} 筆清潔公司外勤派班範例。")

    def _on_new_dispatch(self) -> None:
        emps = self.service.db.list_hr_employees()
        names = [f"{e['name']}（{e.get('department', '')}）" for e in emps if e.get("status") != "離職"]
        dlg = _DispatchDialog(names, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.service.db.add_field_dispatch(dlg.get_data())
            self.on_refresh()
            self.status_message.emit("已建立外勤派班任務。")

    def _on_upload_photo(self, kind: str) -> None:
        t = self._current_task()
        if not t:
            show_friendly_error(self, "未選取派班單", "請先在左側表格點選一筆派班任務。")
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "選取員工打卡照片", "", "圖片檔案 (*.jpg *.jpeg *.png *.webp *.bmp)"
        )
        if not path:
            return
        try:
            self.service.attach_checkin_photo(int(t["task_id"]), Path(path), kind=kind)
        except Exception as exc:
            show_friendly_error(self, "上傳打卡照片失敗", str(exc))
            return
        self.on_refresh()
        self.status_message.emit(f"已為派單 #{t['task_id']} 附上{'到場' if kind == 'checkin' else '完工'}打卡照片。")

    def _on_review(self, approved: bool) -> None:
        t = self._current_task()
        if not t:
            show_friendly_error(self, "未選取派班單", "請先點選一筆派班任務再進行驗收。")
            return
        res = self.service.review_task(int(t["task_id"]), approved=approved, note=self.note_edit.text())
        self.on_refresh()
        self.status_message.emit(res.message)

    def _on_delete_dispatch(self) -> None:
        t = self._current_task()
        if not t:
            return
        if QMessageBox.question(self, "確認刪除", f"確定要刪除派單 #{t['task_id']} 嗎？") == QMessageBox.StandardButton.Yes:
            self.service.db.delete_field_dispatch(int(t["task_id"]))
            self.on_refresh()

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

    def _on_test_sync(self) -> None:
        res = self.service.sync_client.health_check()
        if res.ok:
            QMessageBox.information(self, "同步伺服器連線正常", res.message)
        else:
            QMessageBox.information(self, "遠端同步接口狀態", res.message)

    def _on_push_server(self) -> None:
        res = self.service.push_pending_to_server()
        self.on_refresh()
        QMessageBox.information(self, "推送派班至員工端", res.message)

    def _on_pull_server(self) -> None:
        res = self.service.pull_remote_checkins()
        self.on_refresh()
        QMessageBox.information(self, "拉取手機端打卡", res.message)
