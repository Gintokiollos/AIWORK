"""Module 12 View: Standalone AI Universal Search (Local Files + Workbench DB + Optional Web)."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from services.ai_search_service import AISearchResult, AISearchService, SearchHit
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    linkify_local_paths_markdown,
    open_local_or_web_link,
    reveal_in_file_manager,
    show_friendly_error,
)


class AISearchView(BaseModuleView):
    """Spotlight-like universal AI search across local folders, workbench data, and optional web."""

    def __init__(self, service: AISearchService, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.service = service
        self._custom_folders: List[Path] = []
        self._last_hits: List[SearchHit] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 10, 14, 10)
        root.setSpacing(10)

        root.addWidget(
            create_step_guide(
                "AI 萬能搜尋：直接用白話輸入您想找的任何資料（本機 Word/Excel/PDF 文件、系統內報價／物資／派班／員工資料，或公開網頁），AI 自動幫您找出來並整理重點；雙擊結果可直接開啟原檔或網頁！"
            )
        )

        # ---- Primary Search Bar ----
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.query_edit = QLineEdit()
        self.query_edit.setPlaceholderText("輸入您想找的內容（例如：皇朝大廈報價單、漂白水庫存、澳門空調招標補助）…")
        self.query_edit.setMinimumHeight(38)
        self.query_edit.returnPressed.connect(self.on_run_action)

        self.btn_search = QPushButton("AI 開始搜尋")
        self.btn_search.setProperty("primary", True)
        self.btn_search.setMinimumHeight(38)
        self.btn_search.setMinimumWidth(120)
        self.btn_search.clicked.connect(self.on_run_action)

        search_row.addWidget(self.query_edit, 1)
        search_row.addWidget(self.btn_search, 0)
        root.addLayout(search_row)

        # ---- Source Toggles + Local Folder Picker ----
        opts = FlowLayout(h_spacing=10, v_spacing=6)
        self.chk_local = QCheckBox("搜尋本機文件（Word/.doc/Excel/PDF/TXT）")
        self.chk_local.setChecked(True)
        self.chk_db = QCheckBox("搜尋系統業務資料（物資／派班／報價／員工／知識庫）")
        self.chk_db.setChecked(True)
        self.chk_web = QCheckBox("同時搜尋外網公開資訊")
        self.chk_web.setChecked(False)

        self.btn_pick_folder = QPushButton("選擇本機搜尋資料夾…")
        self.btn_pick_folder.setProperty("ghost", True)
        self.btn_pick_folder.clicked.connect(self._on_pick_folder)

        self.lbl_folder = QLabel("本機範圍：系統歸檔與輸出資料夾")
        self.lbl_folder.setStyleSheet("color: #64748B; font-size: 9pt;")

        for w in (self.chk_local, self.chk_db, self.chk_web, self.btn_pick_folder, self.lbl_folder):
            opts.addWidget(w)
        root.addLayout(opts)

        # ---- Quick Example Chips ----
        chips = QHBoxLayout()
        chips.setSpacing(6)
        lbl_c = QLabel("試試看：")
        lbl_c.setStyleSheet("color: #64748B; font-size: 8.5pt;")
        chips.addWidget(lbl_c)
        for title, sample_q, use_web in [
            ("找本機報價／合約文件", "報價 合約", False),
            ("查物資庫存與外勤派班", "漂白水 皇朝", False),
            ("搜澳門最新節能補助", "澳門 環保節能 補助 招標", True),
        ]:
            b = QPushButton(title)
            b.setProperty("ghost", True)
            b.setStyleSheet("font-size: 8.5pt; padding: 3px 10px; border-radius: 999px;")
            b.clicked.connect(
                lambda _c=False, sq=sample_q, uw=use_web: self._run_sample(sq, uw)
            )
            chips.addWidget(b)
        chips.addStretch()
        root.addLayout(chips)

        # ---- AI Synthesized Answer Card ----
        ans_card = QFrame()
        ans_card.setObjectName("FeatureCard")
        a_lay = QVBoxLayout(ans_card)
        a_lay.setContentsMargins(14, 10, 14, 10)
        a_lay.setSpacing(4)
        a_hdr = QLabel("AI 智慧整理回答（嚴格依據下方搜尋結果）")
        a_hdr.setStyleSheet("font-weight: 800; color: #0F2A4A; font-size: 10pt;")
        self.lbl_answer = QLabel("請在上方輸入您想找的資料，按下「AI 開始搜尋」。")
        self.lbl_answer.setTextFormat(Qt.TextFormat.MarkdownText)
        self.lbl_answer.setOpenExternalLinks(False)
        self.lbl_answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.lbl_answer.linkActivated.connect(open_local_or_web_link)
        self.lbl_answer.setWordWrap(True)
        self.lbl_answer.setStyleSheet("color: #1E293B; line-height: 1.5;")
        a_lay.addWidget(a_hdr)
        a_lay.addWidget(self.lbl_answer)
        root.addWidget(ans_card)

        # ---- Results Table (Double-click to open file / URL) ----
        self.table = QTableWidget(0, 4)
        configure_accessible_table(self.table)
        self.table.setHorizontalHeaderLabels(["來源類型", "名稱／標題", "內容摘要", "位置／連結（雙擊開啟）"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(self._on_open_row)
        root.addWidget(self.table, 1)

    def _run_sample(self, query: str, use_web: bool) -> None:
        self.query_edit.setText(query)
        self.chk_web.setChecked(use_web)
        self.on_run_action()

    def _on_pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "選擇要納入 AI 搜尋的本機資料夾")
        if not folder:
            return
        p = Path(folder)
        self._custom_folders = [p]
        self.lbl_folder.setText(f"本機範圍：{p.name}（含子資料夾）")
        self.status_message.emit(f"已設定本機搜尋資料夾：{p}")

    def on_run_action(self) -> None:
        q = self.query_edit.text().strip()
        if not q:
            show_friendly_error(self, "尚未輸入搜尋內容", "請輸入想找的文件名稱、關鍵字或問題。")
            return
        if not (self.chk_local.isChecked() or self.chk_db.isChecked() or self.chk_web.isChecked()):
            show_friendly_error(self, "請至少勾選一個搜尋來源", "請勾選本機文件、系統業務資料或外網搜尋。")
            return

        self.btn_search.setEnabled(False)
        self.btn_search.setText("搜尋中…")
        self.lbl_answer.setText("正在掃描本機文件與系統資料，請稍候…")

        folders = list(self._custom_folders) if self._custom_folders else None
        def _on_cancelled() -> None:
            self.btn_search.setEnabled(True)
            self.btn_search.setText("AI 開始搜尋")
            self.status_message.emit("已取消 AI 搜尋。")

        self.run_in_background(
            self.service.search,
            q,
            search_local=self.chk_local.isChecked(),
            search_db=self.chk_db.isChecked(),
            search_web=self.chk_web.isChecked(),
            local_folders=folders,
            pass_callbacks=False,
            on_success=self._on_search_done,
            on_error=self._on_search_err,
            on_cancel=_on_cancelled,
        )

    def _on_search_done(self, res: object) -> None:
        self.btn_search.setEnabled(True)
        self.btn_search.setText("AI 開始搜尋")
        if not isinstance(res, AISearchResult):
            return
        self._last_hits = list(res.hits)
        self.lbl_answer.setText(linkify_local_paths_markdown(res.ai_answer))
        self.table.setRowCount(len(res.hits))
        for r, h in enumerate(res.hits):
            vals = [h.source_label, h.title, h.snippet, h.location]
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if c == 0:
                    if h.source_type == "local_file":
                        cell.setForeground(QColor("#1D4ED8"))
                    elif h.source_type == "web":
                        cell.setForeground(QColor("#0F766E"))
                    else:
                        cell.setForeground(QColor("#7C3AED"))
                self.table.setItem(r, c, cell)
        c = res.counts
        summary = (
            f"找到 {len(res.hits)} 筆（本機文件 {c.get('local_file', 0)} · "
            f"系統資料 {c.get('workbench_db', 0)} · 外網 {c.get('web', 0)}）"
        )
        self.emit_count_summary(summary)
        self.status_message.emit(f"AI 萬能搜尋完成：{summary}")

    def _on_search_err(self, msg: str) -> None:
        self.btn_search.setEnabled(True)
        self.btn_search.setText("AI 開始搜尋")
        self.lbl_answer.setText(f"搜尋失敗：{msg}")
        show_friendly_error(self, "搜尋失敗", msg)

    def _on_open_row(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self._last_hits)):
            return
        target = self._last_hits[row].open_target.strip()
        if not target:
            return
        if target.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(target))
        elif Path(target).exists():
            reveal_in_file_manager(target)
