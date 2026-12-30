"""Modern 2026 native desktop window (Clean Branded Sidebar + Modern Header Bar + Split Views + StatusBar)."""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSettings, QSize, QTimer, QUrl, Qt
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig, INDUSTRY_PROFILES
from core.db import WorkbenchDB
from core.embedding_adapter import EmbeddingAdapter
from core.llm_adapter import LLMAdapter
from core.paths import get_app_root, get_data_dir, get_exports_dir
from core.updater import (
    ReleaseInfo,
    check_for_update,
    download_update_package,
    extract_update_zip_safe,
    launch_hidden_windows_updater,
)
from core.version import APP_EXECUTABLE_NAME, APP_VERSION
from core.video_adapter import VideoAdapter
from services.ai_search_service import AISearchService
from services.cctv_wall import CCTVWallService
from services.doc_organizer import DocOrganizerService
from services.field_dispatch import FieldDispatchService
from services.hr_service import HRService
from services.image_finder import ImageFinderService
from services.inventory_service import InventoryService
from services.keyword_report import KeywordReportService
from services.knowledge_base import KnowledgeBaseService
from services.quote_generator import QuoteGeneratorService
from services.video_studio import VideoStudioService
from services.workspace_memory import WorkspaceMemoryService
from ui.icons import load_brand_logo_pixmap, make_icon
from ui.theme import DEFAULT_FONT_PT, FONT_STEPS_PT, apply_app_theme
from ui.views.ai_search_view import AISearchView
from ui.views.base_view import BaseModuleView, wait_for_retired_workers
from ui.views.cctv_wall_view import CCTVWallView
from ui.views.doc_organizer_view import DocOrganizerView
from ui.views.field_dispatch_view import FieldDispatchView
from ui.views.home_view import HomeView
from ui.views.hr_view import HRView
from ui.views.image_finder_view import ImageFinderView
from ui.views.inventory_view import InventoryView
from ui.views.keyword_report_view import KeywordReportView
from ui.views.knowledge_base_view import KnowledgeBaseView
from ui.views.quote_generator_view import QuoteGeneratorView
from ui.views.task_log_view import TaskLogView
from ui.views.video_studio_view import VideoStudioView
from ui.widgets.quick_setup_dialog import QuickSetupDialog
from ui.widgets.settings_dialog import SettingsDialog, wait_for_orphan_probe_workers
from ui.workers import TaskWorker


class MainWindow(QMainWindow):
    """Modern native PySide6 desktop workbench integrating all 6 business AI modules."""

    def __init__(
        self,
        config: Optional[AppConfig] = None,
        db_path: Optional[Path] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.config = config or AppConfig.load()
        self.db = WorkbenchDB(db_path=db_path)
        self.llm = LLMAdapter(self.config)
        self.embedding = EmbeddingAdapter(self.config)
        self.video_adapter = VideoAdapter(self.config)
        self._settings = QSettings("CompanyAIWorkbench", "DesktopApp")
        self._dark_mode = bool(self._settings.value("dark_mode", False, type=bool))
        saved_pt = int(self._settings.value("font_pt", DEFAULT_FONT_PT, type=int))
        self._font_pt = saved_pt if saved_pt in FONT_STEPS_PT else DEFAULT_FONT_PT
        self._active_workers: list[TaskWorker] = []
        self._self_check_worker: Optional[TaskWorker] = None
        self._update_check_worker: Optional[TaskWorker] = None
        self._update_download_worker: Optional[TaskWorker] = None
        self._available_release: Optional[ReleaseInfo] = None
        self._tray_icon: Optional[QSystemTrayIcon] = None
        self._force_quit: bool = False
        self._tray_hint_shown: bool = False

        self.setWindowTitle("中小企 AI 工作台 — 三三德久 TRIO TECH.AI")
        self.setWindowIcon(make_icon("brand", size=28))
        self.resize(1380, 840)
        self.setMinimumSize(1024, 680)

        self._init_services_and_views()
        self._init_central_layout()
        self._init_menubar()
        self._init_statusbar()
        self._init_system_tray()
        self._apply_theme_now()
        self.apply_industry_profile()
        self._refresh_mode_status()

        # Select Home by default
        self.navigate_to_module(0)

        # Sliding-session restoration & update check (skip background network in offscreen tests)
        if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            if self.config.is_idle_expired():
                self._set_task_status("您已長時間未使用本系統，請確認設定後再重新開啟手機打卡。")
            else:
                self.config.touch_activity(save=True)
                if self.config.mobile_sync_enabled and hasattr(self, "dispatch_view"):
                    QTimer.singleShot(800, lambda: self.dispatch_view.btn_mqtt_sync.setChecked(True))
            if self.config.auto_check_updates:
                QTimer.singleShot(1500, self._check_updates_silently)

    def _init_services_and_views(self) -> None:
        self.doc_service = DocOrganizerService(self.llm, self.db)
        self.kb_service = KnowledgeBaseService(self.db, self.llm, self.embedding)
        self.report_service = KeywordReportService(self.llm, self.db)
        self.quote_service = QuoteGeneratorService(self.db, self.llm, self.config)
        self.image_service = ImageFinderService(self.llm, self.db)
        self.video_service = VideoStudioService(self.llm, self.video_adapter, self.db)
        self.hr_service = HRService(self.db, self.llm, self.config)
        self.dispatch_service = FieldDispatchService(self.db, self.config)
        self.cctv_service = CCTVWallService(self.db, self.config)
        self.inventory_service = InventoryService(self.db, self.llm)
        self.memory_service = WorkspaceMemoryService(self.db, self.llm, self.config)
        self.ai_search_service = AISearchService(self.db, self.llm, self.config)
        self.llm.set_habit_context_provider(self.memory_service.build_habit_prompt_block)

        self.home_view = HomeView(db=self.db, memory_service=self.memory_service)
        self.doc_view = DocOrganizerView(self.doc_service)
        self.kb_view = KnowledgeBaseView(self.kb_service)
        self.report_view = KeywordReportView(
            self.report_service, default_online=self.config.enable_web_search
        )
        self.quote_view = QuoteGeneratorView(self.quote_service, kb_service=self.kb_service)
        self.image_view = ImageFinderView(self.image_service)
        self.video_view = VideoStudioView(self.video_service)
        self.task_log_view = TaskLogView(self.db)
        self.hr_view = HRView(self.hr_service)
        self.dispatch_view = FieldDispatchView(self.dispatch_service)
        self.cctv_view = CCTVWallView(self.cctv_service)
        self.inventory_view = InventoryView(self.inventory_service)
        self.ai_search_view = AISearchView(self.ai_search_service)

        # Ordered stack entries (indexed 0..12; keep 0..7 unchanged for backward compatibility)
        self.module_entries: list[tuple[str, BaseModuleView]] = [
            ("工作台總覽", self.home_view),       # 0
            ("報價方案", self.quote_view),        # 1
            ("標書情報", self.report_view),       # 2
            ("腳本剪輯", self.video_view),        # 3
            ("工程巡查", self.image_view),        # 4
            ("文檔歸檔", self.doc_view),          # 5
            ("企業知識庫", self.kb_view),         # 6
            ("工作紀錄", self.task_log_view),     # 7
            ("人力資源", self.hr_view),           # 8
            ("外勤派班打卡", self.dispatch_view),  # 9
            ("監控電視牆", self.cctv_view),       # 10
            ("物資清點庫存", self.inventory_view), # 11
            ("AI 萬能搜尋", self.ai_search_view),  # 12
        ]
        self._module_keys: list[str] = [
            "home", "quote", "report", "video", "image", "doc", "kb", "log", "hr", "dispatch", "cctv", "inventory", "ai_search",
        ]
        self._module_headers: list[tuple[str, str]] = [
            ("工作台總覽", "今日待辦提醒、全站數據自動學習與常用作業入口"),
            ("自動報價方案", "精準計價、原版 Word 報價單、專案套組"),
            ("行業標書情報雷達", "監控澳門 5 大官方招標網與新聞，每日自動產出簡報"),
            ("AI 腳本短片剪輯", "分鏡腳本規劃與 FFmpeg 精彩片段一鍵成片"),
            ("物業巡查／工程圖分析", "現場照片、PDF 工程圖與 CAD (.dxf) 審圖整改報告"),
            ("文檔拆解與 AI 對話歸檔", "用對話框輸入需求，AI 調用預設檔案工具自動整理歸檔"),
            ("企業知識庫", "讀入公司文件並依原文出處精準問答"),
            ("歷史工作紀錄", "追蹤所有成品歷程，雙擊直接開啟"),
            ("人力資源管理", "員工名冊、職安卡／藍卡到期預警、請假審批、薪資精算與 AI 招聘"),
            ("外勤派班與照片打卡", "清潔／外勤排班、員工手機掃碼拍照打卡與主管驗收"),
            ("本地網路監控電視牆", "自動搜尋區網內所有監控鏡頭，並依螢幕數量自動全屏或 1分2／1分4／1分9 分配"),
            ("清潔物資清點與庫存", "用對話框輸入進貨／領用／盤點，自動入庫並即時同步 CSV"),
            ("AI 萬能搜尋", "一個搜尋框同時找本機電腦文件、系統業務資料與外網公開資訊"),
        ]
        self._sidebar_icon_names = [
            "home", "quote", "radar", "video", "blueprint", "folder", "book", "history", "users", "map_pin", "video", "folder", "radar",
        ]
        self._sidebar_tooltips = [
            "總覽首頁：今日提醒、全站數據自我學習與快速入口",
            "報價方案：精準計價、原版 Word 報價單、客戶 AI 方案書",
            "標書情報：澳門官方標書、日報、行業視頻監控推送",
            "腳本剪輯：分鏡規劃、FFmpeg 精彩片段一鍵成片",
            "工程巡查：現場照片、PDF、CAD(.dxf) 巡查審圖及圖文報告",
            "文檔歸檔：用對話框下指令讓 AI 調用工具自動歸檔整理文件",
            "企業知識庫：讀入公司文件並以白話提問附原文出處",
            "工作紀錄：查看歷史輸出並雙擊開啟檔案",
            "人力資源：員工名冊、職安卡／藍卡到期預警、請假審批、薪資試算與 AI 履歷篩選",
            "外勤派班打卡：清潔／外勤排班、員工手機拍照打卡與主管驗收",
            "監控電視牆：自動搜尋同網段監控鏡頭並自動分配到所有螢幕（1分1 / 1分2 / 1分4 / 1分9）",
            "物資清點庫存：用對話框入庫／領用／盤點清潔物資並即時產生 CSV",
            "AI 萬能搜尋：同時搜尋本機電腦文件（Word/Excel/PDF）、系統資料與外網公開資訊",
        ]
        # Grouped sidebar structure: (section_label_or_None, list of stack_indices or "settings")
        self._sidebar_groups: list[tuple[str | None, list[int | str]]] = [
            (None, [0, 12]),
            ("客戶商機", [1, 2, 3]),
            ("現場與外勤", [9, 11, 10, 4]),
            ("行政與人事", [8, 5, 6]),
            ("系統", [7, "settings"]),
        ]
        self._stack_to_sidebar_row: dict[int, int] = {}
        self.report_view.online_toggled.connect(self._on_report_online_toggled)
        self.report_view.send_to_video_studio.connect(self._on_send_materials_to_video_studio)

        for _, view in self.module_entries:
            view.status_message.connect(self._set_task_status)
            view.count_summary.connect(self._set_count_summary)
            view.task_started.connect(self._on_worker_started)
            view.task_finished.connect(self._on_worker_finished)

    def _init_central_layout(self) -> None:
        central = QWidget()
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ---- Left Modern Branded Sidebar ----
        self.sidebar_frame = QFrame()
        self.sidebar_frame.setObjectName("SidebarContainer")
        self.sidebar_frame.setFixedWidth(218)
        sb_lay = QVBoxLayout(self.sidebar_frame)
        sb_lay.setContentsMargins(0, 12, 0, 10)
        sb_lay.setSpacing(6)

        brand_col = QVBoxLayout()
        brand_col.setContentsMargins(16, 8, 16, 10)
        brand_col.setSpacing(6)
        self.brand_logo_lbl = QLabel()
        self.brand_logo_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_col.addWidget(self.brand_logo_lbl)
        b_sub = QLabel(f"中小企 AI 工作台 · v{APP_VERSION}")
        b_sub.setObjectName("BrandSub")
        b_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        brand_col.addWidget(b_sub)
        brand_div = QFrame()
        brand_div.setFrameShape(QFrame.Shape.HLine)
        brand_div.setStyleSheet("color: rgba(101, 163, 13, 0.25); max-height: 1px;")
        brand_col.addWidget(brand_div)
        sb_lay.addLayout(brand_col)

        self.sidebar = QListWidget()
        self.sidebar.setObjectName("SidebarRail")
        self.sidebar.setIconSize(QSize(18, 18))
        self.sidebar.setSpacing(2)
        self._stack_to_sidebar_row.clear()
        for section_title, entries in self._sidebar_groups:
            if section_title:
                hdr = QListWidgetItem(section_title)
                hdr.setFlags(Qt.ItemFlag.NoItemFlags)
                hdr.setData(Qt.ItemDataRole.UserRole, "header")
                hdr.setSizeHint(QSize(186, 26))
                self.sidebar.addItem(hdr)
            for target in entries:
                if target == "settings":
                    item = QListWidgetItem("系統設定…")
                    item.setToolTip("公司抬頭、幣別、匯率、推送及 AI 連線設定")
                    item.setData(Qt.ItemDataRole.UserRole, "settings")
                    item.setSizeHint(QSize(186, 38))
                    self.sidebar.addItem(item)
                else:
                    idx = int(target)
                    title, _ = self.module_entries[idx]
                    item = QListWidgetItem(title)
                    item.setToolTip(self._sidebar_tooltips[idx])
                    item.setData(Qt.ItemDataRole.UserRole, idx)
                    item.setSizeHint(QSize(186, 38))
                    self._stack_to_sidebar_row[idx] = self.sidebar.count()
                    self.sidebar.addItem(item)

        self.sidebar.currentRowChanged.connect(self._on_sidebar_changed)
        self.home_view.navigate_to.connect(self.navigate_to_module)
        self.home_view.open_quick_setup.connect(self.open_quick_setup_wizard)
        sb_lay.addWidget(self.sidebar, 1)

        # ---- Quick Industry Template Switcher at bottom of Sidebar ----
        prof_box = QVBoxLayout()
        prof_box.setContentsMargins(12, 4, 12, 4)
        prof_box.setSpacing(4)
        prof_lbl = QLabel("行業功能模版")
        prof_lbl.setStyleSheet("color: #64748B; font-size: 8.5pt; font-weight: 700;")
        self.profile_combo = QComboBox()
        self.profile_combo.setToolTip("快速切換行業模版，自動隱藏該類公司不需要的功能模組")
        for key, (label, _mods) in INDUSTRY_PROFILES.items():
            short_lbl = label.split("（")[0]
            self.profile_combo.addItem(short_lbl, key)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_combo_changed)
        prof_box.addWidget(prof_lbl)
        prof_box.addWidget(self.profile_combo)
        sb_lay.addLayout(prof_box)

        outer.addWidget(self.sidebar_frame)

        # ---- Right Main Area: Sleek Top Header Bar + Content Stack ----
        right_col = QWidget()
        rc_lay = QVBoxLayout(right_col)
        rc_lay.setContentsMargins(0, 0, 0, 0)
        rc_lay.setSpacing(0)

        self.header_bar = QFrame()
        self.header_bar.setObjectName("AppHeaderBar")
        hb_lay = QHBoxLayout(self.header_bar)
        hb_lay.setContentsMargins(16, 10, 16, 10)
        hb_lay.setSpacing(8)

        title_col = QVBoxLayout()
        title_col.setSpacing(1)
        self.lbl_page_title = QLabel("工作台總覽")
        self.lbl_page_title.setObjectName("HeaderTitle")
        self.lbl_page_sub = QLabel("")
        self.lbl_page_sub.setObjectName("HeaderSubtitle")
        title_col.addWidget(self.lbl_page_title)
        title_col.addWidget(self.lbl_page_sub)
        hb_lay.addLayout(title_col, 1)

        self.btn_tb_update = QPushButton("立即更新")
        self.btn_tb_update.setProperty("teal", True)
        self.btn_tb_update.setVisible(False)
        self.btn_tb_update.setToolTip("發現 GitHub 遠端新版本，點擊立即查看更新內容並下載安裝")
        self.btn_tb_update.clicked.connect(self._on_update_button_clicked)

        self.btn_tb_stop = QPushButton("停止")
        self.btn_tb_stop.setProperty("danger", True)
        self.btn_tb_stop.setEnabled(False)
        self.btn_tb_stop.setVisible(False)
        self.btn_tb_stop.clicked.connect(self._cancel_active_task)
        # Keep backward-compatible attribute name used by existing checks
        self.act_tb_stop = self.btn_tb_stop

        self.btn_tb_buy_token = QPushButton("購買 Token")
        self.btn_tb_buy_token.setProperty("ghost", True)
        self.btn_tb_buy_token.setToolTip("開啟 https://router.gpufree.cn/ 購買與管理公司 AI Token 額度")
        self.btn_tb_buy_token.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl("https://router.gpufree.cn/"))
        )

        self.btn_tb_folder = QPushButton("輸出資料夾")
        self.btn_tb_folder.setProperty("ghost", True)
        self.btn_tb_folder.setToolTip("打開檔案總管檢視所有匯出成品")
        self.btn_tb_folder.clicked.connect(self._open_exports_folder)

        self.btn_tb_quick_setup = QPushButton("快速設定")
        self.btn_tb_quick_setup.setProperty("teal", True)
        self.btn_tb_quick_setup.setToolTip("30 秒選擇公司類型並設定 AI 金鑰（自動隱藏不需要的功能）")
        self.btn_tb_quick_setup.clicked.connect(self.open_quick_setup_wizard)
        self.btn_tb_quick_setup.setVisible(not bool((self.config.llm_api_key or "").strip()))

        self.btn_tb_settings = QPushButton("系統設定")
        self.btn_tb_settings.setProperty("ghost", True)
        self.btn_tb_settings.setToolTip("公司抬頭、幣別、匯率、推送及 AI 連線設定（字體與主題可由「檢視」選單調整）")
        self.btn_tb_settings.clicked.connect(self.open_settings_dialog)

        for b in (
            self.btn_tb_update,
            self.btn_tb_stop,
            self.btn_tb_quick_setup,
            self.btn_tb_buy_token,
            self.btn_tb_folder,
            self.btn_tb_settings,
        ):
            hb_lay.addWidget(b)

        rc_lay.addWidget(self.header_bar)

        # Central stacked module workspace
        self.stack = QStackedWidget()
        for _, view in self.module_entries:
            self.stack.addWidget(view)
        rc_lay.addWidget(self.stack, 1)

        outer.addWidget(right_col, 1)
        self.setCentralWidget(central)

    def _init_menubar(self) -> None:
        mb = self.menuBar()

        # 檔案
        m_file = mb.addMenu("檔案(&F)")
        act_import = QAction("開啟／匯入檔案…", self)
        act_import.setShortcut(QKeySequence("Ctrl+O"))
        act_import.triggered.connect(lambda: self.current_view().on_import_action())
        m_file.addAction(act_import)

        act_save = QAction("儲存草稿", self)
        act_save.setShortcut(QKeySequence("Ctrl+S"))
        act_save.triggered.connect(lambda: self.current_view().on_save_draft())
        m_file.addAction(act_save)

        act_export = QAction("匯出目前結果", self)
        act_export.triggered.connect(lambda: self.current_view().on_export_action())
        m_file.addAction(act_export)

        act_open_out = QAction("開啟輸出資料夾", self)
        act_open_out.triggered.connect(self._open_exports_folder)
        m_file.addAction(act_open_out)
        m_file.addSeparator()

        act_exit = QAction("結束程式", self)
        act_exit.setShortcut(QKeySequence.StandardKey.Quit)
        act_exit.triggered.connect(self.close)
        m_file.addAction(act_exit)

        # 編輯
        m_edit = mb.addMenu("編輯(&E)")
        act_run = QAction("開始執行目前模組", self)
        act_run.setShortcut(QKeySequence("Ctrl+Return"))
        act_run.triggered.connect(lambda: self.current_view().on_run_action())
        m_edit.addAction(act_run)

        act_stop = QAction("取消目前背景任務", self)
        act_stop.triggered.connect(self._cancel_active_task)
        m_edit.addAction(act_stop)

        act_refresh = QAction("重新整理", self)
        act_refresh.setShortcut(QKeySequence("F5"))
        act_refresh.triggered.connect(lambda: self.current_view().on_refresh())
        m_edit.addAction(act_refresh)

        # 檢視
        m_view = mb.addMenu("檢視(&V)")
        act_theme = QAction("切換深淺色主題", self)
        act_theme.triggered.connect(self.toggle_theme)
        m_view.addAction(act_theme)

        act_font_up = QAction("放大介面字體 (Ctrl+=)", self)
        act_font_up.setShortcut(QKeySequence("Ctrl+="))
        act_font_up.triggered.connect(self.increase_font_size)
        m_view.addAction(act_font_up)

        act_font_down = QAction("縮小介面字體 (Ctrl+-)", self)
        act_font_down.setShortcut(QKeySequence("Ctrl+-"))
        act_font_down.triggered.connect(self.decrease_font_size)
        m_view.addAction(act_font_down)

        act_reset = QAction("重設分割面板版面", self)
        act_reset.triggered.connect(lambda: self.current_view().reset_layout())
        m_view.addAction(act_reset)

        # 工具
        m_tools = mb.addMenu("工具(&T)")
        act_selftest = QAction("連線與環境快速自檢", self)
        act_selftest.triggered.connect(self._run_quick_self_check)
        m_tools.addAction(act_selftest)

        act_settings = QAction("系統設定…", self)
        act_settings.triggered.connect(self.open_settings_dialog)
        m_tools.addAction(act_settings)

        # 說明
        m_help = mb.addMenu("說明(&H)")
        self.act_check_update = QAction("檢查遠端更新…", self)
        self.act_check_update.triggered.connect(lambda: self.check_for_updates(silent=False))
        m_help.addAction(self.act_check_update)
        m_help.addSeparator()
        act_about = QAction("關於中小企 AI 工作台", self)
        act_about.triggered.connect(self._show_about)
        m_help.addAction(act_about)

    def _init_statusbar(self) -> None:
        sb = self.statusBar()
        self.lbl_mode = QLabel()
        self.lbl_model = QLabel()
        self.lbl_task = QLabel("就緒")
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedWidth(150)
        self.progress_bar.setVisible(False)
        self.lbl_count = QLabel("資料筆數：-")

        sb.addWidget(self.lbl_mode)
        sb.addWidget(QLabel("  ·  "))
        sb.addWidget(self.lbl_model)
        sb.addWidget(QLabel("  ·  "))
        sb.addWidget(self.lbl_task, 1)
        sb.addPermanentWidget(self.progress_bar)
        sb.addPermanentWidget(self.lbl_count)

    def _refresh_icons(self) -> None:
        fg = "#94A3B8" if self._dark_mode else "#475569"
        sel_fg = "#60A5FA" if self._dark_mode else "#2563EB"
        cur_stack = self.stack.currentIndex() if hasattr(self, "stack") else 0
        for row in range(self.sidebar.count()):
            item = self.sidebar.item(row)
            if item is None:
                continue
            target = item.data(Qt.ItemDataRole.UserRole)
            if target == "settings":
                item.setIcon(make_icon("settings", color=fg, size=18))
            elif isinstance(target, int) and 0 <= target < len(self._sidebar_icon_names):
                icon_name = self._sidebar_icon_names[target]
                item.setIcon(make_icon(icon_name, color=sel_fg if target == cur_stack else fg, size=18))

        self.btn_tb_folder.setIcon(make_icon("folder", color=fg, size=16))
        self.btn_tb_settings.setIcon(make_icon("settings", color=fg, size=16))
        self.btn_tb_stop.setIcon(make_icon("stop", color="#DC2626", size=16))
        self.btn_tb_update.setIcon(make_icon("download", color="#FFFFFF", size=16))

    def _refresh_mode_status(self) -> None:
        ai_txt = f"AI：{self.config.llm_model_name}" if self.config.is_live_llm else "AI：離線示範"
        web_on = self.report_view.online_check.isChecked()
        web_txt = "外網搜尋：已開啟" if web_on else "外網搜尋：已關閉"
        self.lbl_mode.setText(ai_txt)
        self.lbl_model.setText(web_txt)

    def current_view(self) -> BaseModuleView:
        w = self.stack.currentWidget()
        assert isinstance(w, BaseModuleView)
        return w

    def navigate_to_module(self, stack_index: int) -> None:
        """Select a module cleanly by its stack index (0..len(module_entries)-1)."""
        row = self._stack_to_sidebar_row.get(stack_index)
        if row is not None:
            item = self.sidebar.item(row)
            if item is not None and item.isHidden() and stack_index != 0:
                return
            self.sidebar.setCurrentRow(row)

    def _on_sidebar_changed(self, row: int) -> None:
        if row < 0:
            return
        item = self.sidebar.item(row)
        if item is None:
            return
        target = item.data(Qt.ItemDataRole.UserRole)
        if target == "header":
            return
        if target == "settings":
            self.open_settings_dialog()
            cur_stack = self.stack.currentIndex()
            cur_row = self._stack_to_sidebar_row.get(cur_stack, 0)
            self.sidebar.blockSignals(True)
            self.sidebar.setCurrentRow(cur_row)
            self.sidebar.blockSignals(False)
            self._refresh_icons()
            return
        if not isinstance(target, int) or not (0 <= target < len(self.module_entries)):
            return
        self.stack.setCurrentIndex(target)
        title, sub = self._module_headers[target]
        self.lbl_page_title.setText(title)
        self.lbl_page_sub.setText(sub)
        self._refresh_icons()
        view = self.current_view()
        if view in (self.task_log_view, self.home_view):
            view.on_refresh()
        view.on_activated()

    def _set_task_status(self, msg: str) -> None:
        self.lbl_task.setText(msg)

    def _set_count_summary(self, msg: str) -> None:
        self.lbl_count.setText(msg)

    def _on_report_online_toggled(self, enabled: bool) -> None:
        self.config.enable_web_search = bool(enabled)
        self._refresh_mode_status()

    def _on_send_materials_to_video_studio(self, records: list, keywords: list) -> None:
        video_item = self.sidebar.item(3)
        if video_item is None or video_item.isHidden():
            QMessageBox.information(
                self,
                "腳本剪輯模組尚未啟用",
                "目前行業功能模版已隱藏「腳本剪輯」模組。請先於左下角切換行業模版，或在「系統設定」勾選啟用「腳本剪輯」後再使用一鍵轉 AI 短片。",
            )
            return
        self.navigate_to_module(3)
        self.video_view.start_web_material_pipeline(records, keywords)

    def _on_worker_started(self, worker: TaskWorker) -> None:
        if worker not in self._active_workers:
            self._active_workers.append(worker)
        self.btn_tb_stop.setEnabled(True)
        self.btn_tb_stop.setVisible(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 0)
        worker.progress.connect(self._on_worker_progress)
        worker.cancelled.connect(lambda: self._set_task_status("已取消背景任務。"))
        worker.finished.connect(lambda w=worker: self._prune_worker(w))

    def _prune_worker(self, worker: TaskWorker) -> None:
        if worker in self._active_workers:
            self._active_workers.remove(worker)
        self._active_workers = [w for w in self._active_workers if w.isRunning()]
        if not self._active_workers:
            self.btn_tb_stop.setEnabled(False)
            self.btn_tb_stop.setVisible(False)
            self.progress_bar.setVisible(False)

    def _on_worker_progress(self, cur: int, total: int, msg: str) -> None:
        if total > 0:
            self.progress_bar.setRange(0, total)
            self.progress_bar.setValue(cur)
        self.lbl_task.setText(msg)

    def _on_worker_finished(self) -> None:
        self._active_workers = [w for w in self._active_workers if w.isRunning()]
        if not self._active_workers:
            self.btn_tb_stop.setEnabled(False)
            self.btn_tb_stop.setVisible(False)
            self.progress_bar.setVisible(False)

    def _cancel_active_task(self) -> None:
        running = [w for w in self._active_workers if w.isRunning()]
        if running:
            for w in running:
                w.request_cancel()
            self._set_task_status(f"正在停止 {len(running)} 項背景任務…")

    def _init_system_tray(self) -> None:
        """Create Windows system tray icon so daily tender schedule & mobile sync keep running in background."""
        if os.environ.get("QT_QPA_PLATFORM", "").lower() == "offscreen":
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        tray = QSystemTrayIcon(make_icon("brand", size=32), self)
        tray.setToolTip("三三德久 中小企 AI 工作台（背景運作中）")
        menu = QMenu(self)
        act_show = QAction("開啟 AIWORK 主視窗", self)
        act_show.triggered.connect(self.show_from_tray)
        act_tender = QAction("前往標書情報雷達", self)
        act_tender.triggered.connect(lambda: (self.show_from_tray(), self.navigate_to_module(2)))
        act_dispatch = QAction("前往外勤派班打卡", self)
        act_dispatch.triggered.connect(lambda: (self.show_from_tray(), self.navigate_to_module(9)))
        act_quit = QAction("完全結束程式", self)
        act_quit.triggered.connect(self.quit_application)
        menu.addAction(act_show)
        menu.addSeparator()
        menu.addAction(act_tender)
        menu.addAction(act_dispatch)
        menu.addSeparator()
        menu.addAction(act_quit)
        tray.setContextMenu(menu)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray_icon = tray

    def has_system_tray(self) -> bool:
        return self._tray_icon is not None and self._tray_icon.isVisible()

    def show_from_tray(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_tray_notification(self, title: str, message: str) -> None:
        if self._tray_icon is not None and self._tray_icon.isVisible():
            try:
                self._tray_icon.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, 5000)
            except Exception:
                pass

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_from_tray()

    def quit_application(self) -> None:
        """Fully exit the application (including tray icon and background timers)."""
        self._force_quit = True
        if self._tray_icon is not None:
            self._tray_icon.hide()
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event) -> None:
        if (
            not self._force_quit
            and self.config.minimize_to_tray
            and self.has_system_tray()
            and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen"
        ):
            event.ignore()
            self.hide()
            if not self._tray_hint_shown:
                self._tray_hint_shown = True
                self.show_tray_notification(
                    "AIWORK 已縮小至右下角背景運作",
                    "每日標書定時巡查與手機打卡將持續運行；右鍵點圖示可「完全結束程式」。",
                )
            return
        for w in list(self._active_workers):
            if w.isRunning():
                w.request_cancel()
                w.wait(2000)
        if self._self_check_worker and self._self_check_worker.isRunning():
            self._self_check_worker.request_cancel()
            self._self_check_worker.wait(1500)
        for upd_w in (self._update_check_worker, self._update_download_worker):
            if upd_w and upd_w.isRunning():
                upd_w.request_cancel()
                upd_w.wait(1500)
        if hasattr(self, "dispatch_view") and hasattr(self.dispatch_view, "stop_mqtt_sync"):
            self.dispatch_view.stop_mqtt_sync(persist=False)
        if hasattr(self, "cctv_view") and hasattr(self.cctv_view, "stop_all_streams"):
            self.cctv_view.stop_all_streams()
        if os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen":
            self.config.touch_activity(save=True)
        for _, view in self.module_entries:
            view.stop_active_worker(1500)
        wait_for_orphan_probe_workers(5000)
        wait_for_retired_workers(5000)
        super().closeEvent(event)

    def _open_exports_folder(self) -> None:
        self.current_view().open_output_folder(get_exports_dir())

    def open_quick_setup_wizard(self) -> None:
        dlg = QuickSetupDialog(self.config, parent=self)
        if dlg.exec():
            self.config = dlg.apply_to_config()
            self.config.save_to_env()
            self.llm = LLMAdapter(self.config)
            self.llm.set_habit_context_provider(self.memory_service.build_habit_prompt_block)
            for svc in (
                self.doc_service,
                self.kb_service,
                self.report_service,
                self.quote_service,
                self.image_service,
                self.video_service,
                self.hr_service,
                self.inventory_service,
                self.memory_service,
                self.ai_search_service,
            ):
                svc.llm = self.llm
            self.apply_industry_profile()
            self.embedding._client = None
            for _, view in self.module_entries:
                view.on_config_changed()
            if hasattr(self, "btn_tb_quick_setup"):
                self.btn_tb_quick_setup.setVisible(not bool((self.config.llm_api_key or "").strip()))
            self._refresh_mode_status()
            self.home_view.on_refresh()
            self._set_task_status("快速設定已完成！已套用貴司行業模版並加密保存設定。")

    def open_settings_dialog(self) -> None:
        prev_repo = self.config.update_repo
        prev_token = self.config.update_github_token
        dlg = SettingsDialog(self.config, self)
        if dlg.exec():
            self.config.touch_activity(save=True)
            self.llm._client = None
            self.embedding._client = None
            self.report_view.online_check.setChecked(self.config.enable_web_search)
            self.apply_industry_profile()
            if hasattr(self, "btn_tb_quick_setup"):
                self.btn_tb_quick_setup.setVisible(not bool((self.config.llm_api_key or "").strip()))
            for _, view in self.module_entries:
                view.on_config_changed()
            self._refresh_mode_status()
            self._set_task_status("已儲存模型與系統設定。")
            if (
                (self.config.update_repo != prev_repo or self.config.update_github_token != prev_token)
                and os.environ.get("QT_QPA_PLATFORM", "").lower() != "offscreen"
            ):
                QTimer.singleShot(300, self._check_updates_silently)

    def _run_quick_self_check(self) -> None:
        if self._self_check_worker and self._self_check_worker.isRunning():
            return
        self._set_task_status("正在執行連線與環境自檢…")
        worker = TaskWorker(self.llm.test_connection, pass_callbacks=False)
        self._self_check_worker = worker
        worker.finished_ok.connect(self._on_self_check_done)
        worker.failed.connect(lambda err: self._on_self_check_done((False, err)))
        self._on_worker_started(worker)
        worker.start()

    def _on_self_check_done(self, res: tuple[bool, str]) -> None:
        _ok, msg = res
        db_ok = self.db.db_path.exists()
        self._set_task_status("系統自檢完成。")
        QMessageBox.information(
            self,
            "系統自檢報告",
            f"運行模式：{self.config.mode_label}\n"
            f"模型連線：{msg}\n"
            f"本地資料庫：{'正常' if db_ok else '未初始化'} ({self.db.db_path})\n"
            f"資料目錄：{get_data_dir()}",
        )

    def _on_profile_combo_changed(self, _idx: int) -> None:
        key = str(self.profile_combo.currentData() or "full")
        if key == self.config.industry_profile:
            return
        self.config.industry_profile = key
        try:
            self.config.save_to_env()
        except Exception:
            pass
        self.apply_industry_profile()
        self._set_task_status(f"已切換行業功能模版：{self.profile_combo.currentText()}")

    def apply_industry_profile(self) -> None:
        """Show/hide sidebar items and Home quick cards based on the active industry template."""
        enabled = self.config.get_enabled_module_keys()

        # Sync sidebar switcher dropdown without re-triggering save
        self.profile_combo.blockSignals(True)
        p_idx = self.profile_combo.findData(self.config.industry_profile)
        self.profile_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self.profile_combo.blockSignals(False)

        # Hide disabled module rows and hide any section header whose items are all hidden
        current_header_item: Optional[QListWidgetItem] = None
        visible_in_section = 0
        for row in range(self.sidebar.count()):
            item = self.sidebar.item(row)
            if item is None:
                continue
            target = item.data(Qt.ItemDataRole.UserRole)
            if target == "header":
                if current_header_item is not None:
                    current_header_item.setHidden(visible_in_section == 0)
                current_header_item = item
                visible_in_section = 0
            elif target == "settings":
                item.setHidden(False)
                visible_in_section += 1
            elif isinstance(target, int) and 0 <= target < len(self._module_keys):
                m_key = self._module_keys[target]
                is_visible = m_key in enabled
                item.setHidden(not is_visible)
                if is_visible:
                    visible_in_section += 1
        if current_header_item is not None:
            current_header_item.setHidden(visible_in_section == 0)

        # If currently viewing a module that was just hidden, return cleanly to Home
        cur_stack = self.stack.currentIndex()
        if 0 <= cur_stack < len(self._module_keys) and self._module_keys[cur_stack] not in enabled:
            self.navigate_to_module(0)

        # Update HomeView quick-launch cards to match active template
        if hasattr(self.home_view, "apply_enabled_modules"):
            self.home_view.apply_enabled_modules(enabled)
        if hasattr(self, "dispatch_view") and hasattr(self.dispatch_view, "publish_mqtt_if_connected"):
            self.dispatch_view.publish_mqtt_if_connected()

    def _apply_theme_now(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_app_theme(app, dark=self._dark_mode, font_pt=self._font_pt)
        if hasattr(self, "brand_logo_lbl"):
            pm = load_brand_logo_pixmap(dark=self._dark_mode, max_width=176)
            if pm is not None:
                pm.setDevicePixelRatio(2.0)
                self.brand_logo_lbl.setPixmap(pm)
            else:
                self.brand_logo_lbl.setText("三三德久 TRIO TECH.AI")
        scale = max(1.0, self._font_pt / 11.0)
        self.sidebar_frame.setFixedWidth(int(214 * scale))
        for i in range(self.sidebar.count()):
            it = self.sidebar.item(i)
            is_hdr = it.data(Qt.ItemDataRole.UserRole) == "header"
            it.setSizeHint(QSize(int(184 * scale), int((26 if is_hdr else 38) * scale)))
        self._refresh_icons()
        for _, view in self.module_entries:
            view.on_font_changed(self._font_pt)
        self._settings.setValue("dark_mode", self._dark_mode)
        self._settings.setValue("font_pt", self._font_pt)

    def increase_font_size(self) -> None:
        idx = FONT_STEPS_PT.index(self._font_pt) if self._font_pt in FONT_STEPS_PT else 1
        if idx < len(FONT_STEPS_PT) - 1:
            self._font_pt = FONT_STEPS_PT[idx + 1]
            self._apply_theme_now()
            self._set_task_status(f"介面字體已調整為 {self._font_pt}pt。")

    def decrease_font_size(self) -> None:
        idx = FONT_STEPS_PT.index(self._font_pt) if self._font_pt in FONT_STEPS_PT else 1
        if idx > 0:
            self._font_pt = FONT_STEPS_PT[idx - 1]
            self._apply_theme_now()
            self._set_task_status(f"介面字體已調整為 {self._font_pt}pt。")

    def toggle_theme(self) -> None:
        self._dark_mode = not self._dark_mode
        self._apply_theme_now()
        self._set_task_status("已切換為深色護眼主題。" if self._dark_mode else "已切換為現代淺色主題。")

    def _check_updates_silently(self) -> None:
        self.check_for_updates(silent=True)

    def check_for_updates(self, silent: bool = False) -> None:
        """Query GitHub Releases in the background; reveal Update button when a newer version is available."""
        if self._update_check_worker and self._update_check_worker.isRunning():
            return
        if not silent:
            self._set_task_status("正在向 GitHub 檢查遠端更新…")
        worker = TaskWorker(
            check_for_update,
            self.config.update_repo,
            APP_VERSION,
            token=self.config.update_github_token,
            pass_callbacks=False,
        )
        self._update_check_worker = worker
        worker.finished_ok.connect(lambda res, s=silent: self._on_update_check_done(s, res))
        worker.failed.connect(lambda err, s=silent: self._on_update_check_done(s, (False, err, None)))
        if not silent:
            self._on_worker_started(worker)
        worker.start()

    def _on_update_check_done(
        self,
        silent: bool,
        result: tuple[bool, str, Optional[ReleaseInfo]],
    ) -> None:
        has_update, msg, release = result
        if has_update and release is not None:
            self._available_release = release
            self.btn_tb_update.setText(f"發現新版本 v{release.version}（更新）")
            tip = f"{release.title}\n目前版本：v{APP_VERSION} → 最新版本：v{release.version}"
            if release.asset_name:
                tip += f"\n更新包：{release.asset_name}（{release.size_mb_label}）"
            self.btn_tb_update.setToolTip(tip)
            self.btn_tb_update.setVisible(True)
            self._set_task_status(f"偵測到新版本 v{release.version}，可點擊右上角按鈕立即更新。")
            if not silent:
                self._on_update_button_clicked()
            return

        self._available_release = None
        self.btn_tb_update.setVisible(False)
        if not silent:
            self._set_task_status(msg)
            QMessageBox.information(self, "檢查更新結果", msg)

    def _on_update_button_clicked(self) -> None:
        release = self._available_release
        if release is None:
            self.check_for_updates(silent=False)
            return
        if self._update_download_worker and self._update_download_worker.isRunning():
            QMessageBox.information(self, "正在下載更新", "系統正在背景下載更新檔，請稍候完成。")
            return

        notes_preview = (release.notes or "（此版本未填寫更新說明）").strip()
        if len(notes_preview) > 600:
            notes_preview = notes_preview[:600] + "\n…"

        is_frozen = bool(getattr(sys, "frozen", False))
        can_auto_apply = is_frozen and sys.platform == "win32" and release.has_zip_package

        detail_lines = [
            f"目前版本：v{APP_VERSION}",
            f"最新版本：v{release.version}（{release.title}）",
        ]
        if release.asset_name:
            detail_lines.append(f"更新檔案：{release.asset_name}（{release.size_mb_label}）")
        detail_lines.append("")
        detail_lines.append("【更新內容】")
        detail_lines.append(notes_preview)
        detail_lines.append("")
        if can_auto_apply:
            detail_lines.append(
                "點擊「Yes」將自動於背景下載並無縫覆蓋更新（自動保留您的 .env 設定與 data/ 資料），"
                "完成後自動重新啟動程式。"
            )
        elif is_frozen and sys.platform == "win32" and not release.has_zip_package:
            detail_lines.append(
                "新版 Windows 更新包可能仍在雲端打包上傳中（約 2～3 分鐘），"
                "建議稍後重試「檢查更新」即可一鍵自動更新；或點擊「Yes」前往 GitHub 頁面查看。"
            )
        else:
            detail_lines.append(
                "點擊「Yes」將開啟 GitHub 發佈頁面下載最新版安裝包。"
            )

        reply = QMessageBox.question(
            self,
            f"發現新版本 v{release.version}",
            "\n".join(detail_lines),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        if not can_auto_apply:
            QDesktopServices.openUrl(QUrl(release.html_url))
            return

        self._start_in_app_update(release)

    def _start_in_app_update(self, release: ReleaseInfo) -> None:
        self.btn_tb_update.setEnabled(False)
        self.btn_tb_update.setText(f"正在下載 v{release.version}…")
        self._set_task_status(f"正在下載更新 v{release.version}…")

        def _job(progress_cb=None, cancel_check=None) -> tuple[Path, Path]:
            staging_root = Path(tempfile.mkdtemp(prefix=f"aiwork_update_{release.version}_"))
            zip_path = download_update_package(
                release,
                staging_root,
                progress_cb=progress_cb,
                is_cancelled=cancel_check,
                token=self.config.update_github_token,
            )
            if progress_cb:
                progress_cb(95, 100, "下載完成，正在驗證並解壓縮更新檔案…")
            payload_dir = extract_update_zip_safe(zip_path, staging_root / "extracted")
            return staging_root, payload_dir

        worker = TaskWorker(_job, pass_callbacks=True)
        self._update_download_worker = worker
        worker.finished_ok.connect(self._on_update_package_ready)
        worker.failed.connect(self._on_update_download_failed)
        worker.cancelled.connect(self._on_update_download_cancelled)
        self._on_worker_started(worker)
        worker.start()

    def _on_update_package_ready(self, paths: tuple[Path, Path]) -> None:
        staging_root, payload_dir = paths
        exe_name = Path(sys.executable).name if getattr(sys, "frozen", False) else APP_EXECUTABLE_NAME
        # Prompt user BEFORE spawning the updater script so its exit-wait timer only starts after confirmation
        QMessageBox.information(
            self,
            "更新準備就緒",
            "新版程式已下載完成！點擊「確定」後系統將自動關閉並完成背景更新與重新啟動。",
        )
        try:
            launch_hidden_windows_updater(
                source_payload_dir=payload_dir,
                target_app_dir=get_app_root(),
                staging_root_dir=staging_root,
                exe_name=exe_name,
            )
        except Exception as exc:
            self._on_update_download_failed(f"啟動自動更新程序失敗：{exc}")
            return
        self.quit_application()

    def _on_update_download_failed(self, err: str) -> None:
        rel = self._available_release
        self.btn_tb_update.setEnabled(True)
        if rel:
            self.btn_tb_update.setText(f"發現新版本 v{rel.version}（更新）")
        self._set_task_status(f"下載更新失敗：{err}")
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("下載更新失敗")
        box.setText(
            f"自動下載更新失敗：{err}\n\n"
            "若為網路不穩或公司防火牆限制，可點「開啟瀏覽器手動下載」直接從 GitHub 下載最新版本。"
        )
        btn_open = box.addButton("開啟瀏覽器手動下載", QMessageBox.ButtonRole.ActionRole)
        box.addButton("關閉", QMessageBox.ButtonRole.AcceptRole)
        box.exec()
        if box.clickedButton() is btn_open:
            url = rel.html_url if (rel and rel.html_url) else f"https://github.com/{self.config.update_repo}/releases"
            QDesktopServices.openUrl(QUrl(url))

    def _on_update_download_cancelled(self) -> None:
        rel = self._available_release
        self.btn_tb_update.setEnabled(True)
        if rel:
            self.btn_tb_update.setText(f"發現新版本 v{rel.version}（更新）")
        self._set_task_status("已取消更新下載。")

    def _show_about(self) -> None:
        QMessageBox.information(
            self,
            f"30 秒上手指南 — 中小企 AI 工作台 (v{APP_VERSION})",
            f"版本：v{APP_VERSION}（遠端更新倉庫：{self.config.update_repo}）\n\n"
            "歡迎使用！無需懂 AI 指令即可完成企業自動化日常任務：\n\n"
            "【核心業務模組】\n"
            "• 報價方案：匯入自有價目表並指定參考報價單範本（Word / Excel），精算多幣別報價及產出客戶提案書。\n"
            "• 標書情報：自動監控政府公開標書、日報文章及行業視頻，整理簡報並一鍵推送。\n"
            "• 工程巡查：分析現場照片、PDF 藍圖、CAD (.dxf) 工程圖，產出圖文巡查報告及內部整改追蹤表。\n"
            "• 腳本剪輯：生成分鏡腳本，或匯入長影片由 AI 挑出業務精華並以 FFmpeg 一鍵剪成短片。\n"
            "• 文檔歸檔／企業知識庫：支援 .doc/.docx/.xlsx/.pdf 拆解歸檔及部門權限問答。\n\n"
            "【常用操作】\n"
            "• 點擊右上角「輸出資料夾」直接打開所有匯出成品；「A+ / A-」可隨時縮放字體，「深淺色」可切換護眼模式。\n"
            "• 每次發佈新版本時，右上角會自動出現「發現新版本（更新）」按鈕，也可隨時從「說明 → 檢查遠端更新…」檢查。",
        )
