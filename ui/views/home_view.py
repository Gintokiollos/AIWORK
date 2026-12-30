"""Modern streamlined Quick-Start Dashboard Home View (adapts dynamically to active Industry Template)."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.db import WorkbenchDB
from services.workspace_memory import WorkspaceMemoryService
from ui.icons import make_icon
from ui.views.base_view import BaseModuleView
from ui.widgets.common import linkify_local_paths_markdown, open_local_or_web_link


# Candidate quick cards: (module_key, stack_index, icon_name, tag, title, desc, btn_text)
ALL_QUICK_CARDS = [
    (
        "dispatch",
        9,
        "map_pin",
        "清潔／外勤",
        "外勤派班與照片打卡",
        "建立外勤派班、員工手機掃碼拍照打卡與主管驗收。",
        "開啟派班打卡",
    ),
    (
        "inventory",
        11,
        "folder",
        "清潔物資",
        "物資清點與對話入庫",
        "用白話輸入進貨／領用／盤點，自動入庫並即時同步 CSV。",
        "開啟物資清點",
    ),
    (
        "cctv",
        10,
        "video",
        "監控安防",
        "本地網路監控電視牆",
        "自動搜尋同網段監控鏡頭，並依螢幕數自動全屏或 1分2／1分4 分配。",
        "開啟監控電視牆",
    ),
    (
        "report",
        2,
        "radar",
        "每日商機",
        "標書與新聞日報",
        "自動篩查澳門 5 大官方招標網與新聞，產出 1 頁主管簡報。",
        "開啟標書情報",
    ),
    (
        "quote",
        1,
        "quote",
        "精算報價",
        "原版 Word 報價單",
        "貼上客戶詢價，程式精算多幣別總價並套入公司原版範本。",
        "進入報價方案",
    ),
    (
        "image",
        4,
        "blueprint",
        "現場工程",
        "工程巡查與審圖",
        "批次分析工地照片、PDF 與 CAD 圖檔，匯出圖文整改報告。",
        "進入工程巡查",
    ),
    (
        "hr",
        8,
        "users",
        "人事管理",
        "人力資源與證照",
        "管理員工名冊、職安卡／藍卡到期預警、請假審批、薪資試算與 AI 履歷篩選。",
        "進入人力資源",
    ),
    (
        "kb",
        6,
        "book",
        "企業知識",
        "公司知識庫問答",
        "讀入公司規章與產品型錄，精準查詢並嚴格附原文出處。",
        "前往知識庫",
    ),
    (
        "doc",
        5,
        "folder",
        "文檔歸檔",
        "文檔拆解自動歸檔",
        "批次讀取 Word / Excel / PDF，自動辨識公司並歸檔整理。",
        "前往文檔歸檔",
    ),
]


class HomeView(BaseModuleView):
    """Clean single-screen start dashboard: live KPIs, daily alerts, and template-aware quick cards."""

    navigate_to = Signal(int)  # module stack index
    open_quick_setup = Signal()

    def __init__(
        self,
        db: Optional[WorkbenchDB] = None,
        memory_service: Optional[WorkspaceMemoryService] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.memory_service = memory_service
        self._last_count_summary = "中小企 AI 工作台"
        self._enabled_keys: set[str] = {c[0] for c in ALL_QUICK_CARDS}

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 16, 20, 18)
        root.setSpacing(14)

        # ---- Compact Welcome + Primary CTA ----
        hero = QFrame()
        hero.setObjectName("HeroCard")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(20, 14, 20, 14)
        h_lay.setSpacing(14)

        hero_txt = QVBoxLayout()
        hero_txt.setSpacing(4)
        h_title = QLabel("歡迎回來！AI 負責跑腿整理，主管負責審核拍板")
        h_title.setStyleSheet("font-size: 13.5pt; font-weight: 800;")
        h_title.setWordWrap(True)
        self.lbl_today_alert = QLabel("今日待辦：所有模組就緒，可由下方快速入口或左側導覽啟動作業。")
        self.lbl_today_alert.setStyleSheet("color: #475569;")
        self.lbl_today_alert.setWordWrap(True)
        hero_txt.addWidget(h_title)
        hero_txt.addWidget(self.lbl_today_alert)
        h_lay.addLayout(hero_txt, 1)

        self._hero_target_stack: int = 1
        btn_wizard = QPushButton("30 秒新手設定")
        btn_wizard.setProperty("ghost", True)
        btn_wizard.setToolTip("一鍵選公司類型隱藏多餘模組，並快速貼上公司 API Key")
        btn_wizard.clicked.connect(self.open_quick_setup.emit)
        h_lay.addWidget(btn_wizard)

        self.hero_cta = QPushButton("開始報價方案 →")
        self.hero_cta.setProperty("primary", True)
        self.hero_cta.clicked.connect(lambda: self.navigate_to.emit(self._hero_target_stack))
        h_lay.addWidget(self.hero_cta)
        root.addWidget(hero)

        # ---- Live Workspace KPI Strip ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(10)
        self._kpi_vals: dict[str, QLabel] = {}
        for key, label in [
            ("products", "價目表品項"),
            ("quotes", "已存報價單"),
            ("employees", "在職員工"),
            ("hr_alerts", "證照／待審提醒"),
            ("dispatches", "外勤派班單"),
        ]:
            tile = QFrame()
            tile.setObjectName("MetricTile")
            tl = QVBoxLayout(tile)
            tl.setContentsMargins(12, 8, 12, 8)
            tl.setSpacing(2)
            l_title = QLabel(label)
            l_title.setStyleSheet("color: #64748B; font-size: 9pt; font-weight: 600;")
            l_val = QLabel("0")
            l_val.setStyleSheet("font-size: 15pt; font-weight: 800;")
            tl.addWidget(l_title)
            tl.addWidget(l_val)
            self._kpi_vals[key] = l_val
            kpi_row.addWidget(tile, 1)
        root.addLayout(kpi_row)

        # ---- Cross-Module Self-Learning AI Brain Card ----
        mem_card = QFrame()
        mem_card.setObjectName("FeatureCard")
        m_lay = QVBoxLayout(mem_card)
        m_lay.setContentsMargins(16, 12, 16, 12)
        m_lay.setSpacing(8)

        m_hdr = QHBoxLayout()
        m_title = QLabel("🧠 全系統自學習 AI 管家（越用越懂您的習慣 · 全模組自動套用）")
        m_title.setStyleSheet("font-size: 11pt; font-weight: 800;")
        self.lbl_mem_status = QLabel("自動消化本機全站數據與使用習慣中…")
        self.lbl_mem_status.setStyleSheet("color: #64748B; font-size: 9pt;")
        self.btn_manage_habits = QPushButton("管理已學習慣 (0)")
        self.btn_manage_habits.setProperty("ghost", True)
        self.btn_manage_habits.clicked.connect(self._on_manage_habits)
        self.btn_relearn = QPushButton("深度反思學習")
        self.btn_relearn.setProperty("ghost", True)
        self.btn_relearn.clicked.connect(self._on_relearn_memory)
        m_hdr.addWidget(m_title)
        m_hdr.addStretch()
        m_hdr.addWidget(self.btn_manage_habits)
        m_hdr.addWidget(self.btn_relearn)
        m_lay.addLayout(m_hdr)
        m_lay.addWidget(self.lbl_mem_status)

        ask_row = QHBoxLayout()
        ask_row.setSpacing(8)
        self.mem_ask_edit = QLineEdit()
        self.mem_ask_edit.setPlaceholderText("💬 問全站數據問題，或直接教 AI 習慣（如：記住以後報價預設用 MOP、摘要用三點條列）")
        self.mem_ask_edit.returnPressed.connect(self._on_ask_workspace)
        self.btn_mem_ask = QPushButton("問 AI ／ 教習慣")
        self.btn_mem_ask.setProperty("teal", True)
        self.btn_mem_ask.clicked.connect(self._on_ask_workspace)
        ask_row.addWidget(self.mem_ask_edit, 1)
        ask_row.addWidget(self.btn_mem_ask, 0)
        m_lay.addLayout(ask_row)

        # Quick one-click prompt chips so beginners never face a blank box
        chips_row = QHBoxLayout()
        chips_row.setSpacing(6)
        chip_lbl = QLabel("一鍵試用：")
        chip_lbl.setStyleSheet("color: #64748B; font-size: 8.5pt;")
        chips_row.addWidget(chip_lbl)
        for c_title, c_prompt in [
            ("查低庫存物資", "目前有哪些清潔物資庫存偏低需要補貨？"),
            ("查待驗收派班", "目前有幾筆外勤派班待主管驗收？"),
            ("教 AI 報價習慣", "記住：以後報價摘要一律用三點條列"),
        ]:
            cb = QPushButton(c_title)
            cb.setProperty("ghost", True)
            cb.setStyleSheet("font-size: 8.5pt; padding: 3px 10px; border-radius: 999px;")
            cb.clicked.connect(lambda _c=False, p=c_prompt: (self.mem_ask_edit.setText(p), self._on_ask_workspace()))
            chips_row.addWidget(cb)
        chips_row.addStretch()
        m_lay.addLayout(chips_row)

        self.lbl_mem_answer = QLabel("")
        self.lbl_mem_answer.setTextFormat(Qt.TextFormat.MarkdownText)
        self.lbl_mem_answer.setOpenExternalLinks(False)
        self.lbl_mem_answer.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.lbl_mem_answer.linkActivated.connect(open_local_or_web_link)
        self.lbl_mem_answer.setWordWrap(True)
        self.lbl_mem_answer.setStyleSheet(
            "background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 8px; padding: 8px 10px; color: #1E293B;"
        )
        self.lbl_mem_answer.setVisible(False)
        m_lay.addWidget(self.lbl_mem_answer)
        root.addWidget(mem_card)

        # ---- Quick Launch 2x2 Grid (Dynamically filtered by Industry Profile) ----
        sec_hdr = QLabel("常用作業快速入口（依目前行業模版顯示）")
        sec_hdr.setStyleSheet("font-size: 11.5pt; font-weight: 800;")
        root.addWidget(sec_hdr)

        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(12)
        root.addWidget(self._grid_host)

        root.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.apply_enabled_modules(self._enabled_keys)
        self.on_refresh()

    def apply_enabled_modules(self, enabled_keys: set[str]) -> None:
        self._enabled_keys = set(enabled_keys)
        while self._grid.count():
            item = self._grid.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        chosen = [c for c in ALL_QUICK_CARDS if c[0] in self._enabled_keys][:4]
        if "quote" in self._enabled_keys:
            self._hero_target_stack = 1
            self.hero_cta.setText("開始報價方案 →")
            self.hero_cta.setVisible(True)
        elif chosen:
            self._hero_target_stack = chosen[0][1]
            self.hero_cta.setText(f"{chosen[0][6]} →")
            self.hero_cta.setVisible(True)
        else:
            self.hero_cta.setVisible(False)
        for idx, (_mkey, target_stack, icon_name, tag_text, title, desc, btn_text) in enumerate(chosen):
            card = QFrame()
            card.setObjectName("FeatureCard")
            c_lay = QVBoxLayout(card)
            c_lay.setContentsMargins(16, 14, 16, 14)
            c_lay.setSpacing(8)

            top_r = QHBoxLayout()
            icon_lbl = QLabel()
            icon_lbl.setPixmap(make_icon(icon_name, color="#5D9600", size=20).pixmap(20, 20))
            tag_lbl = QLabel(tag_text)
            tag_lbl.setObjectName("PillTag")
            top_r.addWidget(icon_lbl)
            top_r.addWidget(tag_lbl)
            top_r.addStretch()
            c_lay.addLayout(top_r)

            t_lbl = QLabel(title)
            t_lbl.setStyleSheet("font-size: 11.5pt; font-weight: 700;")
            c_lay.addWidget(t_lbl)

            d_lbl = QLabel(desc)
            d_lbl.setStyleSheet("color: #64748B;")
            d_lbl.setWordWrap(True)
            c_lay.addWidget(d_lbl, 1)

            btn = QPushButton(btn_text)
            btn.clicked.connect(lambda _checked=False, s=target_stack: self.navigate_to.emit(s))
            c_lay.addWidget(btn)
            self._grid.addWidget(card, idx // 2, idx % 2)

    def on_refresh(self) -> None:
        if self.db is None:
            return
        try:
            self._kpi_vals["products"].setText(str(len(self.db.list_products(include_inactive=True))))
            self._kpi_vals["quotes"].setText(str(len(self.db.list_quotes(200))))
            emps = self.db.list_hr_employees() if hasattr(self.db, "list_hr_employees") else []
            active_emps = [e for e in emps if e.get("status") != "離職"]
            self._kpi_vals["employees"].setText(str(len(active_emps)))

            dispatches = self.db.list_field_dispatches(200) if hasattr(self.db, "list_field_dispatches") else []
            self._kpi_vals["dispatches"].setText(str(len(dispatches)))

            pending_leaves = 0
            expiring_certs = 0
            if hasattr(self.db, "count_hr_alerts"):
                expiring_certs, pending_leaves = self.db.count_hr_alerts(within_days=30)
            total_alerts = expiring_certs + pending_leaves
            self._kpi_vals["hr_alerts"].setText(str(total_alerts))

            if total_alerts > 0:
                self.lbl_today_alert.setText(
                    f"今日待辦提醒：有 {expiring_certs} 張證照即將於 30 天內到期，"
                    f"{pending_leaves} 筆請假待審批（外勤派班單共 {len(dispatches)} 筆）。"
                )
            else:
                self.lbl_today_alert.setText(
                    "今日待辦：目前無緊急證照到期或待審請假，可由下方快速入口或左側切換行業模版。"
                )
            if self.memory_service is not None:
                snap = self.memory_service.learn_from_workspace()
                c = snap["counts"]
                self.btn_manage_habits.setText(f"管理已學習慣 ({c.get('habits', 0)})")
                self.lbl_mem_status.setText(
                    f"已自動學習全站數據與 {c.get('habits', 0)} 條習慣（{snap['learned_at']}）："
                    f"物資 {c['inventory']} 項（偏低 {c['low_stock']}）· 派班 {c['dispatches']} 筆 · "
                    f"員工 {c['employees']} 人 · 報價 {c['quotes']} 份 · 鏡頭 {c['cameras']} 支 · 知識庫 {c['kb_docs']} 份"
                )
        except Exception:
            pass

    def _on_manage_habits(self) -> None:
        if self.memory_service is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("AI 已學習的使用者習慣與偏好（全模組自動套用）")
        dlg.resize(700, 440)
        lay = QVBoxLayout(dlg)

        tip = QLabel("這裡列出 AI 自動從您的操作中學到的習慣，以及您手動教導的偏好規則。全系統所有 AI 模組都會優先遵循；若有不需要的習慣可直接刪除。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #475569;")
        lay.addWidget(tip)

        add_row = QHBoxLayout()
        new_edit = QLineEdit()
        new_edit.setPlaceholderText("輸入新習慣規則（例如：報價摘要請用三點條列、漂白水一律放總倉）")
        btn_add = QPushButton("新增習慣")
        btn_add.setProperty("primary", True)
        add_row.addWidget(new_edit, 1)
        add_row.addWidget(btn_add)
        lay.addLayout(add_row)

        tbl = QTableWidget(0, 4)
        tbl.setHorizontalHeaderLabels(["來源", "領域", "已學習習慣內容", "次數"])
        tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        tbl.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        tbl.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        lay.addWidget(tbl, 1)

        habit_ids: list[int] = []

        def _reload() -> None:
            habits = self.memory_service.list_habits(limit=100)
            habit_ids.clear()
            tbl.setRowCount(len(habits))
            for r, h in enumerate(habits):
                habit_ids.append(int(h["habit_id"]))
                src_txt = "手動教導" if h.get("source") == "user" else "自動觀察"
                tbl.setItem(r, 0, QTableWidgetItem(src_txt))
                tbl.setItem(r, 1, QTableWidgetItem(str(h.get("domain") or "general")))
                tbl.setItem(r, 2, QTableWidgetItem(str(h.get("instruction") or "")))
                tbl.setItem(r, 3, QTableWidgetItem(str(h.get("hit_count") or 1)))
            self.btn_manage_habits.setText(f"管理已學習慣 ({len(habits)})")

        def _add() -> None:
            txt = new_edit.text().strip()
            if not txt:
                return
            self.memory_service.teach_habit(txt)
            new_edit.clear()
            _reload()

        def _del() -> None:
            row = tbl.currentRow()
            if 0 <= row < len(habit_ids):
                self.memory_service.delete_habit(habit_ids[row])
                _reload()

        btn_add.clicked.connect(_add)
        new_edit.returnPressed.connect(_add)

        foot = QHBoxLayout()
        btn_del = QPushButton("刪除選取習慣")
        btn_del.setProperty("danger", True)
        btn_del.clicked.connect(_del)
        btn_close = QPushButton("關閉")
        btn_close.clicked.connect(dlg.accept)
        foot.addWidget(btn_del)
        foot.addStretch()
        foot.addWidget(btn_close)
        lay.addLayout(foot)

        _reload()
        dlg.exec()
        self.on_refresh()

    def _on_relearn_memory(self) -> None:
        if self.memory_service is None:
            return
        self.btn_relearn.setEnabled(False)
        self.btn_relearn.setText("反思學習中…")
        self.status_message.emit("正在背景深度反思全站數據與工作習慣…")

        def _done(snap: object) -> None:
            self.btn_relearn.setEnabled(True)
            self.btn_relearn.setText("深度反思學習")
            if isinstance(snap, dict):
                self.on_refresh()
                self.lbl_mem_answer.setText(
                    f"已完成全系統深度反思學習（{snap['learned_at']}，累積 {snap['counts'].get('habits', 0)} 條習慣）：\n"
                    + "\n".join(f"• {m['category']}：{m['summary']}" for m in snap["memories"])
                )
                self.lbl_mem_answer.setVisible(True)
                self.status_message.emit("系統已完成全站數據與使用者習慣自我學習。")

        def _err(msg: str) -> None:
            self.btn_relearn.setEnabled(True)
            self.btn_relearn.setText("深度反思學習")
            self.lbl_mem_answer.setText(f"深度反思失敗：{msg}")
            self.lbl_mem_answer.setVisible(True)

        def _relearn_cancelled() -> None:
            self.btn_relearn.setEnabled(True)
            self.btn_relearn.setText("深度反思學習")
            self.status_message.emit("已取消深度反思學習。")

        self.run_in_background(
            self.memory_service.learn_from_workspace,
            allow_llm_reflection=True,
            distill_habits=True,
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
            on_cancel=_relearn_cancelled,
        )

    def _on_ask_workspace(self) -> None:
        if self.memory_service is None:
            return
        q = self.mem_ask_edit.text().strip() or "請總結目前系統內所有數據與待處理事項"
        self.btn_mem_ask.setEnabled(False)
        self.btn_mem_ask.setText("分析中…")

        def _done(ans: object) -> None:
            self.btn_mem_ask.setEnabled(True)
            self.btn_mem_ask.setText("問 AI ／ 教習慣")
            self.lbl_mem_answer.setText(linkify_local_paths_markdown(str(ans or "")))
            self.lbl_mem_answer.setVisible(True)
            self.on_refresh()

        def _err(msg: str) -> None:
            self.btn_mem_ask.setEnabled(True)
            self.btn_mem_ask.setText("問 AI ／ 教習慣")
            self.lbl_mem_answer.setText(f"查詢失敗：{msg}")
            self.lbl_mem_answer.setVisible(True)

        def _ask_cancelled() -> None:
            self.btn_mem_ask.setEnabled(True)
            self.btn_mem_ask.setText("問 AI ／ 教習慣")
            self.status_message.emit("已取消 AI 管家查詢。")

        self.run_in_background(
            self.memory_service.ask_workspace,
            q,
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
            on_cancel=_ask_cancelled,
        )

    def on_load_sample_data(self) -> None:
        QMessageBox.information(
            self,
            "請先選擇一項工具",
            "您目前位於「工作台總覽」，請先點選下方任一快速入口進入作業。",
        )
