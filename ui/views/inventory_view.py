"""Module 10 View: Cleaning Supplies Inventory with Conversational Intake & Auto-Synced CSV."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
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

from services.inventory_service import InventoryService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    reveal_in_file_manager,
    show_friendly_error,
)


class _InventoryPhotoGalleryDialog(QDialog):
    """Lightbox viewer for permanent inventory proof photos (receipts, shelf stock, delivery)."""

    def __init__(self, item_name: str, paths: list[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._item_name = item_name
        self._paths = [p for p in paths if Path(p).exists()]
        self._idx = max(0, len(self._paths) - 1)  # show newest photo first
        self.resize(760, 580)

        lay = QVBoxLayout(self)
        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: #0F172A; border-radius: 8px; color: #CBD5E1;")
        lay.addWidget(self._img_lbl, 1)

        nav = QHBoxLayout()
        self._btn_prev = QPushButton("◀ 上一張")
        self._btn_prev.clicked.connect(self._prev)
        self._lbl_info = QLabel()
        self._lbl_info.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._btn_next = QPushButton("下一張 ▶")
        self._btn_next.clicked.connect(self._next)
        btn_dir = QPushButton("開啟照片資料夾")
        btn_dir.setProperty("ghost", True)
        btn_dir.clicked.connect(self._open_folder)
        nav.addWidget(self._btn_prev)
        nav.addWidget(self._lbl_info, 1)
        nav.addWidget(self._btn_next)
        nav.addWidget(btn_dir)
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

    def _open_folder(self) -> None:
        if self._paths:
            reveal_in_file_manager(self._paths[self._idx])

    def _render(self) -> None:
        if not self._paths:
            self.setWindowTitle(f"{self._item_name} — 照片")
            self._img_lbl.setText("目前尚無可讀取的照片。")
            self._lbl_info.setText("0 / 0")
            self._btn_prev.setEnabled(False)
            self._btn_next.setEnabled(False)
            return
        p = Path(self._paths[self._idx])
        self.setWindowTitle(f"{self._item_name} 照片（第 {self._idx + 1} / {len(self._paths)} 張）")
        pm = QPixmap(str(p))
        if not pm.isNull():
            self._img_lbl.setPixmap(
                pm.scaled(720, 490, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            )
        else:
            self._img_lbl.setText(f"無法預覽圖片：{p.name}")
        self._lbl_info.setText(f"第 {self._idx + 1} / {len(self._paths)} 張  ·  {p.name}")
        self._btn_prev.setEnabled(self._idx > 0)
        self._btn_next.setEnabled(self._idx < len(self._paths) - 1)


class InventoryView(BaseModuleView):
    """Conversational cleaning supplies inventory with live auto-synced CSV table & photo audit trail."""

    def __init__(self, service: InventoryService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self._pending_photos: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "清潔物資清點庫存：直接在下方對話框用白話輸入進貨、領用或盤點（例如「剛進貨 20 瓶漂白水、10 支拖把放總倉」或「皇朝大堂領用 3 瓶漂白水」），系統會自動入庫並即時更新 CSV 檔案！"
            )
        )

        # ---- Conversational Intake Bar ----
        chat_row = QHBoxLayout()
        chat_row.setSpacing(8)
        self.dialogue_edit = QLineEdit()
        self.dialogue_edit.setPlaceholderText(
            "直接輸入：進貨 20 瓶漂白水、15 支拖把放總倉 ／ 皇朝廣場領用 5 瓶漂白水 ／ 盤點垃圾袋剩 6 卷"
        )
        self.dialogue_edit.returnPressed.connect(self._on_submit_dialogue)
        self.btn_attach_pending = QPushButton("附照片…")
        self.btn_attach_pending.setProperty("ghost", True)
        self.btn_attach_pending.setToolTip("可先挑選單據／貨架／送貨照片，按下入庫時一併永久存檔")
        self.btn_attach_pending.clicked.connect(self._on_pick_pending_photos)
        self.btn_submit = QPushButton("AI 自動入庫並更新 CSV")
        self.btn_submit.setProperty("primary", True)
        self.btn_submit.clicked.connect(self._on_submit_dialogue)
        chat_row.addWidget(self.dialogue_edit, 1)
        chat_row.addWidget(self.btn_attach_pending, 0)
        chat_row.addWidget(self.btn_submit, 0)
        root.addLayout(chat_row)

        # Quick one-click example chips so cleaners/supervisors learn phrasing in 1 second
        inv_chips = QHBoxLayout()
        inv_chips.setSpacing(6)
        lbl_ic = QLabel("範例句型：")
        lbl_ic.setStyleSheet("color: #64748B; font-size: 8.5pt;")
        inv_chips.addWidget(lbl_ic)
        for c_lbl, c_txt in [
            ("+ 進貨入庫", "剛進貨 20 瓶漂白水、10 支拖把放總倉"),
            ("- 現場領用", "皇朝廣場領用 5 瓶漂白水"),
            ("盤點餘量", "盤點拖把剩 4 支"),
        ]:
            b = QPushButton(c_lbl)
            b.setProperty("ghost", True)
            b.setStyleSheet("font-size: 8.5pt; padding: 3px 10px; border-radius: 999px;")
            b.clicked.connect(lambda _c=False, t=c_txt: (self.dialogue_edit.setText(t), self.dialogue_edit.setFocus()))
            inv_chips.addWidget(b)
        inv_chips.addStretch()
        root.addLayout(inv_chips)

        # ---- Secondary Action Bar ----
        bar = FlowLayout(h_spacing=8, v_spacing=6)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("搜尋品名、分類或存放位置…")
        self.search_edit.setMinimumWidth(220)
        self.search_edit.textChanged.connect(self._apply_filter)
        bar.addWidget(self.search_edit)

        self.btn_import_photo = QPushButton("匯入照片…")
        self.btn_import_photo.setToolTip("為左側選中的物資匯入單據、貨架或現場照片（可多選）")
        self.btn_import_photo.clicked.connect(self._on_import_photos_for_selected)
        bar.addWidget(self.btn_import_photo)

        btn_open_csv = QPushButton("開啟即時 CSV 檔案")
        btn_open_csv.setProperty("teal", True)
        btn_open_csv.clicked.connect(self._on_open_csv)
        bar.addWidget(btn_open_csv)

        btn_more = QPushButton("⋯ 更多操作")
        btn_more.setProperty("ghost", True)
        menu = QMenu(self)
        menu.addAction("查看選取物資照片", self._on_view_selected_photos)
        menu.addAction("載入清潔物資範例（5 項）", self.on_load_sample_data)
        menu.addAction("刪除選取物資", self._on_delete_selected)
        btn_more.setMenu(menu)
        bar.addWidget(btn_more)

        self.lbl_csv_badge = QLabel()
        self.lbl_csv_badge.setObjectName("OnlineBadgeOn")
        bar.addWidget(self.lbl_csv_badge)
        root.addLayout(bar)

        # ---- 2-Pane Splitter: Stock Table + Recent Logs ----
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        self.table = QTableWidget(0, 8)
        configure_accessible_table(self.table)
        self.table.setHorizontalHeaderLabels(["品名", "分類", "現有庫存", "單位", "安全庫存", "存放位置", "狀態", "照片"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._on_view_selected_photos())
        self.splitter.addWidget(self.table)

        log_box = QGroupBox("進出庫與盤點流水紀錄")
        l_lay = QVBoxLayout(log_box)
        self.log_table = QTableWidget(0, 4)
        configure_accessible_table(self.log_table)
        self.log_table.setHorizontalHeaderLabels(["時間", "品名", "動作", "變動／餘額"])
        self.log_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.log_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        l_lay.addWidget(self.log_table, 1)
        self.splitter.addWidget(log_box)
        self.splitter.setSizes([760, 360])
        root.addWidget(self.splitter, 1)

        self.on_refresh()

    def on_refresh(self) -> None:
        items = self.service.list_items()
        q = self.search_edit.text().strip().lower()
        shown = [
            it for it in items
            if not q
            or q in str(it.get("name") or "").lower()
            or q in str(it.get("category") or "").lower()
            or q in str(it.get("location") or "").lower()
        ]
        self.table.setRowCount(len(shown))
        low_cnt = 0
        for r, it in enumerate(shown):
            qty = float(it.get("quantity") or 0)
            min_s = float(it.get("min_stock") or 5)
            is_low = qty <= min_s
            if is_low:
                low_cnt += 1
            photos = self.service.get_item_photos(it)
            photo_txt = f"{len(photos)} 張（雙擊查看）" if photos else "無"
            vals = [
                str(it.get("name") or ""),
                str(it.get("category") or ""),
                f"{qty:g}",
                str(it.get("unit") or ""),
                f"{min_s:g}",
                str(it.get("location") or ""),
                "庫存偏低" if is_low else "正常",
                photo_txt,
            ]
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if c == 0:
                    cell.setData(Qt.ItemDataRole.UserRole, it)
                if c == 6:
                    if is_low:
                        cell.setBackground(QColor("#FEE2E2"))
                        cell.setForeground(QColor("#991B1B"))
                    else:
                        cell.setBackground(QColor("#DCFCE7"))
                        cell.setForeground(QColor("#166534"))
                elif c == 7 and photos:
                    cell.setForeground(QColor("#0F766E"))
                self.table.setItem(r, c, cell)

        logs = self.service.list_logs(50)
        self.log_table.setRowCount(len(logs))
        for r, lg in enumerate(logs):
            ts = str(lg.get("created_at") or "")[5:16].replace("T", " ")
            delta = float(lg.get("delta") or 0)
            sign = "+" if delta > 0 else ""
            after_q = float(lg.get("after_qty") or 0)
            row_vals = [
                ts,
                str(lg.get("item_name") or ""),
                str(lg.get("action") or ""),
                f"{sign}{delta:g} → 餘 {after_q:g}",
            ]
            for c, v in enumerate(row_vals):
                self.log_table.setItem(r, c, QTableWidgetItem(v))

        self.lbl_csv_badge.setText(f"CSV 自動同步：{self.service.csv_path.name}（共 {len(items)} 項，偏低 {low_cnt} 項）")
        self.emit_count_summary(f"清潔物資：{len(items)} 項（庫存偏低 {low_cnt} 項）")

    def _apply_filter(self) -> None:
        self.on_refresh()

    def _on_submit_dialogue(self) -> None:
        text = self.dialogue_edit.text().strip()
        if not text:
            show_friendly_error(self, "尚未輸入內容", "請輸入進貨、領用或盤點訊息，例如：「進貨 20 瓶漂白水放總倉」。")
            return
        self.btn_submit.setEnabled(False)
        self.btn_submit.setText("自動入庫中…")

        pending_copy = list(self._pending_photos)

        def _done(res: object) -> None:
            self.btn_submit.setEnabled(True)
            self.btn_submit.setText("AI 自動入庫並更新 CSV")
            if isinstance(res, tuple) and len(res) == 3:
                updated, _csv_p, msg = res
                if updated:
                    self.dialogue_edit.clear()
                    self._pending_photos.clear()
                    self.btn_attach_pending.setText("附照片…")
                    self.on_refresh()
                    self.status_message.emit(str(msg))
                else:
                    show_friendly_error(self, "無法辨識物資", str(msg))

        def _err(msg: str) -> None:
            self.btn_submit.setEnabled(True)
            self.btn_submit.setText("AI 自動入庫並更新 CSV")
            show_friendly_error(self, "入庫失敗", msg)

        def _cancelled() -> None:
            self.btn_submit.setEnabled(True)
            self.btn_submit.setText("AI 自動入庫並更新 CSV")
            self.status_message.emit("已取消物資入庫操作。")

        self.run_in_background(
            self.service.process_dialogue,
            text,
            photo_paths=pending_copy or None,
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
            on_cancel=_cancelled,
        )

    def _on_pick_pending_photos(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選擇隨本次入庫／盤點附加的照片（可多選）",
            "",
            "圖片檔案 (*.jpg *.jpeg *.png *.webp *.bmp);;所有檔案 (*.*)",
        )
        if files:
            self._pending_photos = list(files)
            self.btn_attach_pending.setText(f"附照片 ({len(files)})")
            self.status_message.emit(f"已附加 {len(files)} 張照片，送出入庫後將自動永久歸檔。")

    def _selected_record(self) -> Optional[dict]:
        row = self.table.currentRow()
        if row < 0:
            return None
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _on_import_photos_for_selected(self) -> None:
        rec = self._selected_record()
        if not rec:
            show_friendly_error(self, "請先選取物資", "請先在左側庫存表中點選一筆物資，再點「匯入照片…」。")
            return
        files, _ = QFileDialog.getOpenFileNames(
            self,
            f"為「{rec['name']}」匯入照片（可多選）",
            "",
            "圖片檔案 (*.jpg *.jpeg *.png *.webp *.bmp);;所有檔案 (*.*)",
        )
        if not files:
            return
        self.btn_import_photo.setEnabled(False)
        self.btn_import_photo.setText("匯入中…")

        def _done(res: object) -> None:
            self.btn_import_photo.setEnabled(True)
            self.btn_import_photo.setText("匯入照片…")
            if isinstance(res, tuple) and len(res) == 2:
                saved, _csv_p = res
                self.on_refresh()
                total = len(self.service.get_item_photos(saved))
                self.status_message.emit(f"已為「{saved['name']}」匯入 {len(files)} 張照片（累計 {total} 張）並同步 CSV。")

        def _err(msg: str) -> None:
            self.btn_import_photo.setEnabled(True)
            self.btn_import_photo.setText("匯入照片…")
            show_friendly_error(self, "匯入照片失敗", msg)

        def _photo_cancelled() -> None:
            self.btn_import_photo.setEnabled(True)
            self.btn_import_photo.setText("匯入照片…")
            self.status_message.emit("已取消匯入照片。")

        self.run_in_background(
            self.service.attach_photos,
            int(rec["item_id"]),
            files,
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
            on_cancel=_photo_cancelled,
        )

    def _on_view_selected_photos(self) -> None:
        rec = self._selected_record()
        if not rec:
            return
        photos = self.service.get_item_photos(rec)
        if not photos:
            show_friendly_error(self, "尚無照片", f"物資「{rec['name']}」目前還沒有照片，可點上方「匯入照片…」補傳。")
            return
        dlg = _InventoryPhotoGalleryDialog(str(rec.get("name") or "物資"), photos, parent=self)
        dlg.exec()

    def _on_open_csv(self) -> None:
        p = self.service.sync_csv()
        reveal_in_file_manager(p)
        self.status_message.emit(f"已開啟物資 CSV 位置：{p}")

    def on_load_sample_data(self) -> None:
        self.service.load_sample_data()
        self.on_refresh()
        self.status_message.emit("已載入 5 項清潔物資範例並同步 CSV。")

    def _on_delete_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            return
        it = self.table.item(row, 0)
        rec = it.data(Qt.ItemDataRole.UserRole) if it else None
        if not rec:
            return
        if QMessageBox.question(self, "確認刪除", f"確定要移除物資「{rec['name']}」嗎？") == QMessageBox.StandardButton.Yes:
            self.service.delete_item(int(rec["item_id"]))
            self.on_refresh()
