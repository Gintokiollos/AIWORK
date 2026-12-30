"""Module 4 View: Company Quote Generator with deterministic pricing & red-flag human review."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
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
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.paths import get_exports_dir, get_test_data_dir
from core.sanitize import safe_float
from services.quote_generator import QuoteDraft, QuoteGeneratorService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    CollapsibleSection,
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class _SmartQuoteDropZone(QFrame):
    """Single drag-and-drop zone accepting ANY user file (quote template, pricelist, inquiry, or manual)."""

    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setObjectName("SmartDropZone")
        self.setStyleSheet(
            "QFrame#SmartDropZone { background: #F4FAE9; border: 1.5px dashed #65A30D; border-radius: 10px; }"
            "QFrame#SmartDropZone:hover { background: #ECF7D8; border-color: #4D7C0F; }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 14, 8)
        lay.setSpacing(10)

        self.lbl_text = QLabel(
            "直接把任何手頭資料拖進這裡（舊報價單範本、價目表、客戶詢價或產品手冊皆可），AI 自動辨識並套用！"
        )
        self.lbl_text.setWordWrap(True)
        self.lbl_text.setStyleSheet("color: #3F6212; font-weight: 600; font-size: 9.5pt;")
        lay.addWidget(self.lbl_text, 1)

        self.btn_pick = QPushButton("一鍵投入手頭資料…")
        self.btn_pick.setProperty("teal", True)
        self.btn_pick.clicked.connect(self._on_pick)
        lay.addWidget(self.btn_pick, 0)

    def _on_pick(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選擇任意手頭資料（報價單範本 / 價目表 / 客戶詢價 / 產品手冊，可多選）",
            "",
            "常見文件 (*.docx *.doc *.xlsx *.csv *.pdf *.txt *.md);;所有檔案 (*.*)",
        )
        if files:
            self.files_dropped.emit(files)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()


class QuoteGeneratorView(BaseModuleView):
    """Master-Detail desktop workspace for quote requirement parsing, manual item edits, and deterministic pricing."""

    def __init__(
        self,
        service: QuoteGeneratorService,
        kb_service: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.kb_service = kb_service
        self.raw_items: List[Dict[str, Any]] = []
        self.current_draft: QuoteDraft | None = None
        self._updating_table = False

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "最簡單玩法：直接把手頭資料（舊報價單、價目表、客戶詢價）拖進下方綠色框，AI 自動辨識分類並完成設定 → 核對明細 → 一鍵匯出報價單！"
            )
        )

        # ---- 1-Stop Smart Material Drop Zone ----
        self.smart_drop_zone = _SmartQuoteDropZone()
        self.smart_drop_zone.files_dropped.connect(self._on_smart_files_dropped)
        root.addWidget(self.smart_drop_zone)

        # Compact single-row customer & action bar
        top = FlowLayout(h_spacing=8, v_spacing=6)
        top.addWidget(QLabel("客戶："))
        self.customer_edit = QLineEdit()
        self.customer_edit.setMinimumWidth(145)
        self.customer_edit.setPlaceholderText("輸入客戶公司名稱")
        self.customer_edit.editingFinished.connect(self._sync_draft_metadata)
        top.addWidget(self.customer_edit)

        top.addWidget(QLabel("專案："))
        self.project_edit = QLineEdit()
        self.project_edit.setMinimumWidth(165)
        self.project_edit.setPlaceholderText("例如：大樓系統建置報價")
        self.project_edit.editingFinished.connect(self._sync_draft_metadata)
        top.addWidget(self.project_edit)

        self.btn_export_docx = QPushButton("依範本匯出報價單")
        self.btn_export_docx.setToolTip("若已指定參考範本（.docx / .xlsx），將保留原版面自動填入；未指定則產出標準 Word 報價單")
        self.btn_export_docx.setEnabled(False)
        self.btn_export_docx.clicked.connect(self._on_export_docx)
        top.addWidget(self.btn_export_docx)

        self.btn_more = QPushButton("⋯ 更多")
        self.btn_more.setProperty("ghost", True)
        more_menu = QMenu(self)
        more_menu.addAction("匯入價目表 (CSV/Excel/Word)…", self.on_import_action)
        more_menu.addAction("選擇參考報價單範本…", self._on_pick_quote_template)
        more_menu.addAction("恢復通用報價單格式", self._on_clear_quote_template)
        more_menu.addAction("下載空白價目表 (CSV)", self._on_export_blank_pricelist)
        more_menu.addSeparator()
        more_menu.addAction("查看歷史報價…", self._on_show_history)
        more_menu.addAction("匯出 Excel + 網頁報價單", self.on_export_action)
        more_menu.addAction("一鍵產出客戶方案書", self._on_generate_proposal)
        self.btn_more.setMenu(more_menu)
        top.addWidget(self.btn_more)

        self.btn_toggle_right = QPushButton("顯示金額彙總")
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(False)
        self.btn_toggle_right.setProperty("ghost", True)
        self.btn_toggle_right.toggled.connect(self._toggle_right_pane)
        top.addWidget(self.btn_toggle_right)
        root.addLayout(top)

        # Collapsible template & pricing options (hidden by default)
        self.tpl_section = CollapsibleSection("範本與匯率設定", expanded=False)
        tpl_row = FlowLayout(h_spacing=8, v_spacing=6)
        tpl_row.addWidget(QLabel("參考範本："))
        self.template_path_edit = QLineEdit(self.service.config.quote_template_path)
        self.template_path_edit.setMinimumWidth(220)
        self.template_path_edit.setPlaceholderText("未指定（使用通用標準格式）")
        self.template_path_edit.setReadOnly(True)
        tpl_row.addWidget(self.template_path_edit)

        tpl_row.addWidget(QLabel("有效天數："))
        self.valid_days_spin = QSpinBox()
        self.valid_days_spin.setRange(1, 180)
        self.valid_days_spin.setValue(15)
        self.valid_days_spin.valueChanged.connect(lambda _: self._sync_draft_metadata())
        tpl_row.addWidget(self.valid_days_spin)

        self.fx_check = QCheckBox("自動匯率換算")
        self.fx_check.setToolTip("當價目表品項幣別（如 MOP/USD）與報價幣別不同時，自動依確定性匯率換算")
        self.fx_check.setChecked(True)
        self.fx_check.toggled.connect(lambda _: self._recalculate() if self.raw_items else None)
        tpl_row.addWidget(self.fx_check)

        self.btn_export = QPushButton("匯出 Excel + 網頁")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.on_export_action)
        self.btn_proposal = QPushButton("一鍵產出客戶方案書")
        self.btn_proposal.setEnabled(False)
        self.btn_proposal.clicked.connect(self._on_generate_proposal)
        tpl_row.addWidget(self.btn_export)
        tpl_row.addWidget(self.btn_proposal)
        self.tpl_section.content_layout.addLayout(tpl_row)
        root.addWidget(self.tpl_section)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: Customer plain-text requirement & manual add from catalog
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        req_lbl = QLabel("貼上客戶詢價需求（金額一律由程式精算）：")
        req_lbl.setWordWrap(True)
        left_lay.addWidget(req_lbl)
        self.req_text = QTextEdit()
        self.req_text.setPlaceholderText("例如：我們需要多合一室內空氣品質監測器 5台，IOT智能邏輯控制系統 2台 折扣10%...")
        left_lay.addWidget(self.req_text, 1)

        btn_parse = QPushButton("解析需求並計算報價")
        btn_parse.setProperty("primary", True)
        btn_parse.clicked.connect(self.on_run_action)
        left_lay.addWidget(btn_parse)

        manual_grp = QGroupBox("從公司價目表挑選品項（新增或替換紅底列）")
        m_lay = QVBoxLayout(manual_grp)
        self.catalog_combo = QComboBox()
        self.catalog_combo.setMinimumContentsLength(10)
        self.catalog_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        m_lay.addWidget(self.catalog_combo)
        m_row = QHBoxLayout()
        m_row.addWidget(QLabel("數量："))
        self.manual_qty = QSpinBox()
        self.manual_qty.setRange(1, 9999)
        self.manual_qty.setValue(1)
        m_row.addWidget(self.manual_qty)
        btn_add_item = QPushButton("新增一列")
        btn_add_item.clicked.connect(self._on_add_manual_item)
        m_row.addWidget(btn_add_item)
        m_lay.addLayout(m_row)

        btn_replace_item = QPushButton("用上方品項替換目前選取的紅底列")
        btn_replace_item.setToolTip("先點選中間表格裡的紅底「查無品項」那一列，再按此按鈕直接替換")
        btn_replace_item.clicked.connect(self._on_replace_selected_row)
        m_lay.addWidget(btn_replace_item)
        left_lay.addWidget(manual_grp)
        self.splitter.addWidget(left)

        # Middle pane: Editable quote line-item table
        mid = QWidget()
        mid_lay = QVBoxLayout(mid)
        mid_lay.setContentsMargins(0, 0, 0, 0)
        mid_lbl = QLabel("報價明細（紅底＝查無品項；折扣率% 填 10 即減 10%；雙擊數量／折扣即時重算）")
        mid_lbl.setWordWrap(True)
        mid_lay.addWidget(mid_lbl)
        self.table = QTableWidget(0, 6)
        configure_accessible_table(self.table)
        self.table.setWordWrap(True)
        self.table.setHorizontalHeaderLabels(
            ["品項名稱", "狀態", "數量", "單價", "折扣率(%)", "含稅小計"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self._apply_table_widths(11)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.itemChanged.connect(self._on_cell_edited)
        mid_lay.addWidget(self.table, 1)

        tbl_btns = FlowLayout(h_spacing=6, v_spacing=4)
        btn_custom_fee = QPushButton("新增自訂服務／費用…")
        btn_custom_fee.setToolTip("手動輸入安裝費、運費等非價目表服務費用（由人工輸入單價，絕不交由 AI 猜測）")
        btn_custom_fee.clicked.connect(self._on_add_custom_item)
        btn_del_row = QPushButton("刪除選取列")
        btn_del_row.clicked.connect(self._on_delete_row)
        btn_recalc = QPushButton("重新計價")
        btn_recalc.clicked.connect(self._recalculate)
        tbl_btns.addWidget(btn_custom_fee)
        tbl_btns.addWidget(btn_del_row)
        tbl_btns.addWidget(btn_recalc)
        mid_lay.addLayout(tbl_btns)
        self.splitter.addWidget(mid)

        # Right pane: Deterministic totals & audit warnings
        right = QGroupBox("報價金額彙總（報價草稿－待審核）")
        r_form = QFormLayout(right)
        self.lbl_quote_no = QLabel("-")
        self.lbl_subtotal = QLabel("0.00")
        self.lbl_discount = QLabel("0.00")
        self.lbl_net = QLabel("0.00")
        self.lbl_tax = QLabel("0.00")
        self.lbl_grand = QLabel("0.00")
        self.lbl_grand.setObjectName("GrandTotalLabel")
        self.warn_box = QTextEdit()
        self.warn_box.setReadOnly(True)

        r_form.addRow("報價單號：", self.lbl_quote_no)
        r_form.addRow("原價合計（未打折）：", self.lbl_subtotal)
        r_form.addRow("折扣減免：", self.lbl_discount)
        r_form.addRow("稅前小計（未加稅）：", self.lbl_net)
        r_form.addRow("營業稅額：", self.lbl_tax)
        r_form.addRow("應付總金額（含稅）：", self.lbl_grand)
        r_form.addRow("審核提醒：", self.warn_box)
        self.right_pane = right
        self.right_pane.setVisible(False)
        self.splitter.addWidget(self.right_pane)

        self.splitter.setSizes([285, 760, 310])
        for i in range(self.splitter.count()):
            self.splitter.widget(i).setMinimumWidth(150)
        root.addWidget(self.splitter, 1)
        self.refresh_catalog()

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合金額彙總" if show else "顯示金額彙總")
        if show:
            self.splitter.setSizes([255, 620, 310])

    def _apply_table_widths(self, font_pt: int) -> None:
        scale = max(1.0, font_pt / 11.0)
        widths = [215, 76, 58, 96, 86, 118]
        for idx, w in enumerate(widths):
            self.table.setColumnWidth(idx, int(w * scale))
        self.table.resizeRowsToContents()

    def on_font_changed(self, font_pt: int) -> None:
        self._apply_table_widths(font_pt)

    def on_config_changed(self) -> None:
        self.refresh_catalog()
        if self.raw_items:
            self._recalculate()
        elif self.current_draft is not None:
            self.current_draft.currency = self.service.config.default_currency or "HKD"
            self.current_draft.company_name = self.service.config.company_name
            self._render_draft(self.current_draft)

    def reset_layout(self) -> None:
        self.splitter.setSizes([255, 675, 310])

    def refresh_catalog(self) -> None:
        self.catalog_combo.clear()
        products = self.service.db.list_products(include_inactive=True)
        for p in products:
            tag = "" if p["status"] == "active" else " [停售]"
            cur_tag = f" {p['currency']}" if p.get("currency") else ""
            self.catalog_combo.addItem(
                f"{p['name']} [{p['sku']}] ({p['unit_price']:,.0f}{cur_tag}){tag}",
                p["sku"],
            )
            self.catalog_combo.setItemData(
                self.catalog_combo.count() - 1,
                f"{p['sku']} | {p['name']} | 單價 {p['unit_price']:,.0f} | 折扣上限 {p['max_discount']*100:.0f}%",
                Qt.ItemDataRole.ToolTipRole,
            )
        self.emit_count_summary(f"價目表品項：{len(products)} 筆")

    def on_refresh(self) -> None:
        self.refresh_catalog()

    def _on_pick_quote_template(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            "選擇公司參考報價單範本（Word 或 Excel）",
            "",
            "報價單範本 (*.docx *.doc *.xlsx);;Word 報價單 (*.docx *.doc);;Excel 報價單 (*.xlsx)",
        )
        if not path:
            return
        self.template_path_edit.setText(path)
        self.template_path_edit.setCursorPosition(0)
        self.service.config.quote_template_path = path
        self.service.config.save_to_env()
        self.status_message.emit(f"已設定參考報價單範本：{Path(path).name}")

    def _on_clear_quote_template(self) -> None:
        self.template_path_edit.clear()
        self.service.config.quote_template_path = ""
        self.service.config.save_to_env()
        self.status_message.emit("已清除自訂範本，將使用通用標準報價單格式。")

    def _on_export_blank_pricelist(self) -> None:
        path, _ = QFileDialog.getSaveFileName(
            self,
            "儲存空白價目表範本 (CSV)",
            str(get_exports_dir("quotes") / "標準價目表範本.csv"),
            "CSV 檔案 (*.csv)",
        )
        if not path:
            return
        out = self.service.export_blank_pricelist_template(path)
        self.status_message.emit(f"已匯出空白價目表範本：{out.name}")
        show_export_success_dialog(
            self,
            "空白價目表範本已儲存",
            f"請用 Excel 開啟填寫貴司產品資料後，再點「匯入價目表」匯入。\n檔案位置：{out}",
            primary_file=out,
        )

    def on_import_action(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "匯入產品價目表（CSV / Excel / Word 參考報價單）",
            "",
            "支援格式 (*.csv *.xlsx *.docx *.doc);;CSV 檔案 (*.csv);;Excel 價目表 (*.xlsx);;Word 報價單 (*.docx *.doc)",
        )
        if not file_path:
            return
        try:
            low = file_path.lower()
            if low.endswith((".docx", ".doc")):
                cnt = self._import_docx_with_preview(file_path)
                if cnt < 0:
                    return
            elif low.endswith(".xlsx"):
                cnt = self.service.import_products_excel(file_path)
            else:
                cnt = self.service.import_products_csv(file_path)
            self.refresh_catalog()
            self.status_message.emit(f"已匯入 {cnt} 筆產品價目資料。")
        except Exception as exc:
            show_friendly_error(
                self,
                "匯入價目表失敗",
                str(exc),
                "請確認檔案含有品名／單價欄位，或先點「下載空白價目表 (CSV)」參考欄位格式。",
            )

    def _import_docx_with_preview(self, file_path: str) -> int:
        preview = self.service.preview_products_docx(file_path)
        price_cols = preview["price_columns"]
        if not price_cols or not preview["products"]:
            return self.service.import_products_docx(file_path)

        needs_dialog = (
            len(price_cols) > 1
            or bool(preview["conflicts"])
            or bool(preview["warnings"])
        )
        if not needs_dialog:
            return self.service.db.upsert_products(preview["products"])

        dlg = QDialog(self)
        dlg.setWindowTitle("確認 Word 報價表價格欄位與匯入內容")
        dlg.resize(620, 420)
        lay = QVBoxLayout(dlg)
        lay.addWidget(QLabel("偵測到多個價格／幣別欄位或與現有價目衝突，請確認要匯入的價格欄："))

        col_combo = QComboBox()
        sel_idx = preview["selected_column"]["index"] if preview["selected_column"] else price_cols[0]["index"]
        for c in price_cols:
            warn_tag = " [成本/拿貨]" if c["is_cost"] else (" [市場價]" if c["is_market"] else "")
            col_combo.addItem(f"{c['label']}{warn_tag}", c["index"])
        cur_i = col_combo.findData(sel_idx)
        if cur_i >= 0:
            col_combo.setCurrentIndex(cur_i)
        lay.addWidget(col_combo)

        info_box = QTextEdit()
        info_box.setReadOnly(True)
        lay.addWidget(info_box, 1)

        state = {"preview": preview}

        def _refresh_preview():
            chosen_col = col_combo.currentData()
            pv = self.service.preview_products_docx(file_path, price_col_index=chosen_col)
            state["preview"] = pv
            lines = [f"將匯入 {len(pv['products'])} 筆品項："]
            for pr in pv["products"][:12]:
                lines.append(f"  • [{pr['sku']}] {pr['name']} — {pr['unit_price']:,.2f} {pr['currency']} / {pr['unit']}")
            if len(pv["products"]) > 12:
                lines.append(f"  …等共 {len(pv['products'])} 筆")
            if pv["warnings"]:
                lines.append("\n提醒：")
                lines.extend(f"  ⚠ {w}" for w in pv["warnings"])
            if pv["conflicts"]:
                lines.append(f"\n以下 {len(pv['conflicts'])} 筆料號將覆蓋現有價目表單價：")
                for cf in pv["conflicts"][:8]:
                    lines.append(
                        f"  • {cf['sku']}：{cf['old_price']:,.2f} {cf['old_currency']} → {cf['new_price']:,.2f} {cf['new_currency']}"
                    )
            info_box.setPlainText("\n".join(lines))

        col_combo.currentIndexChanged.connect(_refresh_preview)
        _refresh_preview()

        btns = QHBoxLayout()
        btns.addStretch()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        b_ok = QPushButton("確認匯入")
        b_ok.setProperty("primary", True)
        b_ok.clicked.connect(dlg.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        lay.addLayout(btns)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            return -1
        return self.service.db.upsert_products(state["preview"]["products"])

    def _on_add_custom_item(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("新增自訂服務／費用項目")
        form = QFormLayout(dlg)
        name_ed = QLineEdit()
        name_ed.setPlaceholderText("例如：現場安裝施工費、運費")
        unit_ed = QLineEdit("式")
        qty_sp = QSpinBox()
        qty_sp.setRange(1, 9999)
        qty_sp.setValue(1)
        price_sp = QDoubleSpinBox()
        price_sp.setRange(0.0, 99999999.0)
        price_sp.setDecimals(2)
        price_sp.setValue(1000.0)
        form.addRow("項目名稱：", name_ed)
        form.addRow("單位：", unit_ed)
        form.addRow("數量：", qty_sp)
        form.addRow(f"人工指定單價 ({self.service.config.default_currency})：", price_sp)
        btns = QHBoxLayout()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        b_ok = QPushButton("加入報價單")
        b_ok.setProperty("primary", True)
        b_ok.clicked.connect(dlg.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_ok)
        form.addRow("", btns)
        if dlg.exec() == QDialog.DialogCode.Accepted and name_ed.text().strip():
            self.raw_items.append(
                {
                    "sku_or_name": name_ed.text().strip(),
                    "unit": unit_ed.text().strip() or "式",
                    "qty": qty_sp.value(),
                    "unit_price": price_sp.value(),
                    "discount_rate": 0.0,
                    "manual_price": True,
                    "notes": "人工輸入自訂項目",
                }
            )
            self._recalculate()

    def _on_show_history(self) -> None:
        quotes = self.service.db.list_quotes(50)
        if not quotes:
            QMessageBox.information(self, "歷史報價紀錄", "目前尚無已匯出儲存的歷史報價單。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("歷史報價紀錄（雙擊載入至草稿）")
        dlg.resize(680, 400)
        lay = QVBoxLayout(dlg)
        tbl = QTableWidget(len(quotes), 5)
        configure_accessible_table(tbl)
        tbl.setHorizontalHeaderLabels(["報價單號", "客戶名稱", "建立時間", "含稅總計", "狀態"])
        tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for r, q in enumerate(quotes):
            tbl.setItem(r, 0, QTableWidgetItem(str(q["quote_no"])))
            tbl.setItem(r, 1, QTableWidgetItem(str(q.get("customer_name") or "未填寫")))
            tbl.setItem(r, 2, QTableWidgetItem(str(q["created_at"])))
            tbl.setItem(r, 3, QTableWidgetItem(f"{float(q.get('grand_total', 0)):,.2f}"))
            tbl.setItem(r, 4, QTableWidgetItem(str(q.get("status", ""))))
        tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(tbl, 1)

        def _load_selected():
            row = tbl.currentRow()
            if not (0 <= row < len(quotes)):
                return
            q = quotes[row]
            self.customer_edit.setText(str(q.get("customer_name", "")))
            loaded_items = []
            for it in q.get("items", []):
                entry = {
                    "sku_or_name": it.get("sku") if it.get("sku") and it.get("sku") != "CUSTOM" else (it.get("product_name") or it.get("raw_query", "")),
                    "qty": int(it.get("qty", 1)),
                    "discount_rate": float(it.get("discount_rate", 0.0)),
                    "notes": str(it.get("notes", "")),
                }
                if it.get("sku") == "CUSTOM":
                    entry["manual_price"] = True
                    entry["unit_price"] = float(it.get("unit_price", 0.0))
                    entry["unit"] = str(it.get("unit", "式"))
                loaded_items.append(entry)
            self.raw_items = loaded_items
            self._recalculate()
            self.status_message.emit(f"已載入歷史報價單 {q['quote_no']}。")
            dlg.accept()

        tbl.cellDoubleClicked.connect(lambda _r, _c: _load_selected())
        btns = QHBoxLayout()
        btns.addStretch()
        b_close = QPushButton("關閉")
        b_close.clicked.connect(dlg.reject)
        b_load = QPushButton("載入選取報價單")
        b_load.setProperty("primary", True)
        b_load.clicked.connect(_load_selected)
        btns.addWidget(b_close)
        btns.addWidget(b_load)
        lay.addLayout(btns)
        dlg.exec()

    def on_load_sample_data(self) -> None:
        csv_path = get_test_data_dir() / "module4_quotes" / "products.csv"
        if not csv_path.exists():
            show_friendly_error(self, "找不到示範價目表", "請先生成示範測試資料。")
            return
        cnt = self.service.import_products_csv(csv_path)
        self.refresh_catalog()
        self.customer_edit.setText("示範客戶有限公司")
        self.req_text.setPlainText(
            "多合一室內空氣品質監測器 3台 折扣10%\n"
            "IOT智能邏輯控制系統 2台\n"
            "神秘未知型號感測器 1台"
        )
        self.status_message.emit(f"已載入 {cnt} 筆示範價目表與測試詢價文字。")

    def on_run_action(self) -> None:
        text = self.req_text.toPlainText().strip()
        if not text:
            if self.raw_items:
                self._recalculate()
                return
            show_friendly_error(self, "尚未輸入需求", "請貼上客戶需求文字，或由左下角手動加入品項。")
            return
        self.run_in_background(
            self.service.extract_requirements,
            text,
            pass_callbacks=False,
            on_success=self._on_extracted,
            on_error=lambda err: show_friendly_error(self, "需求解析失敗", err),
        )

    def _on_extracted(self, items: List[Dict[str, Any]]) -> None:
        self.raw_items = items
        self._recalculate()
        self.status_message.emit(f"已抽取 {len(items)} 筆需求並完成精準計價。")

    def _on_add_manual_item(self) -> None:
        sku = self.catalog_combo.currentData()
        if not sku:
            show_friendly_error(self, "價目表為空", "請先匯入產品價目表（CSV 或 Word 報價明細）。")
            return
        self.raw_items.append(
            {"sku_or_name": sku, "qty": self.manual_qty.value(), "discount_rate": 0.0, "notes": "手動新增"}
        )
        self._recalculate()

    def _on_replace_selected_row(self) -> None:
        row = self.table.currentRow()
        sku = self.catalog_combo.currentData()
        if not sku:
            show_friendly_error(self, "價目表為空", "請先匯入產品價目表（CSV 或 Word 報價明細）。")
            return
        if not (0 <= row < len(self.raw_items)):
            show_friendly_error(self, "請先點選要替換的列", "請先在中間報價明細表格點選要修正的那一列（例如紅底列），再按替換。")
            return
        self.raw_items[row]["sku_or_name"] = sku
        self.raw_items[row]["notes"] = "人工替換品項"
        for stale_key in ("manual_price", "is_custom", "unit_price", "unit"):
            self.raw_items[row].pop(stale_key, None)
        self._recalculate()
        self.status_message.emit(f"已將第 {row + 1} 列替換為價目表品項 {sku}。")

    def _on_delete_row(self) -> None:
        rows = sorted({idx.row() for idx in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.raw_items):
                self.raw_items.pop(r)
        self._recalculate()

    def _recalculate(self) -> None:
        draft = self.service.calculate_quote(
            customer_name=self.customer_edit.text(),
            raw_items=self.raw_items,
            valid_days=self.valid_days_spin.value(),
            project_name=self.project_edit.text(),
            auto_convert_currency=self.fx_check.isChecked(),
        )
        self.current_draft = draft
        self._render_draft(draft)

    def _render_draft(self, draft: QuoteDraft) -> None:
        self._updating_table = True
        self.table.setRowCount(len(draft.items))
        warn_bg = QColor("#fde8e8")
        warn_fg = QColor("#9b1c1c")

        self.btn_export.setEnabled(bool(draft.items))
        self.btn_export_docx.setEnabled(bool(draft.items))
        self.btn_proposal.setEnabled(bool(draft.items))
        for r, it in enumerate(draft.items):
            vals = [
                f"{it.product_name or it.raw_query} ({it.sku})" if it.sku else (it.product_name or it.raw_query),
                it.match_status,
                str(it.qty),
                f"{it.unit_price:,.2f}",
                f"{it.discount_rate * 100:.1f}",
                f"{it.line_total:,.2f}",
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                # Right-align numeric columns (qty, unit_price, discount%, line_total)
                if c in (2, 3, 4, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                # Editable columns: qty(2), discount%(4)
                if c not in (2, 4):
                    cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if it.match_status not in ("已匹配", "自訂品項") or bool(it.warning):
                    cell.setBackground(warn_bg)
                    cell.setForeground(warn_fg)
                    if it.warning:
                        cell.setToolTip(it.warning)
                else:
                    cell.setToolTip(
                        f"編號：{it.sku or '自訂'} ｜ 稅率：{it.tax_rate*100:.1f}% ｜ 折扣上限：{it.max_discount*100:.0f}%"
                    )
                self.table.setItem(r, c, cell)
        self._updating_table = False
        self.table.resizeRowsToContents()

        cur = self.service.config.default_currency
        self.lbl_quote_no.setText(draft.quote_no)
        self.lbl_subtotal.setText(f"{cur} {draft.subtotal:,.2f}")
        self.lbl_discount.setText(f"-{cur} {draft.discount_total:,.2f}")
        self.lbl_net.setText(f"{cur} {draft.net_total:,.2f}")
        self.lbl_tax.setText(f"{cur} {draft.tax_total:,.2f}")
        self.lbl_grand.setText(f"{cur} {draft.grand_total:,.2f}")
        self.warn_box.setPlainText(
            "\n".join(f"• {w}" for w in draft.warnings) if draft.warnings else "無異常警示。"
        )
        self.emit_count_summary(f"報價品項：{len(draft.items)} 項 ｜ 含稅總計：{cur} {draft.grand_total:,.2f}")

    def _on_cell_edited(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row = item.row()
        if not (0 <= row < len(self.raw_items)):
            return
        col = item.column()
        txt = item.text().strip()
        if col == 2:
            try:
                self.raw_items[row]["qty"] = int(txt.replace(",", ""))
            except ValueError:
                self.raw_items[row]["qty"] = 0
        elif col == 4:
            pct = safe_float(txt.replace("%", ""), default=0.0, min_val=0.0, max_val=100.0)
            self.raw_items[row]["discount_rate"] = pct / 100.0
        self._recalculate()

    def _sync_draft_metadata(self) -> None:
        """Keep current_draft customer/project/valid_until synced when edited after calculation."""
        if not self.current_draft:
            return
        self.current_draft.customer_name = self.customer_edit.text().strip() or "未命名客戶"
        self.current_draft.project_name = self.project_edit.text().strip()
        self.current_draft.valid_until = (
            datetime.now() + timedelta(days=int(self.valid_days_spin.value()))
        ).strftime("%Y-%m-%d")

    def _confirm_export_with_warnings(self) -> bool:
        if not self.current_draft or not self.current_draft.warnings:
            return True
        warn_preview = "\n".join(f"• {w}" for w in self.current_draft.warnings[:5])
        ans = QMessageBox.question(
            self,
            "報價單尚有警示項目",
            f"目前報價草稿仍有 {len(self.current_draft.warnings)} 項待確認警示（例如查無品項、已停售、超額折扣或幣別差異）：\n\n"
            f"{warn_preview}\n\n是否仍要匯出此「報價草稿－待審核」？",
        )
        return ans == QMessageBox.StandardButton.Yes

    def on_export_action(self) -> None:
        if not self.current_draft or not self.current_draft.items:
            show_friendly_error(self, "尚無報價明細", "請先解析客戶需求或手動新增至少一個品項。")
            return
        self._sync_draft_metadata()
        if not self._confirm_export_with_warnings():
            return
        self.run_in_background(
            self.service.export_quote,
            self.current_draft,
            output_dir=get_exports_dir("quotes"),
            pass_callbacks=False,
            on_success=self._on_export_done,
            on_error=lambda err: show_friendly_error(self, "匯出報價單失敗", err),
        )

    def _on_export_done(self, paths: tuple[Path, Path]) -> None:
        html_p, xlsx_p = paths
        self._last_output_path = xlsx_p
        draft = self.current_draft
        cur = draft.currency if draft else self.service.config.default_currency
        q_no = draft.quote_no if draft else xlsx_p.stem
        status = draft.status if draft else "報價草稿"
        grand = draft.grand_total if draft else 0.0
        self.status_message.emit(f"已匯出報價單 {q_no}。")
        show_export_success_dialog(
            self,
            "報價單匯出完成",
            f"報價單號：{q_no}（{status}）\n"
            f"應付總金額（含稅）：{cur} {grand:,.2f}\n"
            f"Excel：{xlsx_p}\n客戶版網頁預覽：{html_p}",
            primary_file=xlsx_p,
            preview_file=html_p,
        )

    def _on_export_docx(self) -> None:
        if not self.current_draft or not self.current_draft.items:
            show_friendly_error(self, "尚無報價明細", "請先解析客戶需求或加入品項。")
            return
        self._sync_draft_metadata()
        if not self._confirm_export_with_warnings():
            return
        tpl_str = self.template_path_edit.text().strip()
        if tpl_str and Path(tpl_str).exists():
            self.run_in_background(
                self.service.export_quote_from_template,
                self.current_draft,
                tpl_str,
                output_dir=get_exports_dir("quotes"),
                pass_callbacks=False,
                on_success=self._on_docx_done,
                on_error=lambda err: show_friendly_error(self, "依範本匯出報價單失敗", err),
            )
            return
        self.run_in_background(
            self.service.export_quote_docx,
            self.current_draft,
            output_dir=get_exports_dir("quotes"),
            pass_callbacks=False,
            on_success=self._on_docx_done,
            on_error=lambda err: show_friendly_error(self, "匯出 Word 報價單失敗", err),
        )

    def _on_docx_done(self, out_p: Path) -> None:
        self._last_output_path = out_p
        tpl_str = self.template_path_edit.text().strip()
        tpl_note = f"（已套用參考範本：{Path(tpl_str).name}）" if tpl_str else "（通用標準 Word 格式）"
        self.status_message.emit(f"已匯出報價單：{out_p.name}")
        show_export_success_dialog(
            self,
            "報價單匯出完成",
            f"已依報價格式產生報價單 {tpl_note}。\n檔案位置：{out_p}",
            primary_file=out_p,
        )

    def _on_generate_proposal(self) -> None:
        if not self.current_draft or not self.current_draft.items:
            show_friendly_error(self, "尚無報價明細", "請先建立報價品項，系統將自動結合型錄與報價產出方案建議書。")
            return
        self._sync_draft_metadata()
        pain = self.req_text.toPlainText().strip()
        self.run_in_background(
            self.service.generate_client_proposal,
            self.current_draft,
            client_pain_points=pain,
            kb_service=self.kb_service,
            output_dir=get_exports_dir("proposals"),
            pass_callbacks=False,
            on_success=self._on_proposal_done,
            on_error=lambda err: show_friendly_error(self, "產出方案建議書失敗", err),
        )

    def _on_smart_files_dropped(self, paths: list[str]) -> None:
        if not paths:
            return
        self.smart_drop_zone.btn_pick.setEnabled(False)
        self.smart_drop_zone.lbl_text.setText(f"AI 正在自動辨識 {len(paths)} 份手頭資料類型並套用中…")
        def _on_smart_cancelled() -> None:
            self.smart_drop_zone.btn_pick.setEnabled(True)
            self.smart_drop_zone.lbl_text.setText("已取消識別，可重新拖入或點右側按鈕選擇檔案。")
            self.status_message.emit("已取消自動識別手頭資料。")

        self.run_in_background(
            self.service.classify_and_ingest_files,
            paths,
            kb_service=self.kb_service,
            pass_callbacks=False,
            on_success=self._on_smart_ingest_done,
            on_error=self._on_smart_ingest_err,
            on_cancel=_on_smart_cancelled,
        )

    def _on_smart_ingest_done(self, res: object) -> None:
        self.smart_drop_zone.btn_pick.setEnabled(True)
        if not isinstance(res, dict):
            return
        if res.get("imported_products", 0) > 0:
            self.refresh_catalog()
        if res.get("template_path"):
            self.template_path_edit.setText(str(res["template_path"]))
        summary = str(res.get("summary") or "處理完成")
        self.smart_drop_zone.lbl_text.setText(f"已自動識別並套用：{summary}")
        self.status_message.emit(f"智慧資料識別完成：{summary}")
        inq = str(res.get("inquiry_text") or "").strip()
        if inq:
            self.req_text.setPlainText(inq)
            self.on_run_action()

    def _on_smart_ingest_err(self, msg: str) -> None:
        self.smart_drop_zone.btn_pick.setEnabled(True)
        self.smart_drop_zone.lbl_text.setText("識別失敗，請再試一次或從「⋯ 更多」手動選擇。")
        show_friendly_error(self, "自動識別手頭資料失敗", msg)

    def _on_proposal_done(self, paths: tuple[Path, Path]) -> None:
        docx_p, html_p = paths
        self._last_output_path = docx_p
        self.status_message.emit(f"已產出客戶方案建議書：{docx_p.name}")
        show_export_success_dialog(
            self,
            "客戶 AI 自動化方案建議書已完成",
            f"已結合公司知識庫與確定性報價表產出客戶方案書（Word + 網頁預覽）。\nWord：{docx_p}\n網頁版：{html_p}",
            primary_file=docx_p,
            preview_file=html_p,
        )
