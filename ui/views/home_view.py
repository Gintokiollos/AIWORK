"""Modern 2026 Quick-Start Dashboard Home View grouped by business categories."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core.db import WorkbenchDB
from ui.icons import make_icon
from ui.views.base_view import BaseModuleView


# Grouped by real company workflows — matches sidebar stack indices 1..6 cleanly
CATEGORY_SECTIONS = [
    (
        "客戶商機",
        "從商機探索、自動報價提案到短影音行銷一站完成",
        [
            (
                1,
                "quote",
                "報價提案",
                "自動報價方案",
                "套用公司價目表及常用套組精算多幣別報價，一鍵產出正式 Word 報價單及客戶 AI 提案書。",
                "進入報價方案",
                True,
            ),
            (
                2,
                "radar",
                "標書情報",
                "行業標書情報雷達",
                "自動搜尋政府公開標書、澳門日報及行業視頻，依業務相關度評分整理，支援郵件／Webhook 推送。",
                "開啟標書情報",
                True,
            ),
            (
                3,
                "video",
                "短片剪輯",
                "AI 腳本短片剪輯",
                "規劃每幕分鏡腳本，或匯入長影片由 AI 挑出業務精華片段，透過本機 FFmpeg 一鍵剪成短片。",
                "開啟腳本剪輯",
                True,
            ),
        ],
    ),
    (
        "物業工程",
        "針對現場巡查照片、PDF 工程藍圖、CAD 平面圖的檢查整改閉環",
        [
            (
                4,
                "blueprint",
                "工程巡查",
                "工程圖／物業巡查分析",
                "支援現場照片、PDF 工程圖、CAD (.dxf) 圖層點位統計，自動產出客戶圖文巡查報告及內部整改追蹤表。",
                "進入工程巡查",
                True,
            ),
        ],
    ),
    (
        "內部資料",
        "沉澱公司檔案及產品型錄，建立部門權限隔離的內部作業底座",
        [
            (
                5,
                "folder",
                "文檔歸檔",
                "文檔拆解自動歸檔",
                "批次讀取 Word (.doc/.docx)、Excel、PDF，自動辨識歸屬公司、智慧重命名歸檔並整理待辦。",
                "前往文檔歸檔",
                False,
            ),
            (
                6,
                "book",
                "企業知識",
                "公司知識庫問答",
                "讀入公司簡介、產品型錄及內部規章，依部門權限精準查詢並附原文出處，查無依據絕不編造。",
                "前往企業知識庫",
                False,
            ),
        ],
    ),
]


class HomeView(BaseModuleView):
    """Modern SaaS-style start dashboard organized by business categories."""

    navigate_to = Signal(int)  # module stack index

    def __init__(self, db: Optional[WorkbenchDB] = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.db = db
        self._last_count_summary = "企業 AI 辦公工作台"

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(20, 18, 20, 22)
        root.setSpacing(16)

        # ---- Hero Welcome Banner ----
        hero = QFrame()
        hero.setObjectName("HeroCard")
        h_lay = QHBoxLayout(hero)
        h_lay.setContentsMargins(22, 18, 22, 18)
        h_lay.setSpacing(16)

        hero_txt = QVBoxLayout()
        hero_txt.setSpacing(6)
        h_title = QLabel("歡迎回來！依業務場景快速啟動企業自動化 AI 工作台")
        h_title.setStyleSheet("font-size: 14.5pt; font-weight: 800;")
        h_title.setWordWrap(True)
        h_sub = QLabel(
            "功能已依「客戶商機」、「物業工程」、「內部資料」三大場景分類，點選下方任一卡片即可立即作業。"
        )
        h_sub.setStyleSheet("color: #475569;")
        h_sub.setWordWrap(True)
        hero_txt.addWidget(h_title)
        hero_txt.addWidget(h_sub)
        h_lay.addLayout(hero_txt, 1)

        hero_cta = QPushButton("快速產出報價方案 →")
        hero_cta.setProperty("teal", True)
        hero_cta.clicked.connect(lambda: self.navigate_to.emit(1))
        h_lay.addWidget(hero_cta)
        root.addWidget(hero)

        # ---- Live Workspace KPI Strip ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self._kpi_vals: dict[str, QLabel] = {}
        for key, label in [
            ("products", "價目表品項"),
            ("quotes", "已存報價單"),
            ("kb_docs", "知識庫文件"),
            ("tasks", "累積完成任務"),
        ]:
            tile = QFrame()
            tile.setObjectName("MetricTile")
            tl = QVBoxLayout(tile)
            tl.setContentsMargins(14, 10, 14, 10)
            tl.setSpacing(2)
            l_title = QLabel(label)
            l_title.setStyleSheet("color: #64748B; font-size: 9.5pt; font-weight: 600;")
            l_val = QLabel("0")
            l_val.setStyleSheet("font-size: 16pt; font-weight: 800;")
            tl.addWidget(l_title)
            tl.addWidget(l_val)
            self._kpi_vals[key] = l_val
            kpi_row.addWidget(tile, 1)
        root.addLayout(kpi_row)

        # ---- Categorized Feature Sections ----
        for sec_title, sec_sub, cards in CATEGORY_SECTIONS:
            sec_hdr = QHBoxLayout()
            sec_hdr.setSpacing(10)
            st_lbl = QLabel(sec_title)
            st_lbl.setStyleSheet("font-size: 12pt; font-weight: 800;")
            ss_lbl = QLabel(sec_sub)
            ss_lbl.setStyleSheet("color: #64748B; font-size: 9.5pt;")
            sec_hdr.addWidget(st_lbl)
            sec_hdr.addWidget(ss_lbl, 1)
            root.addLayout(sec_hdr)

            grid = QGridLayout()
            grid.setSpacing(12)
            cols = 3 if len(cards) == 3 else (2 if len(cards) == 2 else 1)
            for idx, (target_stack, icon_name, tag_text, title, desc, btn_text, is_primary) in enumerate(cards):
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
                t_lbl.setWordWrap(True)
                c_lay.addWidget(t_lbl)

                d_lbl = QLabel(desc)
                d_lbl.setStyleSheet("color: #64748B;")
                d_lbl.setWordWrap(True)
                c_lay.addWidget(d_lbl, 1)

                btn = QPushButton(btn_text)
                if is_primary:
                    btn.setProperty("primary", True)
                btn.clicked.connect(lambda _checked=False, s=target_stack: self.navigate_to.emit(s))
                c_lay.addWidget(btn)
                grid.addWidget(card, idx // cols, idx % cols)
            root.addLayout(grid)

        root.addStretch()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        self.on_refresh()

    def on_refresh(self) -> None:
        if self.db is None:
            return
        try:
            self._kpi_vals["products"].setText(str(len(self.db.list_products(include_inactive=True))))
            self._kpi_vals["quotes"].setText(str(len(self.db.list_quotes(200))))
            self._kpi_vals["kb_docs"].setText(str(len(self.db.list_kb_documents())))
            self._kpi_vals["tasks"].setText(str(len(self.db.list_task_logs(500))))
        except Exception:
            pass

    def on_load_sample_data(self) -> None:
        QMessageBox.information(
            self,
            "請先選擇一項工具",
            "您目前位於「工作台總覽」，請先點選下方任一分類功能卡片進入作業。",
        )
