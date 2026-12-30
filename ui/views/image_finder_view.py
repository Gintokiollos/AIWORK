"""Module 5 View: Image Structure Finder (thumbnail list + detail preview + bucket filter + CSV export)."""

from __future__ import annotations

from pathlib import Path
from typing import List

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.file_parsers import SUPPORTED_DRAWING_EXTENSIONS
from core.paths import get_exports_dir, get_test_data_dir
from services.image_finder import DISCLAIMER_TEXT, INSPECTION_MODES, ImageFinderService, ImageMatchResult
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    CollapsibleSection,
    DropFileListWidget,
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class ImageFinderView(BaseModuleView):
    """Master-Detail desktop workspace for batch image structure screening."""

    def __init__(self, service: ImageFinderService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.results: List[ImageMatchResult] = []
        self._filtered_results: List[ImageMatchResult] = []
        self._current_index: int = -1
        self._thumb_cache: dict[str, QIcon] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        root.addWidget(
            create_step_guide(
                "1. 左側匯入照片 / PDF / CAD (.dxf)  →  2. 選模式並按「開始批次分析」  →  3. 覆核後匯出報告（AI 初篩供輔助，正式驗收請人工覆核）"
            )
        )

        # Clean single-row top controls
        top = FlowLayout(h_spacing=8, v_spacing=6)
        top.addWidget(QLabel("模式："))
        self.mode_combo = QComboBox()
        for code, lbl in INSPECTION_MODES.items():
            self.mode_combo.addItem(lbl, code)
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        top.addWidget(self.mode_combo)

        top.addWidget(QLabel("檢查重點："))
        self.desc_edit = QLineEdit()
        self.desc_edit.setMinimumWidth(210)
        self.desc_edit.setPlaceholderText("例如：滲漏水、設備告警、空調與感測器點位…")
        top.addWidget(self.desc_edit)

        btn_run = QPushButton("開始批次分析")
        btn_run.setProperty("primary", True)
        btn_run.clicked.connect(self.on_run_action)
        top.addWidget(btn_run)

        self.btn_export_report = QPushButton("匯出圖文報告")
        self.btn_export_report.setEnabled(False)
        self.btn_export_report.clicked.connect(self._on_export_inspection_report)
        top.addWidget(self.btn_export_report)

        self.btn_more = QPushButton("⋯ 更多")
        self.btn_more.setProperty("ghost", True)
        more_menu = QMenu(self)
        more_menu.addAction("選取參考圖…", self._on_pick_ref)
        more_menu.addAction("前後圖檔差異比對…", self._on_open_diff_dialog)
        more_menu.addSeparator()
        more_menu.addAction("匯出 CSV 清單", self.on_export_action)
        self.btn_more.setMenu(more_menu)
        top.addWidget(self.btn_more)

        self.btn_toggle_right = QPushButton("顯示預覽覆核")
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(False)
        self.btn_toggle_right.setProperty("ghost", True)
        self.btn_toggle_right.toggled.connect(self._toggle_right_pane)
        top.addWidget(self.btn_toggle_right)
        root.addLayout(top)

        # Collapsible optional reference image & diff controls (keeps all attributes intact)
        self.adv_section = CollapsibleSection("參考圖與前後比對選項", expanded=False)
        adv_row = FlowLayout(h_spacing=8, v_spacing=6)
        adv_row.addWidget(QLabel("參考圖（選填）："))
        self.ref_path_edit = QLineEdit()
        self.ref_path_edit.setMinimumWidth(180)
        btn_ref = QPushButton("選取參考圖…")
        btn_ref.clicked.connect(self._on_pick_ref)
        self.btn_diff_compare = QPushButton("前後圖檔差異比對…")
        self.btn_diff_compare.setToolTip("比對基準圖／舊版圖 vs 新版圖／現場照的點位數量、圖層、標註數值與視覺畫面差異")
        self.btn_diff_compare.clicked.connect(self._on_open_diff_dialog)
        self.btn_export = QPushButton("匯出 CSV")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.on_export_action)
        adv_row.addWidget(self.ref_path_edit)
        adv_row.addWidget(btn_ref)
        adv_row.addWidget(self.btn_diff_compare)
        adv_row.addWidget(self.btn_export)
        self.adv_section.content_layout.addLayout(adv_row)
        root.addWidget(self.adv_section)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: Drop image queue
        left = QWidget()
        l_lay = QVBoxLayout(left)
        l_lay.setContentsMargins(0, 0, 0, 0)
        l_lay.addWidget(QLabel("待分析圖檔（支援照片 / PDF 藍圖 / CAD .dxf / TIFF）"))
        self.img_list = DropFileListWidget(
            SUPPORTED_DRAWING_EXTENSIONS,
            placeholder="將現場巡查照片、PDF 工程圖或 CAD (.dxf)\n拖曳至此處，或點擊下方「匯入圖檔…」",
        )
        self.img_list.files_changed.connect(self._on_input_files_changed)
        self.img_list.currentRowChanged.connect(self._on_input_file_selected)
        l_lay.addWidget(self.img_list, 1)

        self.input_preview_lbl = QLabel("選取或拖入圖片即可即時預覽")
        self.input_preview_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.input_preview_lbl.setFixedHeight(150)
        self.input_preview_lbl.setStyleSheet(
            "border: 1px solid #cbd5e1; border-radius: 6px; background: #1e293b; color: #cbd5e1; font-size: 9pt;"
        )
        l_lay.addWidget(self.input_preview_lbl)

        l_btns = QHBoxLayout()
        btn_add = QPushButton("匯入圖片…")
        btn_add.clicked.connect(self.on_import_action)
        btn_clr = QPushButton("清空")
        btn_clr.clicked.connect(self.img_list.clear_all)
        l_btns.addWidget(btn_add)
        l_btns.addWidget(btn_clr)
        l_lay.addLayout(l_btns)
        self.splitter.addWidget(left)

        # Middle pane: Filter + Thumbnail grid + Results table
        mid = QWidget()
        m_lay = QVBoxLayout(mid)
        m_lay.setContentsMargins(0, 0, 0, 0)
        filt_row = QHBoxLayout()
        filt_row.addWidget(QLabel("依結果篩選："))
        self.bucket_combo = QComboBox()
        self.bucket_combo.addItems(["全部", "命中", "存疑", "未命中"])
        self.bucket_combo.currentTextChanged.connect(self._apply_filter)
        filt_row.addWidget(self.bucket_combo)
        filt_row.addStretch()
        m_lay.addLayout(filt_row)

        self.thumb_list = QListWidget()
        self.thumb_list.setViewMode(QListWidget.ViewMode.IconMode)
        self.thumb_list.setIconSize(QSize(96, 72))
        self.thumb_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.thumb_list.setMaximumHeight(190)
        self.thumb_list.currentRowChanged.connect(self._on_result_selected)
        m_lay.addWidget(self.thumb_list)

        self.table = QTableWidget(0, 5)
        configure_accessible_table(self.table)
        self.table.setHorizontalHeaderLabels(["圖片檔名", "分類", "相似度", "位置描述", "人工覆核"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self._apply_table_widths(11)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.currentCellChanged.connect(lambda r, *_: self._on_result_selected(r))
        m_lay.addWidget(self.table, 1)
        self.splitter.addWidget(mid)

        # Right pane: Large image preview & human review
        right = QGroupBox("圖片預覽與人工判定")
        r_lay = QVBoxLayout(right)
        self.preview_label = QLabel("選取圖片以檢視大圖")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(200)
        self.preview_label.setStyleSheet("border: 1px solid #cbd5e1; background: #1e293b; color: #e2e8f0;")
        r_lay.addWidget(self.preview_label)

        r_form = QFormLayout()
        self.lbl_bucket = QLabel("-")
        self.lbl_severity = QLabel("-")
        self.lbl_loc = QLabel("-")
        self.reason_box = QTextEdit()
        self.reason_box.setReadOnly(True)
        self.reason_box.setMaximumHeight(95)
        self.action_box = QTextEdit()
        self.action_box.setReadOnly(True)
        self.action_box.setMaximumHeight(68)
        r_form.addRow("初篩判定：", self.lbl_bucket)
        r_form.addRow("風險等級：", self.lbl_severity)
        r_form.addRow("位置／點位：", self.lbl_loc)
        r_form.addRow("分析與統計：", self.reason_box)
        r_form.addRow("建議整改：", self.action_box)
        r_lay.addLayout(r_form)

        review_btns = QHBoxLayout()
        self.btn_confirm_hit = QPushButton("人工確認：命中")
        self.btn_confirm_hit.setEnabled(False)
        self.btn_confirm_hit.clicked.connect(lambda: self._override_review("已核對－命中", "命中"))
        self.btn_confirm_miss = QPushButton("人工確認：未命中")
        self.btn_confirm_miss.setEnabled(False)
        self.btn_confirm_miss.clicked.connect(lambda: self._override_review("已核對－未命中", "未命中"))
        review_btns.addWidget(self.btn_confirm_hit)
        review_btns.addWidget(self.btn_confirm_miss)
        r_lay.addLayout(review_btns)
        self.right_pane = right
        self.right_pane.setVisible(False)
        self.splitter.addWidget(self.right_pane)

        self.splitter.setSizes([240, 760, 335])
        for i in range(self.splitter.count()):
            self.splitter.widget(i).setMinimumWidth(140)
        root.addWidget(self.splitter, 1)

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合預覽覆核" if show else "顯示預覽覆核")
        if show:
            self.splitter.setSizes([225, 565, 335])

    def _on_input_files_changed(self, files: list) -> None:
        self.emit_count_summary(f"待篩選圖片：{len(files)} 張")
        if not files:
            self.input_preview_lbl.setPixmap(QPixmap())
            self.input_preview_lbl.setText("選取或拖入圖片即可即時預覽")
            return
        # Auto-preview the newest dropped/added file immediately so user sees what they added
        target_row = self.img_list.currentRow()
        if target_row < 0 or target_row >= len(files):
            target_row = len(files) - 1
            self.img_list.setCurrentRow(target_row)
        self._show_input_preview(files[target_row])

    def _on_input_file_selected(self, row: int) -> None:
        files = self.img_list.get_file_paths()
        if 0 <= row < len(files):
            self._show_input_preview(files[row])

    def _show_input_preview(self, path: Path | str) -> None:
        p = Path(path)
        if not p.exists():
            self.input_preview_lbl.setPixmap(QPixmap())
            self.input_preview_lbl.setText(f"找不到檔案：{p.name}")
            return
        pm = QPixmap(str(p))
        if not pm.isNull():
            scaled = pm.scaled(
                max(180, self.input_preview_lbl.width() - 8),
                142,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.input_preview_lbl.setPixmap(scaled)
            self.input_preview_lbl.setToolTip(f"{p.name}\n{p}")
        else:
            self.input_preview_lbl.setPixmap(QPixmap())
            self.input_preview_lbl.setText(f"已載入：{p.name}\n（{p.suffix.upper().lstrip('.')} 圖檔，分析時將自動轉圖）")

    def _apply_table_widths(self, font_pt: int) -> None:
        scale = max(1.0, font_pt / 11.0)
        widths = [180, 68, 70, 96, 125]
        for idx, w in enumerate(widths):
            self.table.setColumnWidth(idx, int(w * scale))

    def on_font_changed(self, font_pt: int) -> None:
        self._apply_table_widths(font_pt)

    def reset_layout(self) -> None:
        self.splitter.setSizes([225, 565, 335])

    def _on_mode_changed(self) -> None:
        mode = str(self.mode_combo.currentData() or "feature")
        if mode == "property_inspection" and not self.desc_edit.text().strip():
            self.desc_edit.setText("滲漏水、設備告警燈號、安全隱患與能耗異常")
        elif mode == "engineering_drawing" and not self.desc_edit.text().strip():
            self.desc_edit.setText("空調、IAQS感測器與控制盤點位清點及圖面缺失檢查")

    def on_import_action(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選取待分析圖檔（照片／工程圖／CAD DXF／PDF）",
            "",
            "所有支援圖檔 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff *.dxf *.pdf);;CAD 工程圖 (*.dxf *.pdf);;圖片檔案 (*.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff)",
        )
        if files:
            self.img_list.add_paths(files)

    def _on_pick_ref(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "選取參考圖片", "", "圖片檔案 (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if path:
            self.ref_path_edit.setText(path)

    def on_load_sample_data(self) -> None:
        img_dir = get_test_data_dir() / "module5_images"
        if not img_dir.exists():
            show_friendly_error(self, "找不到示範測試圖片", "請先執行示範測試資料生成。")
            return
        self.img_list.clear_all()
        imgs = sorted(
            p for p in img_dir.glob("*.png") if not p.name.startswith("reference_")
        )
        self.img_list.add_paths(imgs)
        ref = img_dir / "reference_target.png"
        if ref.exists():
            self.ref_path_edit.setText(str(ref))
            self.ref_path_edit.setCursorPosition(0)
        self.desc_edit.setText("右上角紅色圓形接頭")
        self.status_message.emit(f"已載入 {len(imgs)} 張示範設備面板圖片與 1 張參考圖。")

    def on_run_action(self) -> None:
        paths = self.img_list.get_file_paths()
        desc = self.desc_edit.text().strip()
        if not paths:
            show_friendly_error(self, "尚未匯入圖片", "請先拖放或匯入要篩選的圖片。")
            return
        mode = str(self.mode_combo.currentData() or "feature")
        if not desc and mode == "feature":
            show_friendly_error(self, "尚未輸入目標結構描述", "請描述要找的結構（例如：右上角紅色圓形接頭）。")
            return
        ref = self.ref_path_edit.text().strip() or None
        self.run_in_background(
            self.service.inspect_batch,
            paths,
            desc,
            reference_image_path=ref,
            analysis_mode=mode,
            on_success=self._on_inspect_done,
            on_error=lambda err: show_friendly_error(self, "圖檔分析失敗", err),
        )

    def _on_inspect_done(self, results: List[ImageMatchResult]) -> None:
        self._thumb_cache.clear()
        self.results = results
        self._apply_filter()
        hits = sum(1 for r in results if r.bucket == "命中")
        self.status_message.emit(f"圖片初篩完成：共 {len(results)} 張，命中 {hits} 張。")
        self.emit_count_summary(f"圖片篩選：{len(results)} 張（命中 {hits}）")

    def _get_cached_thumb(self, image_path: str) -> QIcon:
        icon = self._thumb_cache.get(image_path)
        if icon is not None:
            return icon
        pix = QPixmap(image_path)
        icon = (
            QIcon(
                pix.scaled(
                    96,
                    72,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
            if not pix.isNull()
            else QIcon()
        )
        self._thumb_cache[image_path] = icon
        return icon

    def _apply_filter(self, preserve_filename: str = "") -> None:
        bucket = self.bucket_combo.currentText()
        if bucket == "全部":
            self._filtered_results = list(self.results)
        else:
            self._filtered_results = [r for r in self.results if r.bucket == bucket]

        self.btn_export.setEnabled(bool(self.results))
        self.btn_export_report.setEnabled(bool(self.results))
        self.thumb_list.blockSignals(True)
        self.table.blockSignals(True)
        self.thumb_list.clear()
        self.table.setRowCount(len(self._filtered_results))
        target_row = 0
        for idx, res in enumerate(self._filtered_results):
            if preserve_filename and res.filename == preserve_filename:
                target_row = idx
            icon = self._get_cached_thumb(res.preview_image_path or res.image_path)
            item = QListWidgetItem(icon, f"[{res.bucket}] {res.filename}")
            self.thumb_list.addItem(item)

            self.table.setItem(idx, 0, QTableWidgetItem(res.filename))
            self.table.setItem(idx, 1, QTableWidgetItem(res.bucket))
            self.table.setItem(idx, 2, QTableWidgetItem(f"{int(round(res.confidence * 100))}%"))
            self.table.setItem(idx, 3, QTableWidgetItem(res.location_desc))
            self.table.setItem(idx, 4, QTableWidgetItem(res.review_status))
        self.thumb_list.blockSignals(False)
        self.table.blockSignals(False)

        if self._filtered_results:
            self._on_result_selected(target_row)
        else:
            self._current_index = -1
            self.btn_confirm_hit.setEnabled(False)
            self.btn_confirm_miss.setEnabled(False)
            self.preview_label.setPixmap(QPixmap())
            self.preview_label.setText("此篩選分類下無圖片")
            self.lbl_bucket.setText("-")
            self.lbl_severity.setText("-")
            self.lbl_loc.setText("-")
            self.reason_box.clear()
            self.action_box.clear()

    def _on_result_selected(self, row: int) -> None:
        if not (0 <= row < len(self._filtered_results)):
            self._current_index = -1
            self.btn_confirm_hit.setEnabled(False)
            self.btn_confirm_miss.setEnabled(False)
            return
        self._current_index = row
        # Keep thumbnail list and table strictly synchronized
        self.thumb_list.blockSignals(True)
        self.table.blockSignals(True)
        self.thumb_list.setCurrentRow(row)
        self.table.selectRow(row)
        self.table.setCurrentCell(row, 0)
        self.thumb_list.blockSignals(False)
        self.table.blockSignals(False)

        self.btn_confirm_hit.setEnabled(True)
        self.btn_confirm_miss.setEnabled(True)

        res = self._filtered_results[row]
        pix = QPixmap(res.preview_image_path or res.image_path)
        if not pix.isNull():
            scaled = pix.scaled(300, 220, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            self.preview_label.setPixmap(scaled)
        else:
            self.preview_label.setText("無法載入圖片預覽")
        self.lbl_bucket.setText(f"{res.bucket}（信心度 {int(round(res.confidence * 100))}%）")
        self.lbl_severity.setText(res.severity)
        self.lbl_loc.setText(res.location_desc)
        full_reason = f"{res.structured_summary}\n\n{res.reason}".strip() if res.structured_summary else res.reason
        self.reason_box.setPlainText(full_reason)
        self.action_box.setPlainText(res.action_recommendation)

    def _override_review(self, review_label: str, new_bucket: str) -> None:
        row = self._current_index
        if not (0 <= row < len(self._filtered_results)):
            show_friendly_error(self, "尚未選取圖片", "請先在縮圖清單或表格中點選一張圖片，再按人工確認。")
            return
        res = self._filtered_results[row]
        fname = res.filename
        res.review_status = review_label
        res.bucket = new_bucket
        res.matched = new_bucket == "命中"
        self._apply_filter(preserve_filename=fname)
        self.status_message.emit(f"已更新「{fname}」人工判定為：{review_label}。")

    def on_export_action(self) -> None:
        if not self.results:
            show_friendly_error(self, "尚無篩選結果", "請先執行圖片批次辨識再匯出結果。")
            return
        csv_p = self.service.export_results_csv(self.results, output_dir=get_exports_dir("image_finder"))
        self._last_output_path = csv_p
        show_export_success_dialog(
            self,
            "圖片篩選結果已匯出",
            f"共匯出 {len(self.results)} 筆圖片篩選紀錄。\n檔案位置：{csv_p}",
            primary_file=csv_p,
        )

    def _on_export_inspection_report(self) -> None:
        if not self.results:
            show_friendly_error(self, "尚無分析結果", "請先執行批次圖檔分析。")
            return
        mode = str(self.mode_combo.currentData() or "property_inspection")
        title = f"{INSPECTION_MODES.get(mode, '圖檔分析')}報告"
        self.run_in_background(
            self.service.export_inspection_report,
            self.results,
            project_title=title,
            analysis_mode=mode,
            output_dir=get_exports_dir("inspection_reports"),
            pass_callbacks=False,
            on_success=self._on_report_exported,
            on_error=lambda err: show_friendly_error(self, "匯出巡查報告失敗", err),
        )

    def _on_report_exported(self, paths: tuple[Path, Path, Path]) -> None:
        docx_p, html_p, xlsx_p = paths
        self._last_output_path = docx_p
        self.status_message.emit("已產出客戶圖文巡查報告（Word + HTML）與內部整改追蹤表（Excel）。")
        show_export_success_dialog(
            self,
            "巡查與工程圖報告已匯出",
            f"已同步產出三份成品：\n• 客戶圖文報告 (Word)：{docx_p}\n• 網頁版預覽：{html_p}\n• 內部運作整改追蹤表 (Excel)：{xlsx_p}",
            primary_file=docx_p,
            preview_file=html_p,
        )

    def _on_open_diff_dialog(self) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle("工程圖／巡查照前後差異與數據偏差核對")
        dlg.resize(780, 620)
        lay = QVBoxLayout(dlg)
        lay.setSpacing(8)

        form = QFormLayout()
        old_ed = QLineEdit()
        old_ed.setPlaceholderText("選擇基準圖／舊版工程圖或原現場照片 (.dxf / .pdf / .png / .jpg)")
        new_ed = QLineEdit()
        new_ed.setPlaceholderText("選擇新版工程圖或最新巡查照片 (.dxf / .pdf / .png / .jpg)")

        # Pre-fill if the user already queued 2 files in the left list
        queued = self.img_list.get_file_paths()
        if len(queued) >= 2:
            old_ed.setText(queued[0])
            new_ed.setText(queued[1])

        def _pick(target_ed: QLineEdit, title: str) -> None:
            f, _ = QFileDialog.getOpenFileName(
                dlg,
                title,
                "",
                "工程圖與影像 (*.dxf *.pdf *.png *.jpg *.jpeg *.bmp *.webp *.tif *.tiff);;所有檔案 (*.*)",
            )
            if f:
                target_ed.setText(f)

        row_a = QHBoxLayout()
        btn_a = QPushButton("選取…")
        btn_a.clicked.connect(lambda: _pick(old_ed, "選取基準圖／舊版圖檔"))
        row_a.addWidget(old_ed, 1)
        row_a.addWidget(btn_a)

        row_b = QHBoxLayout()
        btn_b = QPushButton("選取…")
        btn_b.clicked.connect(lambda: _pick(new_ed, "選取新版圖／現場對照圖檔"))
        row_b.addWidget(new_ed, 1)
        row_b.addWidget(btn_b)

        form.addRow("基準圖／舊版 (A)：", row_a)
        form.addRow("新版圖／現場 (B)：", row_b)
        lay.addLayout(form)

        action_row = QHBoxLayout()
        btn_go = QPushButton("開始執行差異與數據偏差比對")
        btn_go.setProperty("primary", True)
        btn_open_rep = QPushButton("開啟網頁版差異報告")
        btn_open_rep.setProperty("teal", True)
        btn_open_rep.setEnabled(False)
        action_row.addWidget(btn_go, 1)
        action_row.addWidget(btn_open_rep)
        lay.addLayout(action_row)

        img_lbl = QLabel("視覺差異高亮預覽區（紅色代表變更區域）")
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        img_lbl.setMinimumHeight(240)
        img_lbl.setStyleSheet("border: 1px solid #cbd5e1; border-radius: 8px; padding: 6px;")
        lay.addWidget(img_lbl, 1)

        summary_box = QTextBrowser()
        summary_box.setMaximumHeight(200)
        lay.addWidget(summary_box)

        last_html: list[str] = [""]

        def _run_compare() -> None:
            pa, pb = old_ed.text().strip(), new_ed.text().strip()
            if not pa or not pb:
                show_friendly_error(dlg, "請選擇兩份圖檔", "請先分別選取基準圖 (A) 與對照圖 (B)。")
                return
            try:
                res = self.service.compare_drawings(pa, pb)
            except Exception as exc:
                show_friendly_error(dlg, "圖檔差異比對失敗", str(exc))
                return
            summary_box.setPlainText(res["summary_text"])
            if res.get("diff_image_path") and Path(res["diff_image_path"]).exists():
                pix = QPixmap(res["diff_image_path"])
                if not pix.isNull():
                    img_lbl.setPixmap(
                        pix.scaled(720, 260, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    )
            last_html[0] = res.get("report_html_path", "")
            btn_open_rep.setEnabled(bool(last_html[0]))
            self.status_message.emit(
                f"圖檔差異比對完成：畫面差異 {res['visual_change_pct']:.2f}%，點位差異 {len(res['block_diffs'])} 項。"
            )

        btn_go.clicked.connect(_run_compare)
        btn_open_rep.clicked.connect(
            lambda: show_export_success_dialog(
                dlg,
                "圖檔差異核對報告",
                f"已匯出圖檔前後差異核對報告：\n{last_html[0]}",
                primary_file=last_html[0],
            )
            if last_html[0]
            else None
        )
        dlg.exec()
