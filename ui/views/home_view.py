"""Modern streamlined Quick-Start Dashboard Home View (adapts dynamically to active Industry Template)."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.db import WorkbenchDB
from services.workspace_memory import WorkspaceMemoryService
from ui.icons import make_icon
from ui.views.base_view import BaseModuleView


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

    def __init__(
        self,
        db: Optional[WorkbenchDB] = None,
        memory_service: Optional[WorkspaceMemoryService] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.memory_service = memory_service
        self._last_count_summary = "企業 AI 辦公工作台"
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
        m_title = QLabel("🧠 全系統數據自動學習與 AI 管家（跨所有模組）")
        m_title.setStyleSheet("font-size: 11pt; font-weight: 800;")
        self.lbl_mem_status = QLabel("自動消化本機全站數據中…")
        self.lbl_mem_status.setStyleSheet("color: #64748B; font-size: 9pt;")
        btn_relearn = QPushButton("立即重新學習")
        btn_relearn.setProperty("ghost", True)
        btn_relearn.clicked.connect(self._on_relearn_memory)
        m_hdr.addWidget(m_title)
        m_hdr.addStretch()
        m_hdr.addWidget(btn_relearn)
        m_lay.addLayout(m_hdr)
        m_lay.addWidget(self.lbl_mem_status)

        ask_row = QHBoxLayout()
        ask_row.setSpacing(8)
        self.mem_ask_edit = QLineEdit()
        self.mem_ask_edit.setPlaceholderText("💬 問任何關於系統內數據的問題（如：哪些清潔物資庫存偏低？總結目前所有待辦與資產）")
        self.mem_ask_edit.returnPressed.connect(self._on_ask_workspace)
        self.btn_mem_ask = QPushButton("問 AI 管家")
        self.btn_mem_ask.setProperty("teal", True)
        self.btn_mem_ask.clicked.connect(self._on_ask_workspace)
        ask_row.addWidget(self.mem_ask_edit, 1)
        ask_row.addWidget(self.btn_mem_ask, 0)
        m_lay.addLayout(ask_row)

        self.lbl_mem_answer = QLabel("")
        self.lbl_mem_answer.setTextFormat(Qt.TextFormat.MarkdownText)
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
            icon_lbl.setPixmap(make_icon(icon_name, color="#2563EB", size=20).pixmap(20, 20))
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
                self.lbl_mem_status.setText(
                    f"已自動學習全站數據（{snap['learned_at']}）：物資 {c['inventory']} 項（偏低 {c['low_stock']}）· "
                    f"派班 {c['dispatches']} 筆 · 員工 {c['employees']} 人 · 報價 {c['quotes']} 份 · "
                    f"鏡頭 {c['cameras']} 支 · 知識庫 {c['kb_docs']} 份"
                )
        except Exception:
            pass

    def _on_relearn_memory(self) -> None:
        if self.memory_service is None:
            return
        snap = self.memory_service.learn_from_workspace()
        self.on_refresh()
        self.lbl_mem_answer.setText(
            f"已完成全系統數據重新學習（{snap['learned_at']}）：\n"
            + "\n".join(f"• {m['category']}：{m['summary']}" for m in snap["memories"])
        )
        self.lbl_mem_answer.setVisible(True)
        self.status_message.emit("系統已完成全站數據自我學習。")

    def _on_ask_workspace(self) -> None:
        if self.memory_service is None:
            return
        q = self.mem_ask_edit.text().strip() or "請總結目前系統內所有數據與待處理事項"
        self.btn_mem_ask.setEnabled(False)
        self.btn_mem_ask.setText("分析中…")

        def _done(ans: object) -> None:
            self.btn_mem_ask.setEnabled(True)
            self.btn_mem_ask.setText("問 AI 管家")
            self.lbl_mem_answer.setText(str(ans or ""))
            self.lbl_mem_answer.setVisible(True)

        def _err(msg: str) -> None:
            self.btn_mem_ask.setEnabled(True)
            self.btn_mem_ask.setText("問 AI 管家")
            self.lbl_mem_answer.setText(f"查詢失敗：{msg}")
            self.lbl_mem_answer.setVisible(True)

        self.run_in_background(
            self.memory_service.ask_workspace,
            q,
            pass_callbacks=False,
            on_success=_done,
            on_error=_err,
        )

    def on_load_sample_data(self) -> None:
        QMessageBox.information(
            self,
            "請先選擇一項工具",
            "您目前位於「工作台總覽」，請先點選下方任一快速入口進入作業。",
        )
