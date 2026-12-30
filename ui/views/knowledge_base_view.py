"""Module 2 View: Single-User Company Knowledge Base (folder auto-import, .zip share pack, grounded Q&A)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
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
from core.paths import get_exports_dir
from services.knowledge_base import KnowledgeAnswer, KnowledgeBaseService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    DropFileListWidget,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class KnowledgeBaseView(BaseModuleView):
    """3-pane single-user desktop workspace for company knowledge base indexing, .zip sharing, and grounded Q&A."""

    def __init__(self, service: KnowledgeBaseService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "操作步驟：1. 左側點擊「選擇資料夾並自動讀入…」或匯入同事分享的「知識庫包 (.zip)」  →  "
                "2. 上方輸入問題並按「查詢知識庫」  →  3. 可隨時點「匯出知識庫包 (.zip)」交給新人一鍵匯入"
            )
        )

        # Clean full-width single-row search bar
        top = QHBoxLayout()
        top.setSpacing(8)
        lbl_q = QLabel("問題：")
        self.question_edit = QLineEdit()
        self.question_edit.setPlaceholderText("直接輸入問題，例如：產品規格、標準交期、合約條款或公司規定…")
        self.question_edit.returnPressed.connect(self.on_run_action)
        self.btn_ask = QPushButton("查詢知識庫")
        self.btn_ask.setProperty("primary", True)
        self.btn_ask.setMinimumWidth(116)
        self.btn_ask.clicked.connect(self.on_run_action)
        self.btn_toggle_right = QPushButton("顯示回答來源")
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(False)
        self.btn_toggle_right.setProperty("ghost", True)
        self.btn_toggle_right.toggled.connect(self._toggle_right_pane)
        top.addWidget(lbl_q)
        top.addWidget(self.question_edit, 1)
        top.addWidget(self.btn_ask)
        top.addWidget(self.btn_toggle_right)
        root.addLayout(top)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)

        # ---- Left pane: Clean 2-card layout (Import/Share + Indexed Documents) ----
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        left_lay.setSpacing(8)

        import_group = QGroupBox("1. 匯入文件與知識庫包")
        imp_lay = QVBoxLayout(import_group)
        imp_lay.setSpacing(8)

        self.drop_list = DropFileListWidget(
            SUPPORTED_DOC_EXTENSIONS,
            placeholder="將文件或整個資料夾拖曳至此處\n或點擊下方按鈕自動讀入",
        )
        self.drop_list.setMinimumHeight(88)
        self.drop_list.setMaximumHeight(115)
        imp_lay.addWidget(self.drop_list)

        self.btn_pick_folder = QPushButton("選擇資料夾並自動讀入…")
        self.btn_pick_folder.setToolTip(
            "選取資料夾後自動遞迴掃描並將所有支援格式（Word / Excel / PDF / TXT / MD / CSV）一併記進知識庫"
        )
        self.btn_pick_folder.clicked.connect(self.on_import_folder_action)
        imp_lay.addWidget(self.btn_pick_folder)

        file_row = QHBoxLayout()
        file_row.setSpacing(6)
        self.btn_pick_files = QPushButton("選擇文件…")
        self.btn_pick_files.clicked.connect(self.on_import_action)
        self.btn_index = QPushButton("讀入待匯入清單")
        self.btn_index.clicked.connect(self._on_index_clicked)
        file_row.addWidget(self.btn_pick_files, 1)
        file_row.addWidget(self.btn_index, 1)
        imp_lay.addLayout(file_row)

        pack_row = QHBoxLayout()
        pack_row.setSpacing(6)
        self.btn_export_kb = QPushButton("匯出知識包")
        self.btn_export_kb.setToolTip("將目前整個知識庫（含索引與原檔）打包成單一 .zip 壓縮檔，方便交給新人或同事")
        self.btn_export_kb.clicked.connect(self.on_export_kb_package)
        self.btn_import_kb = QPushButton("匯入知識包")
        self.btn_import_kb.setToolTip("一鍵匯入同事分享的知識庫 .zip 壓縮包（亦支援直接匯入含多份文件的 .zip）")
        self.btn_import_kb.clicked.connect(self.on_import_kb_package)
        pack_row.addWidget(self.btn_export_kb, 1)
        pack_row.addWidget(self.btn_import_kb, 1)
        imp_lay.addLayout(pack_row)

        left_lay.addWidget(import_group)

        docs_group = QGroupBox("2. 已建立的知識庫文件")
        docs_lay = QVBoxLayout(docs_group)
        docs_lay.setSpacing(8)

        self.doc_table = QTableWidget(0, 2)
        configure_accessible_table(self.doc_table)
        self.doc_table.setHorizontalHeaderLabels(["檔名", "片段數"])
        doc_hdr = self.doc_table.horizontalHeader()
        doc_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        doc_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.doc_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.doc_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.doc_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.doc_table.customContextMenuRequested.connect(self._show_doc_context_menu)
        docs_lay.addWidget(self.doc_table, 1)

        bottom_row = QHBoxLayout()
        bottom_row.setSpacing(6)
        self.btn_remove_selected = QPushButton("移除選取文件")
        self.btn_remove_selected.setToolTip("只從知識庫移除上方目前選取的這份文件")
        self.btn_remove_selected.clicked.connect(self._on_remove_selected_doc)
        self.btn_clear_kb = QPushButton("清空全部文件")
        self.btn_clear_kb.setProperty("danger", True)
        self.btn_clear_kb.clicked.connect(self._on_clear_kb)
        bottom_row.addWidget(self.btn_remove_selected, 1)
        bottom_row.addWidget(self.btn_clear_kb, 1)
        docs_lay.addLayout(bottom_row)

        left_lay.addWidget(docs_group, 1)
        self.splitter.addWidget(left)

        # ---- Middle pane: Grounded Answer ----
        mid = QGroupBox("知識庫回答（無足夠依據時明確拒答，嚴禁編造）")
        mid_lay = QVBoxLayout(mid)
        mid_lay.setSpacing(8)
        self.meta_label = QLabel("檢索狀態：待提問")
        mid_lay.addWidget(self.meta_label)
        self.answer_browser = QTextBrowser()
        mid_lay.addWidget(self.answer_browser, 1)
        self.splitter.addWidget(mid)

        # ---- Right pane: Citation evidence table ----
        right = QGroupBox("回答來源（出自哪份文件與段落）")
        right_lay = QVBoxLayout(right)
        right_lay.setSpacing(8)
        self.cite_table = QTableWidget(0, 3)
        configure_accessible_table(self.cite_table)
        self.cite_table.setHorizontalHeaderLabels(["來源檔名", "頁碼／段落", "相似度"])
        cite_hdr = self.cite_table.horizontalHeader()
        cite_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        cite_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        cite_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.cite_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cite_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.cite_table.currentCellChanged.connect(self._on_cite_selected)
        right_lay.addWidget(self.cite_table, 1)
        right_lay.addWidget(QLabel("選中片段原文："))
        self.snippet_viewer = QTextBrowser()
        self.snippet_viewer.setMaximumHeight(165)
        right_lay.addWidget(self.snippet_viewer)
        self.right_pane = right
        self.right_pane.setVisible(False)
        self.splitter.addWidget(self.right_pane)

        self.splitter.setSizes([340, 680, 360])
        for i in range(self.splitter.count()):
            self.splitter.widget(i).setMinimumWidth(240 if i == 0 else 180)
        root.addWidget(self.splitter, 1)
        self._last_answer: KnowledgeAnswer | None = None
        self.refresh_doc_table()

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合回答來源" if show else "顯示回答來源")
        if show:
            self.splitter.setSizes([320, 440, 360])

    def on_font_changed(self, font_pt: int) -> None:
        self.doc_table.resizeColumnToContents(1)
        self.cite_table.resizeColumnToContents(1)
        self.cite_table.resizeColumnToContents(2)

    def reset_layout(self) -> None:
        self.splitter.setSizes([355, 385, 395])

    def refresh_doc_table(self) -> None:
        docs = self.service.db.list_kb_documents()
        self.doc_table.setRowCount(len(docs))
        for r, d in enumerate(docs):
            name_item = QTableWidgetItem(d["filename"])
            name_item.setData(Qt.ItemDataRole.UserRole, int(d["doc_id"]))
            name_item.setToolTip(str(d.get("source_path") or d["filename"]))
            self.doc_table.setItem(r, 0, name_item)
            cnt_item = QTableWidgetItem(str(d["chunk_count"]))
            cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.doc_table.setItem(r, 1, cnt_item)
        has_docs = len(docs) > 0
        self.btn_remove_selected.setEnabled(has_docs)
        self.btn_export_kb.setEnabled(has_docs)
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
        self.status_message.emit(f"已從知識庫移除「{doc_name}」。")

    def _show_doc_context_menu(self, pos) -> None:
        row = self.doc_table.rowAt(pos.y())
        if row < 0:
            return
        self.doc_table.selectRow(row)
        menu = QMenu(self)
        act_del = QAction("從知識庫移除此文件", self)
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
        try:
            supported, skipped = self.service.collect_supported_files(folder)
        except Exception as exc:
            show_friendly_error(self, "無法掃描資料夾", str(exc))
            return
        if not supported:
            show_friendly_error(
                self,
                "資料夾無支援文件",
                f"在「{folder.name}」及其子資料夾中未找到可讀入的文件格式（支援：.txt / .md / .csv / .doc / .docx / .xlsx / .pdf；已略過 {skipped} 個其他檔案）。",
            )
            return
        self.status_message.emit(
            f"已從「{folder.name}」找到 {len(supported)} 份支援文件（略過 {skipped} 份非支援檔），正在自動寫入知識庫…"
        )
        self.run_in_background(
            self.service.index_folder,
            folder,
            access_role="public",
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
        pairs = [(p, "public") for p in paths]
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

    def on_export_action(self) -> None:
        self.on_export_kb_package()

    def on_export_kb_package(self) -> None:
        if not self.service.db.list_kb_documents():
            show_friendly_error(self, "知識庫為空", "請先讀入至少一份公司文件，再匯出知識庫壓縮包。")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        default_path = str(get_exports_dir("kb_packages") / f"AIWORK_知識庫包_{stamp}.zip")
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "匯出知識庫壓縮包（可分享給新人直接匯入）",
            default_path,
            "知識庫壓縮包 (*.zip)",
        )
        if not out_path:
            return
        self.run_in_background(
            self.service.export_kb_package,
            out_path,
            on_success=self._on_export_kb_done,
            on_error=lambda err: show_friendly_error(self, "匯出知識庫包失敗", err),
        )

    def _on_export_kb_done(self, info: dict) -> None:
        zip_p = info["zip_path"]
        summary = (
            f"知識庫壓縮包已匯出完成！\n\n"
            f"• 檔案位置：{zip_p}\n"
            f"• 包含文件：{info['doc_count']} 份（共 {info['chunk_count']} 個知識片段）\n"
            f"• 附帶原始檔案：{info.get('originals_added', 0)} 份\n\n"
            f"將此 .zip 檔交給新人或同事，點擊「匯入知識庫包 (.zip)」即可秒速完成匯入。"
        )
        self.status_message.emit(f"已匯出知識庫壓縮包：{Path(zip_p).name}")
        show_export_success_dialog(self, "匯出知識庫包完成", summary, primary_file=zip_p)

    def on_import_kb_package(self) -> None:
        zip_file, _ = QFileDialog.getOpenFileName(
            self,
            "選取知識庫壓縮包 (.zip)",
            "",
            "壓縮檔 (*.zip)",
        )
        if not zip_file:
            return
        replace = False
        if self.service.db.list_kb_documents():
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Question)
            box.setWindowTitle("選擇匯入方式")
            box.setText("目前知識庫已有文件，請問要如何匯入這份知識庫壓縮包？")
            btn_merge = box.addButton("合併加入（保留現有）", QMessageBox.ButtonRole.AcceptRole)
            btn_replace = box.addButton("清空後完整替換", QMessageBox.ButtonRole.DestructiveRole)
            btn_cancel = box.addButton("取消", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is btn_cancel or clicked is None:
                return
            replace = clicked is btn_replace
            _ = btn_merge
        self.import_kb_package_file(Path(zip_file), replace_existing=replace)

    def import_kb_package_file(self, zip_path: Path | str, replace_existing: bool = False) -> None:
        self.run_in_background(
            self.service.import_kb_package,
            zip_path,
            replace_existing=replace_existing,
            on_success=self._on_import_kb_done,
            on_error=lambda err: show_friendly_error(self, "匯入知識庫包失敗", err),
        )

    def _on_import_kb_done(self, summary: dict) -> None:
        self.refresh_doc_table()
        msg = f"知識庫包匯入完成：共載入 {summary['indexed_docs']} 份文件、{summary['total_chunks']} 個知識片段。"
        self.status_message.emit(msg)
        QMessageBox.information(self, "匯入知識庫包完成", msg)

    def _on_clear_kb(self) -> None:
        if QMessageBox.question(self, "確認清空", "確定要清除目前所有已索引的知識庫文件嗎？") == QMessageBox.StandardButton.Yes:
            self.service.db.clear_kb()
            self._last_answer = None
            self.meta_label.setText("檢索狀態：待提問")
            self.refresh_doc_table()
            self.answer_browser.clear()
            self.cite_table.setRowCount(0)
            self.snippet_viewer.clear()

    def on_run_action(self) -> None:
        q = self.question_edit.text().strip()
        if not q:
            show_friendly_error(self, "請輸入問題", "請先於上方問題欄輸入您想查詢的公司內部資訊。")
            return
        self.run_in_background(
            self.service.ask,
            q,
            user_role="admin",
            on_success=self._on_answer_ready,
            on_error=lambda err: show_friendly_error(self, "查詢失敗", err),
        )

    def _on_answer_ready(self, ans: KnowledgeAnswer) -> None:
        self._last_answer = ans
        flag = "已找到足夠依據" if ans.has_sufficient_evidence else "查無足夠資料（拒答保護）"
        if "AI" in ans.retrieval_mode:
            mode_zh = ans.retrieval_mode
        elif "Embedding" in ans.retrieval_mode:
            mode_zh = "語意＋全文混合搜尋"
        elif "目錄" in ans.retrieval_mode:
            mode_zh = ans.retrieval_mode
        else:
            mode_zh = "內建全文搜尋"
        self.meta_label.setText(f"搜尋方式：{mode_zh} ｜ 判定：{flag}")
        self.answer_browser.document().setDefaultStyleSheet(
            "body { line-height: 1.65; } h3 { color: #3F6212; margin-top: 10px; margin-bottom: 4px; } li { margin-bottom: 4px; }"
        )
        self.answer_browser.setMarkdown(ans.answer)
        self.cite_table.setRowCount(len(ans.citations))
        for r, c in enumerate(ans.citations):
            self.cite_table.setItem(r, 0, QTableWidgetItem(c.filename))
            self.cite_table.setItem(r, 1, QTableWidgetItem(c.page_or_section))
            sim_item = QTableWidgetItem(f"{int(round(c.score * 100))}%")
            sim_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.cite_table.setItem(r, 2, sim_item)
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
