"""Module 2 View: Company Knowledge Base (RBAC role selector, indexed docs, grounded Q&A with citations)."""

from __future__ import annotations

from pathlib import Path
from typing import List

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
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
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from core.file_parsers import SUPPORTED_DOC_EXTENSIONS
from services.knowledge_base import KnowledgeAnswer, KnowledgeBaseService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    DropFileListWidget,
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_friendly_error,
)

ROLE_ITEMS = [
    ("全公司公開", "public"),
    ("業務部", "sales"),
    ("人資部", "hr"),
    ("財務部", "finance"),
    ("系統管理員", "admin"),
]
ROLE_LABEL_MAP = {code: label for label, code in ROLE_ITEMS}


class KnowledgeBaseView(BaseModuleView):
    """3-pane desktop workspace for company knowledge base indexing and permission-filtered Q&A."""

    def __init__(self, service: KnowledgeBaseService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        root.addWidget(
            create_step_guide(
                "操作步驟：1. 左側點擊「選擇資料夾並自動讀入…」或選取／拖曳文件加入知識庫  →  "
                "2. 上方選好「查詢部門權限」並直接輸入問題  →  3. 按藍色「查詢知識庫」，右側會顯示出自哪份文件"
            )
        )

        # Top query / role bar (responsive wrap so 16pt font never overflows)
        top = FlowLayout(h_spacing=8, v_spacing=6)
        role_lbl = QLabel("查詢部門權限：")
        role_lbl.setToolTip("依所選部門權限篩選可查詢的公司內部文件。")
        top.addWidget(role_lbl)
        self.query_role_combo = QComboBox()
        for label, code in ROLE_ITEMS:
            self.query_role_combo.addItem(label, code)
        self.query_role_combo.setToolTip("依所選部門權限檢索對應可視範圍的公司文件")
        top.addWidget(self.query_role_combo)

        top.addWidget(QLabel("問題："))
        self.question_edit = QLineEdit()
        self.question_edit.setMinimumWidth(260)
        self.question_edit.setPlaceholderText("直接輸入問題，例如：合約交期、產品規格或報帳規定…")
        self.question_edit.returnPressed.connect(self.on_run_action)
        top.addWidget(self.question_edit)

        self.btn_ask = QPushButton("查詢知識庫")
        self.btn_ask.setProperty("primary", True)
        self.btn_ask.clicked.connect(self.on_run_action)
        top.addWidget(self.btn_ask)
        root.addLayout(top)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane: Document ingestion & index list
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)

        role_row = QHBoxLayout()
        role_row.addWidget(QLabel("這份檔案誰能看："))
        self.ingest_role_combo = QComboBox()
        for label, code in ROLE_ITEMS:
            self.ingest_role_combo.addItem(label, code)
        role_row.addWidget(self.ingest_role_combo)
        left_lay.addLayout(role_row)

        self.drop_list = DropFileListWidget(
            SUPPORTED_DOC_EXTENSIONS,
            placeholder="將公司文件或整個資料夾拖曳至此處\n或點擊下方「選擇資料夾並自動讀入…」",
        )
        self.drop_list.setMaximumHeight(125)
        left_lay.addWidget(self.drop_list)

        self.btn_pick_folder = QPushButton("選擇資料夾並自動讀入…")
        self.btn_pick_folder.setProperty("teal", True)
        self.btn_pick_folder.setToolTip("選取資料夾後自動遞迴掃描並將所有支援格式（Word / Excel / PDF / TXT / MD / CSV）一併記進知識庫")
        self.btn_pick_folder.clicked.connect(self.on_import_folder_action)
        left_lay.addWidget(self.btn_pick_folder)

        ingest_btns = QHBoxLayout()
        self.btn_pick_files = QPushButton("選擇文件…")
        self.btn_pick_files.clicked.connect(self.on_import_action)
        self.btn_index = QPushButton("讀入上方清單檔案")
        self.btn_index.clicked.connect(self._on_index_clicked)
        ingest_btns.addWidget(self.btn_pick_files)
        ingest_btns.addWidget(self.btn_index)
        left_lay.addLayout(ingest_btns)

        left_lay.addWidget(QLabel("系統已讀入的公司文件："))
        self.doc_table = QTableWidget(0, 3)
        configure_accessible_table(self.doc_table)
        self.doc_table.setHorizontalHeaderLabels(["檔名", "權限部門", "片段數"])
        self.doc_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.doc_table.setColumnWidth(0, 185)
        self.doc_table.setColumnWidth(1, 78)
        self.doc_table.setColumnWidth(2, 58)
        self.doc_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.doc_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.doc_table.customContextMenuRequested.connect(self._show_doc_context_menu)
        left_lay.addWidget(self.doc_table, 1)

        # Single-doc removal and destructive Clear KB
        bottom_btns = FlowLayout(h_spacing=6, v_spacing=4)
        self.btn_remove_selected = QPushButton("移除選取文件")
        self.btn_remove_selected.setToolTip("只從知識庫移除上方目前選取的這份文件")
        self.btn_remove_selected.clicked.connect(self._on_remove_selected_doc)
        btn_clear_kb = QPushButton("清空全部文件")
        btn_clear_kb.setProperty("danger", True)
        btn_clear_kb.clicked.connect(self._on_clear_kb)
        bottom_btns.addWidget(self.btn_remove_selected)
        bottom_btns.addWidget(btn_clear_kb)
        left_lay.addLayout(bottom_btns)
        self.splitter.addWidget(left)

        # Middle pane: Grounded Answer
        mid = QGroupBox("記憶庫回答（無足夠依據時明確拒答，嚴禁編造）")
        mid_lay = QVBoxLayout(mid)
        self.meta_label = QLabel("檢索狀態：待提問")
        mid_lay.addWidget(self.meta_label)
        self.answer_browser = QTextBrowser()
        mid_lay.addWidget(self.answer_browser, 1)
        self.splitter.addWidget(mid)

        # Right pane: Citation evidence table
        right = QGroupBox("回答來源（出自哪份文件與段落）")
        right_lay = QVBoxLayout(right)
        self.cite_table = QTableWidget(0, 4)
        configure_accessible_table(self.cite_table)
        self.cite_table.setHorizontalHeaderLabels(["來源檔名", "頁碼／段落", "權限", "相似度"])
        self.cite_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.cite_table.setColumnWidth(0, 175)
        self.cite_table.setColumnWidth(1, 86)
        self.cite_table.setColumnWidth(2, 74)
        self.cite_table.setColumnWidth(3, 64)
        self.cite_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cite_table.currentCellChanged.connect(self._on_cite_selected)
        right_lay.addWidget(self.cite_table, 1)
        right_lay.addWidget(QLabel("選中片段原文："))
        self.snippet_viewer = QTextBrowser()
        self.snippet_viewer.setMaximumHeight(160)
        right_lay.addWidget(self.snippet_viewer)
        self.splitter.addWidget(right)

        self.splitter.setSizes([335, 395, 405])
        for i in range(self.splitter.count()):
            self.splitter.widget(i).setMinimumWidth(140)
        root.addWidget(self.splitter, 1)
        self._last_answer: KnowledgeAnswer | None = None
        self.refresh_doc_table()

    def on_font_changed(self, font_pt: int) -> None:
        scale = max(1.0, font_pt / 11.0)
        self.doc_table.setColumnWidth(0, int(185 * scale))
        self.doc_table.setColumnWidth(1, int(82 * scale))
        self.doc_table.setColumnWidth(2, int(62 * scale))
        self.cite_table.setColumnWidth(0, int(175 * scale))
        self.cite_table.setColumnWidth(1, int(88 * scale))
        self.cite_table.setColumnWidth(2, int(76 * scale))
        self.cite_table.setColumnWidth(3, int(68 * scale))

    def reset_layout(self) -> None:
        self.splitter.setSizes([335, 395, 405])

    def refresh_doc_table(self) -> None:
        docs = self.service.db.list_kb_documents()
        self.doc_table.setRowCount(len(docs))
        for r, d in enumerate(docs):
            name_item = QTableWidgetItem(d["filename"])
            name_item.setData(Qt.ItemDataRole.UserRole, int(d["doc_id"]))
            self.doc_table.setItem(r, 0, name_item)
            self.doc_table.setItem(r, 1, QTableWidgetItem(ROLE_LABEL_MAP.get(d["access_role"], d["access_role"])))
            self.doc_table.setItem(r, 2, QTableWidgetItem(str(d["chunk_count"])))
        self.btn_remove_selected.setEnabled(len(docs) > 0)
        self.emit_count_summary(f"知識庫已讀入：{len(docs)} 份")

    def _on_remove_selected_doc(self) -> None:
        row = self.doc_table.currentRow()
        if row < 0:
            show_friendly_error(self, "尚未選取文件", "請先在已讀入文件表格中點選要移除的那一列。")
            return
        item = self.doc_table.item(row, 0)
        if item is None:
            return
        doc_id = item.data(Qt.ItemDataRole.UserRole)
        doc_name = item.text()
        if doc_id is None:
            return
        self.service.db.delete_kb_document(int(doc_id))
        self.refresh_doc_table()
        self.status_message.emit(f"已從記憶庫移除「{doc_name}」。")

    def _show_doc_context_menu(self, pos) -> None:
        row = self.doc_table.rowAt(pos.y())
        if row < 0:
            return
        self.doc_table.selectRow(row)
        menu = QMenu(self)
        act_del = QAction("從記憶庫移除此文件", self)
        act_del.triggered.connect(self._on_remove_selected_doc)
        menu.addAction(act_del)
        menu.exec(self.doc_table.viewport().mapToGlobal(pos))

    def on_refresh(self) -> None:
        self.refresh_doc_table()

    def on_import_folder_action(self) -> None:
        folder = QFileDialog.getExistingDirectory(
            self,
            "選取要自動掃描並加入知識庫的資料夾",
            "",
        )
        if not folder:
            return
        self.import_folder_into_kb(Path(folder))

    def import_folder_into_kb(self, folder_path: Path | str) -> None:
        """Scan a folder recursively and automatically index all supported documents into the KB."""
        folder = Path(folder_path)
        supported, skipped = self.service.collect_supported_files(folder)
        if not supported:
            show_friendly_error(
                self,
                "資料夾無支援文件",
                f"在「{folder.name}」及其子資料夾中未找到可讀入的文件格式（支援：.txt / .md / .csv / .doc / .docx / .xlsx / .pdf；已略過 {skipped} 個其他檔案）。",
            )
            return
        role = str(self.ingest_role_combo.currentData() or "public")
        self.status_message.emit(
            f"已從「{folder.name}」找到 {len(supported)} 份支援文件（略過 {skipped} 份非支援檔），正在自動寫入知識庫…"
        )
        self.run_in_background(
            self.service.index_folder,
            folder,
            access_role=role,
            on_success=self._on_index_done,
            on_error=lambda err: show_friendly_error(self, "資料夾批次建立索引失敗", err),
        )

    def on_import_action(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "選取要加入知識庫的文件",
            "",
            "支援文檔 (*.txt *.md *.csv *.doc *.docx *.xlsx *.pdf);;所有檔案 (*.*)",
        )
        if files:
            self.drop_list.add_paths(files)

    def _on_index_clicked(self) -> None:
        paths = self.drop_list.get_file_paths()
        if not paths:
            show_friendly_error(self, "尚未選擇文件", "請先拖放、選取檔案，或點擊「選擇資料夾並自動讀入…」。")
            return
        role = str(self.ingest_role_combo.currentData() or "public")
        pairs = [(p, role) for p in paths]
        self.run_in_background(
            self.service.index_files,
            pairs,
            on_success=self._on_index_done,
            on_error=lambda err: show_friendly_error(self, "建立索引失敗", err),
        )

    def _on_index_done(self, summary: dict) -> None:
        self.drop_list.clear_all()
        self.refresh_doc_table()
        msg = f"索引完成：共讀入 {summary['indexed_docs']} 份文件、{summary['total_chunks']} 個知識片段。"
        if summary.get("skipped_files"):
            msg += f"（自動略過 {summary['skipped_files']} 個不支援檔案）"
        if summary.get("warnings"):
            msg += f"（{len(summary['warnings'])} 個提醒）"
        self.status_message.emit(msg)

    def _on_clear_kb(self) -> None:
        if QMessageBox.question(self, "確認清空", "確定要清除目前所有已索引的知識庫文件嗎？") == QMessageBox.StandardButton.Yes:
            self.service.db.clear_kb()
            self.refresh_doc_table()
            self.answer_browser.clear()
            self.cite_table.setRowCount(0)
            self.snippet_viewer.clear()

    def on_run_action(self) -> None:
        q = self.question_edit.text().strip()
        if not q:
            show_friendly_error(self, "請輸入問題", "請先於上方問題欄輸入您想查詢的公司內部資訊。")
            return
        role = str(self.query_role_combo.currentData() or "public")
        self.run_in_background(
            self.service.ask,
            q,
            user_role=role,
            on_success=self._on_answer_ready,
            on_error=lambda err: show_friendly_error(self, "查詢失敗", err),
        )

    def _on_answer_ready(self, ans: KnowledgeAnswer) -> None:
        self._last_answer = ans
        flag = "已找到足夠依據" if ans.has_sufficient_evidence else "查無足夠資料（拒答保護）"
        role_zh = ROLE_LABEL_MAP.get(ans.user_role, ans.user_role)
        mode_zh = "語意＋全文混合搜尋" if "Embedding" in ans.retrieval_mode else "內建全文搜尋"
        self.meta_label.setText(
            f"搜尋方式：{mode_zh} ｜ 提問部門：{role_zh} ｜ 判定：{flag}"
        )
        self.answer_browser.setPlainText(ans.answer)
        self.cite_table.setRowCount(len(ans.citations))
        for r, c in enumerate(ans.citations):
            self.cite_table.setItem(r, 0, QTableWidgetItem(c.filename))
            self.cite_table.setItem(r, 1, QTableWidgetItem(c.page_or_section))
            self.cite_table.setItem(r, 2, QTableWidgetItem(ROLE_LABEL_MAP.get(c.access_role, c.access_role)))
            self.cite_table.setItem(r, 3, QTableWidgetItem(f"{int(round(c.score * 100))}%"))
        if ans.citations:
            self.cite_table.selectRow(0)
            self.snippet_viewer.setPlainText(ans.citations[0].content)
        else:
            self.snippet_viewer.setPlainText(
                "無達門檻片段。\n候選檔案：" + ("、".join(ans.candidate_files) or "無")
            )
        self.status_message.emit(f"知識庫查詢完成（{flag}）。")

    def _on_cite_selected(self, row: int, _c: int, _pr: int, _pc: int) -> None:
        if self._last_answer and 0 <= row < len(self._last_answer.citations):
            self.snippet_viewer.setPlainText(self._last_answer.citations[row].content)
