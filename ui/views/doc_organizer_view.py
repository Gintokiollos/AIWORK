"""Module 1 View: Document Organizer (Company-based folder routing, smart renaming, Word/Excel/PDF)."""

from __future__ import annotations

from pathlib import Path
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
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
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.file_parsers import SUPPORTED_DOC_EXTENSIONS
from core.paths import get_archives_dir, get_test_data_dir
from services.doc_organizer import (
    DEFAULT_CATEGORIES,
    DEFAULT_UNKNOWN_COMPANY,
    DocOrganizeItem,
    DocOrganizerService,
    _sanitize_folder_name,
)
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    CollapsibleSection,
    DropFileListWidget,
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    reveal_in_file_manager,
    show_export_success_dialog,
    show_friendly_error,
)


class DocOrganizerView(BaseModuleView):
    """Master-Detail desktop workspace for AI company identification, smart renaming, and safe folder archiving."""

    def __init__(self, service: DocOrganizerService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.items: List[DocOrganizeItem] = []
        self._updating_table = False
        self._syncing_inspector = False

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        root.addWidget(
            create_step_guide(
                "操作步驟：1. 拖曳或匯入檔案  →  2. 直接在下方對話框輸入需求（如「把所有報價 PDF 移到 2026報價」或「按公司名稱全部歸類」），AI 會自動調用預設檔案工具整理到指定位置！"
            )
        )

        # ---- Primary AI Conversational File-Tool Bar (Single Clean Row) ----
        nl_bar = QHBoxLayout()
        nl_bar.setSpacing(8)
        self.btn_import = QPushButton("匯入檔案…")
        self.btn_import.clicked.connect(self.on_import_action)
        self.nl_cmd_edit = QLineEdit()
        self.nl_cmd_edit.setPlaceholderText("💬 輸入歸檔需求（例如：把所有報價 PDF 移到 2026報價、按公司名稱全部歸類）")
        self.nl_cmd_edit.returnPressed.connect(self._on_run_nl_command)
        self.btn_nl_run = QPushButton("AI 執行歸檔工具")
        self.btn_nl_run.setProperty("teal", True)
        self.btn_nl_run.clicked.connect(self._on_run_nl_command)
        nl_bar.addWidget(self.btn_import, 0)
        nl_bar.addWidget(self.nl_cmd_edit, 1)
        nl_bar.addWidget(self.btn_nl_run, 0)
        root.addLayout(nl_bar)

        # Quick one-click archive chips
        doc_chips = QHBoxLayout()
        doc_chips.setSpacing(6)
        lbl_dc = QLabel("常用指令：")
        lbl_dc.setStyleSheet("color: #64748B; font-size: 8.5pt;")
        doc_chips.addWidget(lbl_dc)
        for d_lbl, d_cmd in [
            ("按公司自動歸類", "按公司名稱全部歸類"),
            ("按文件類型歸類", "按文件類型全部歸類"),
            ("PDF 集中歸檔", "把所有 PDF 複製到 PDF歸檔"),
        ]:
            b = QPushButton(d_lbl)
            b.setProperty("ghost", True)
            b.setStyleSheet("font-size: 8.5pt; padding: 3px 10px; border-radius: 999px;")
            b.clicked.connect(lambda _c=False, cmd=d_cmd: (self.nl_cmd_edit.setText(cmd), self._on_run_nl_command()))
            doc_chips.addWidget(b)
        doc_chips.addStretch()
        root.addLayout(doc_chips)

        # ---- Advanced Manual Routing & Batch Controls (Collapsed by Default for Clean UI) ----
        self.adv_section = CollapsibleSection("進階歸檔規則與手動批次拆解", expanded=False)
        top_bar1 = FlowLayout(h_spacing=8, v_spacing=6)
        top_bar1.addWidget(QLabel("分資料夾方式："))
        self.folder_mode_combo = QComboBox()
        self.folder_mode_combo.addItem("依相關公司分資料夾（預設）", "by_company")
        self.folder_mode_combo.addItem("依公司 → 再依文件類型分層", "by_company_and_category")
        self.folder_mode_combo.addItem("僅依文件類型分資料夾", "by_category")
        top_bar1.addWidget(self.folder_mode_combo)

        top_bar1.addWidget(QLabel("無法辨識公司統一放："))
        self.unknown_folder_edit = QLineEdit(DEFAULT_UNKNOWN_COMPANY)
        self.unknown_folder_edit.setMinimumWidth(140)
        self.unknown_folder_edit.setMaximumWidth(175)
        top_bar1.addWidget(self.unknown_folder_edit)

        top_bar1.addWidget(QLabel("歸檔目標位置："))
        self.archive_root_edit = QLineEdit(str(get_archives_dir()))
        self.archive_root_edit.setMinimumWidth(200)
        self.archive_root_edit.setCursorPosition(0)
        top_bar1.addWidget(self.archive_root_edit)

        btn_pick_target = QPushButton("選擇資料夾…")
        btn_pick_target.clicked.connect(self._on_pick_archive_root)
        top_bar1.addWidget(btn_pick_target)
        self.adv_section.content_layout.addLayout(top_bar1)

        top_bar2 = FlowLayout(h_spacing=8, v_spacing=6)
        top_bar2.addWidget(QLabel("文件類型標籤："))
        self.categories_edit = QLineEdit(", ".join(DEFAULT_CATEGORIES))
        self.categories_edit.setMinimumWidth(240)
        top_bar2.addWidget(self.categories_edit)

        self.btn_analyze = QPushButton("開始拆解並辨識公司")
        self.btn_analyze.setProperty("primary", True)
        self.btn_analyze.clicked.connect(self.on_run_action)
        self.btn_archive = QPushButton("複製歸檔並匯出清單（不動原檔）")
        self.btn_archive.setToolTip("僅將勾選檔案複製到對應公司資料夾，絕不刪除或修改原本檔案；重名自動加序號")
        self.btn_archive.clicked.connect(self.on_export_action)
        top_bar2.addWidget(self.btn_analyze)
        top_bar2.addWidget(self.btn_archive)
        self.adv_section.content_layout.addLayout(top_bar2)
        root.addWidget(self.adv_section)

        # ---- 3-Pane QSplitter ----
        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: Drag & Drop file queue
        left_panel = QWidget()
        left_lay = QVBoxLayout(left_panel)
        left_lay.setContentsMargins(0, 0, 6, 0)
        left_hint = QLabel("待整理檔案（支援 Word / Excel / PDF 拖放）")
        left_hint.setWordWrap(True)
        left_lay.addWidget(left_hint)
        self.file_list = DropFileListWidget(
            SUPPORTED_DOC_EXTENSIONS,
            placeholder="將報價單、Word、Excel、PDF\n拖曳至此處，或點擊上方「匯入檔案…」",
        )
        self.file_list.files_changed.connect(
            lambda files: self.emit_count_summary(f"待整理檔案：{len(files)} 份")
        )
        left_lay.addWidget(self.file_list)

        left_btns = QHBoxLayout()
        btn_add_dir = QPushButton("加入資料夾…")
        btn_add_dir.clicked.connect(self._on_add_folder)
        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(self.file_list.clear_all)
        left_btns.addWidget(btn_add_dir)
        left_btns.addWidget(btn_clear)
        left_lay.addLayout(left_btns)
        self.splitter.addWidget(left_panel)

        # Middle pane: Editable result table (with Company Folder column!)
        mid_panel = QWidget()
        mid_lay = QVBoxLayout(mid_panel)
        mid_lay.setContentsMargins(6, 0, 6, 0)
        mid_hint = QLabel("拆解結果（雙擊「歸屬公司資料夾」「文件類型」「建議新檔名」可直接修改；同公司多檔自動防重名）")
        mid_hint.setWordWrap(True)
        mid_lay.addWidget(mid_hint)
        self.table = QTableWidget(0, 7)
        configure_accessible_table(self.table)
        self.table.setWordWrap(True)
        self.table.setHorizontalHeaderLabels(
            ["歸檔", "原始檔名", "歸屬公司（資料夾）", "文件類型", "建議新檔名", "狀態", "異常提醒"]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self._apply_table_widths(11)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSortingEnabled(False)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_table_context_menu)
        self.table.currentCellChanged.connect(self._on_row_selected)
        self.table.itemChanged.connect(self._on_table_item_changed)
        mid_lay.addWidget(self.table)
        self.splitter.addWidget(mid_panel)

        # Right pane: Human review & summary inspector
        right_panel = QGroupBox("選中檔案摘要與檢查")
        right_lay = QVBoxLayout(right_panel)
        right_lay.setSpacing(6)
        self.detail_name = QLabel("原始檔案：-")
        self.detail_name.setWordWrap(True)
        self.detail_name.setStyleSheet("font-weight: 700;")
        right_lay.addWidget(self.detail_name)

        self.detail_dest = QLabel("預計歸檔路徑：-")
        self.detail_dest.setWordWrap(True)
        self.detail_dest.setStyleSheet("color: #0067C0; font-weight: 600;")
        right_lay.addWidget(self.detail_dest)

        right_lay.addWidget(QLabel("關鍵標籤："))
        self.detail_tags = QLineEdit()
        self.detail_tags.editingFinished.connect(self._sync_inspector_to_item)
        right_lay.addWidget(self.detail_tags)

        right_lay.addWidget(QLabel("3 點摘要："))
        self.detail_summary = QTextEdit()
        self.detail_summary.textChanged.connect(self._sync_inspector_to_item)
        right_lay.addWidget(self.detail_summary, 2)

        right_lay.addWidget(QLabel("待辦事項："))
        self.detail_actions = QTextEdit()
        self.detail_actions.setMaximumHeight(95)
        self.detail_actions.textChanged.connect(self._sync_inspector_to_item)
        right_lay.addWidget(self.detail_actions, 1)

        self.btn_mark_ok = QPushButton("標記此筆為「已確認」")
        self.btn_mark_ok.clicked.connect(self._mark_current_verified)
        right_lay.addWidget(self.btn_mark_ok)
        self.splitter.addWidget(right_panel)

        self.splitter.setSizes([225, 650, 295])
        root.addWidget(self.splitter, 1)

    def _apply_table_widths(self, font_pt: int) -> None:
        scale = max(1.0, font_pt / 11.0)
        widths = [50, 155, 165, 86, 225, 120, 130]
        for idx, w in enumerate(widths):
            self.table.setColumnWidth(idx, int(w * scale))
        self.table.resizeRowsToContents()

    def on_font_changed(self, font_pt: int) -> None:
        self._apply_table_widths(font_pt)

    def reset_layout(self) -> None:
        self.splitter.setSizes([225, 650, 295])

    def _on_pick_archive_root(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選擇歸檔目標根資料夾", self.archive_root_edit.text())
        if folder:
            self.archive_root_edit.setText(folder)
            self.archive_root_edit.setCursorPosition(0)

    def on_import_action(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選取要整理的檔案",
            "",
            "支援檔案 (*.doc *.docx *.xlsx *.pdf *.csv *.txt *.md);;Word / Excel (*.doc *.docx *.xlsx);;所有檔案 (*.*)",
        )
        if files:
            added = self.file_list.add_paths(files)
            self.status_message.emit(f"已匯入 {added} 份檔案。")

    def _on_add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選取文檔資料夾")
        if folder:
            added = self.file_list.add_paths([folder])
            self.status_message.emit(f"已從資料夾匯入 {added} 份支援檔案。")

    def on_load_sample_data(self) -> None:
        sample_dir = get_test_data_dir() / "module1_docs"
        if not sample_dir.exists() or not any(sample_dir.iterdir()):
            show_friendly_error(
                self,
                "找不到示範資料",
                "尚未生成測試資料，請先從頂部選單「工具 → 載入示範測試資料」或執行測試資料生成腳本。",
            )
            return
        self.file_list.clear_all()
        added = self.file_list.add_paths([sample_dir])
        self.status_message.emit(f"已載入示範測試檔案 {added} 份（含 Word / Excel / PDF / 報價單 / 同名衝突檔）。")

    def _get_unknown_folder_label(self) -> str:
        return _sanitize_folder_name(self.unknown_folder_edit.text().strip(), DEFAULT_UNKNOWN_COMPANY)

    def on_run_action(self) -> None:
        paths = self.file_list.get_file_paths()
        if not paths:
            show_friendly_error(
                self,
                "尚未選取檔案",
                "請先拖放檔案或點擊「匯入檔案…」加入待整理文件。",
            )
            return
        cats = [c.strip() for c in self.categories_edit.text().split(",") if c.strip()]
        unknown_lbl = self._get_unknown_folder_label()
        self.run_in_background(
            self.service.analyze_batch,
            paths,
            categories=cats,
            unknown_company_folder=unknown_lbl,
            on_success=self._on_analyze_done,
            on_error=lambda err: show_friendly_error(
                self, "分析未完成", err, "請確認檔案未被其他程式鎖定，或切換為離線試用模式重試。"
            ),
        )

    def _on_analyze_done(self, items: List[DocOrganizeItem]) -> None:
        self.items = items
        self._populate_table()
        unk_lbl = self._get_unknown_folder_label()
        unk_cnt = sum(1 for i in items if i.company_name == unk_lbl)
        self.status_message.emit(
            f"拆解完成：共 {len(items)} 份（已辨識公司 {len(items) - unk_cnt} 份，未分辨歸入統一區 {unk_cnt} 份）。"
        )
        self.emit_count_summary(f"已拆解：{len(items)} 份（待分辨 {unk_cnt} 份）")

    def _populate_table(self) -> None:
        self._updating_table = True
        self.table.setRowCount(len(self.items))
        unk_lbl = self._get_unknown_folder_label()
        amber_bg = QColor("#FEF3C7")
        amber_fg = QColor("#92400E")

        for row, it in enumerate(self.items):
            chk = QTableWidgetItem()
            chk.setFlags(
                Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
            )
            chk.setCheckState(Qt.CheckState.Checked if it.selected else Qt.CheckState.Unchecked)
            self.table.setItem(row, 0, chk)

            orig = QTableWidgetItem(it.original_name)
            orig.setFlags(orig.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 1, orig)

            comp_item = QTableWidgetItem(it.company_name)
            if it.company_name == unk_lbl:
                comp_item.setBackground(amber_bg)
                comp_item.setForeground(amber_fg)
            self.table.setItem(row, 2, comp_item)

            self.table.setItem(row, 3, QTableWidgetItem(it.category))
            self.table.setItem(row, 4, QTableWidgetItem(it.suggested_name))

            st = QTableWidgetItem(it.status)
            st.setFlags(st.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 5, st)

            warn = QTableWidgetItem(it.warning)
            warn.setFlags(warn.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(row, 6, warn)
        self._updating_table = False
        self.table.resizeRowsToContents()
        if self.items:
            self.table.selectRow(0)
            self._on_row_selected(0, 0, -1, -1)

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row = item.row()
        if not (0 <= row < len(self.items)):
            return
        col = item.column()
        rec = self.items[row]
        if col == 0:
            rec.selected = item.checkState() == Qt.CheckState.Checked
        elif col == 2:
            rec.company_name = item.text().strip() or self._get_unknown_folder_label()
        elif col == 3:
            rec.category = item.text().strip() or "其他"
        elif col == 4:
            rec.suggested_name = item.text().strip() or rec.original_name
        self._update_dest_preview(rec)

    def _update_dest_preview(self, rec: DocOrganizeItem) -> None:
        mode = str(self.folder_mode_combo.currentData() or "by_company")
        if mode == "by_category":
            rel = f"{rec.category} / {rec.suggested_name}"
        elif mode == "by_company_and_category":
            rel = f"{rec.company_name} / {rec.category} / {rec.suggested_name}"
        else:
            rel = f"{rec.company_name} / {rec.suggested_name}"
        self.detail_dest.setText(f"預計歸檔路徑：{rel}")

    def _on_row_selected(self, row: int, _col: int, _prev_r: int, _prev_c: int) -> None:
        if not (0 <= row < len(self.items)):
            return
        self._syncing_inspector = True
        try:
            rec = self.items[row]
            self.detail_name.setText(f"原始檔案：{rec.original_name}")
            self._update_dest_preview(rec)
            self.detail_tags.setText(", ".join(rec.tags))
            self.detail_summary.setPlainText("\n".join(f"• {s}" for s in rec.summary_points))
            self.detail_actions.setPlainText("\n".join(f"- {a}" for a in rec.action_items))
        finally:
            self._syncing_inspector = False

    def _sync_inspector_to_item(self) -> None:
        if self._syncing_inspector:
            return
        row = self.table.currentRow()
        if 0 <= row < len(self.items):
            rec = self.items[row]
            rec.tags = [t.strip() for t in self.detail_tags.text().split(",") if t.strip()]
            summary_lines = [
                ln.strip().lstrip("•-*· ").strip()
                for ln in self.detail_summary.toPlainText().splitlines()
                if ln.strip()
            ]
            rec.summary_points = summary_lines
            action_lines = [
                ln.strip().lstrip("•-*· ").strip()
                for ln in self.detail_actions.toPlainText().splitlines()
                if ln.strip()
            ]
            rec.action_items = action_lines

    def _mark_row_verified(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self.items[row].status = "已確認"
            self._updating_table = True
            cell = self.table.item(row, 5)
            if cell is not None:
                cell.setText("已確認")
            self._updating_table = False
            self.status_message.emit(f"已標記「{self.items[row].original_name}」為已確認。")

    def _mark_current_verified(self) -> None:
        self._mark_row_verified(self.table.currentRow())

    def _show_table_context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if not (0 <= row < len(self.items)):
            return
        menu = QMenu(self)
        act_open = QAction("開啟原檔位置", self)
        act_open.triggered.connect(lambda _checked=False, r=row: reveal_in_file_manager(self.items[r].source_path))
        menu.addAction(act_open)

        act_verify = QAction("標記已確認", self)
        act_verify.triggered.connect(lambda _checked=False, r=row: self._mark_row_verified(r))
        menu.addAction(act_verify)

        act_remove = QAction("從結果列表移除", self)
        act_remove.triggered.connect(lambda _checked=False, r=row: self._remove_row(r))
        menu.addAction(act_remove)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _remove_row(self, row: int) -> None:
        if 0 <= row < len(self.items):
            self.items.pop(row)
            self._populate_table()

    def on_export_action(self) -> None:
        if not self.items:
            show_friendly_error(self, "尚無分析結果", "請先執行「開始拆解並辨識公司」，再進行歸檔。")
            return
        target_root = Path(self.archive_root_edit.text().strip() or str(get_archives_dir()))
        mode = str(self.folder_mode_combo.currentData() or "by_company")
        unk_lbl = self._get_unknown_folder_label()
        reply = QMessageBox.question(
            self,
            "確認非破壞性複製歸檔",
            f"系統將把勾選的檔案「複製」到對應的公司資料夾（無法分辨者放進「{unk_lbl}」），"
            f"同資料夾重名會自動加序號，絕不刪除或修改原始檔案。\n\n目標位置：{target_root}\n是否繼續？",
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._sync_inspector_to_item()
        self.run_in_background(
            self.service.archive_items,
            self.items,
            archive_root=target_root,
            folder_mode=mode,
            unknown_company_folder=unk_lbl,
            pass_callbacks=False,
            on_success=self._on_archive_done,
            on_error=lambda err: show_friendly_error(
                self, "歸檔未完成", err, "請確認目標資料夾具有寫入權限且檔案未被佔用。"
            ),
        )

    def _on_archive_done(self, res: dict) -> None:
        self._last_output_path = Path(res["xlsx_path"])
        self._populate_table()
        self.status_message.emit(f"已完成歸檔 {res['archived_count']} 份檔案並匯出清單。")
        show_export_success_dialog(
            self,
            "依公司歸檔與匯出完成",
            f"已成功複製歸檔：{res['archived_count']} 份（無法辨識公司歸入統一區：{res['unknown_company_count']} 份）\n"
            f"歸檔目錄：{res['archive_root']}\n"
            f"Excel 清單：{res['xlsx_path']}",
            primary_file=res["xlsx_path"],
        )

    def _on_run_nl_command(self) -> None:
        cmd = self.nl_cmd_edit.text().strip()
        if not cmd:
            show_friendly_error(self, "尚未輸入需求", "請在對話框輸入您想如何整理或移動這些文件。")
            return
        files = self.file_list.get_file_paths()
        if not files and not any(k in cmd for k in ("建立資料夾", "新增資料夾")):
            show_friendly_error(self, "尚未放入檔案", "請先將要整理的文件拖曳到左側清單，或點「匯入檔案…」。")
            return
        target_root = Path(self.archive_root_edit.text().strip() or str(get_archives_dir()))
        self.btn_nl_run.setEnabled(False)
        self.btn_nl_run.setText("AI 整理中…")

        def _done(res: object) -> None:
            self.btn_nl_run.setEnabled(True)
            self.btn_nl_run.setText("AI 執行歸檔工具")
            if isinstance(res, dict):
                self.status_message.emit(str(res.get("message") or "已完成"))
                if res.get("ok"):
                    self.nl_cmd_edit.clear()
                    remaining = [p for p in self.file_list.get_file_paths() if Path(p).exists()]
                    self.file_list.clear()
                    if remaining:
                        self.file_list.add_paths(remaining)
                    lines = [f"• {a['note']}" for a in res.get("actions", [])[:15]]
                    detail = "\n".join(lines) if lines else str(res.get("message"))
                    QMessageBox.information(
                        self,
                        "AI 歸檔工具執行完成",
                        f"{res.get('message')}\n\n目標位置：{res.get('archive_root')}\n{detail}",
                    )
                else:
                    show_friendly_error(self, "未搬移任何檔案", str(res.get("message") or ""))

        def _err(msg: str) -> None:
            self.btn_nl_run.setEnabled(True)
            self.btn_nl_run.setText("AI 執行歸檔工具")
            show_friendly_error(self, "AI 歸檔執行失敗", msg)

        def _cancelled() -> None:
            self.btn_nl_run.setEnabled(True)
            self.btn_nl_run.setText("AI 執行歸檔工具")
            self.status_message.emit("已取消 AI 歸檔任務。")

        self.run_in_background(
            self.service.execute_nl_organize_command,
            cmd,
            files,
            target_root,
            list(self.items),
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
            on_cancel=_cancelled,
        )
