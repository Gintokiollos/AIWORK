"""Module 3 View: External Web Keyword Search & Organizer + Local Table Report Generator."""

from __future__ import annotations

import html
import math
import re
from datetime import date
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QDate, QSettings, QTime, QTimer, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from core.autostart import is_autostart_enabled, set_autostart_enabled
from core.notifier import PushResult
from core.paths import get_exports_dir, get_test_data_dir
from core.web_search_adapter import PRESET_MONITOR_SITES
from services.keyword_report import KeywordReportResult, KeywordReportService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    CollapsibleSection,
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    reveal_in_file_manager,
    show_friendly_error,
)

COL_ZH_MAP = {
    "record_id": "單號",
    "date": "日期",
    "region": "地區",
    "product_line": "產品線",
    "source_type": "來源",
    "amount": "金額",
    "description": "內容說明",
    "source": "來源網站",
    "channel": "情報類型",
    "item_type": "情報類型",
    "relevance_score": "相關度",
    "deadline": "截標提醒",
    "recommended_action": "建議行動",
    "title": "標題",
    "snippet": "內容摘要",
    "url": "原文網址",
}
SOURCE_ZH_MAP = {"sales": "銷售", "support": "客訴", "log": "日誌"}

_NUMERIC_AMOUNT_HINTS = (
    "amount", "total", "price", "cost", "revenue", "budget",
    "金額", "總金額", "總價", "單價", "銷售額", "費用", "價格", "收入", "預算",
)
_NUMERIC_SCORE_HINTS = ("relevance_score", "score", "相關度", "分數", "評分", "數量", "qty", "count")
_CURRENCY_STRIP_RE = re.compile(
    r"(?:HKD|MOP|TWD|NTD|RMB|CNY|USD|EUR|GBP|NT\$|HK\$|US\$|[$¥€£元,%分\s])",
    re.IGNORECASE,
)


def _is_amount_column(col_name: str) -> bool:
    low = str(col_name).strip().lower()
    return any(h in low for h in _NUMERIC_AMOUNT_HINTS)


def _is_score_column(col_name: str) -> bool:
    low = str(col_name).strip().lower()
    return any(h in low for h in _NUMERIC_SCORE_HINTS)


def _parse_numeric_sort_val(raw_val) -> tuple[float, bool]:
    if raw_val is None or raw_val == "":
        return float("-inf"), False
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        fval = float(raw_val)
        return (fval, True) if math.isfinite(fval) else (float("-inf"), False)
    cleaned = _CURRENCY_STRIP_RE.sub("", str(raw_val).strip())
    if not cleaned:
        return float("-inf"), False
    try:
        fval = float(cleaned)
        return (fval, True) if math.isfinite(fval) else (float("-inf"), False)
    except ValueError:
        return float("-inf"), False


class _MetricTile(QFrame):
    """Compact native desktop KPI metric tile."""

    def __init__(self, title: str, value: str = "-", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("MetricTile")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(2)
        self.title_lbl = QLabel(title)
        self.title_lbl.setStyleSheet("color: #64748B; font-size: 9.5pt; font-weight: 600;")
        self.val_lbl = QLabel(value)
        self.val_lbl.setStyleSheet("font-size: 13pt; font-weight: 700;")
        lay.addWidget(self.title_lbl)
        lay.addWidget(self.val_lbl)

    def set_metric(self, title: str, value: str) -> None:
        self.title_lbl.setText(title)
        self.val_lbl.setText(value)


class _ConciseReportDialog(QDialog):
    """In-app viewer displaying the AI-synthesized concise executive report right after export/push."""

    def __init__(
        self,
        title: str,
        report_markdown: str,
        subtitle: str = "",
        html_path: Optional[Path] = None,
        secondary_path: Optional[Path] = None,
        secondary_label: str = "開啟 Excel 報表",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(760, 560)
        self._report_text = report_markdown

        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(10)

        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setWordWrap(True)
            sub_lbl.setStyleSheet("color: #475569; font-size: 9.5pt;")
            lay.addWidget(sub_lbl)

        self.viewer = QTextBrowser()
        self.viewer.setOpenExternalLinks(True)
        self.viewer.document().setDefaultStyleSheet(
            "body { font-size: 10.5pt; line-height: 1.65; } "
            "h2 { color: #3F6212; margin-top: 12px; margin-bottom: 6px; } "
            "li { margin-bottom: 4px; }"
        )
        self.viewer.setMarkdown(report_markdown or "（尚未產生報告內容）")
        lay.addWidget(self.viewer, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        if html_path and Path(html_path).exists():
            b_html = QPushButton("開啟網頁版簡報")
            b_html.setProperty("primary", True)
            b_html.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(html_path).resolve()))))
            btn_row.addWidget(b_html)
        if secondary_path and Path(secondary_path).exists():
            b_sec = QPushButton(secondary_label)
            b_sec.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(Path(secondary_path).resolve()))))
            btn_row.addWidget(b_sec)
        b_copy = QPushButton("複製精簡報告")
        b_copy.clicked.connect(self._copy_text)
        btn_row.addWidget(b_copy)
        target_dir_file = html_path or secondary_path
        if target_dir_file and Path(target_dir_file).exists():
            b_dir = QPushButton("開啟輸出資料夾")
            b_dir.clicked.connect(lambda: reveal_in_file_manager(Path(target_dir_file)))
            btn_row.addWidget(b_dir)
        btn_row.addStretch(1)
        b_close = QPushButton("關閉")
        b_close.clicked.connect(self.accept)
        btn_row.addWidget(b_close)
        lay.addLayout(btn_row)

    def _copy_text(self) -> None:
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(self._report_text)


class _NumericTableItem(QTableWidgetItem):
    """QTableWidgetItem that sorts numerically using UserRole+1 float values."""

    def __lt__(self, other: QTableWidgetItem) -> bool:
        a = self.data(Qt.ItemDataRole.UserRole + 1)
        b = other.data(Qt.ItemDataRole.UserRole + 1)
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return a < b
        return super().__lt__(other)


class KeywordReportView(BaseModuleView):
    """Dual-mode keyword research & report workspace: External Web Search (with online toggle) + Local CSV/Excel."""

    online_toggled = Signal(bool)
    send_to_video_studio = Signal(list, list)  # (selected_records, keywords)

    def __init__(
        self,
        service: KeywordReportService,
        default_online: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.service = service
        self.current_report: Optional[KeywordReportResult] = None
        self._mode = "web"  # "web" | "local"

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(8)

        self.step_guide = create_step_guide(
            "操作步驟：1. 確認「允許聯網搜尋」開關已開啟，輸入想查的關鍵詞  →  "
            "2. 點擊藍色「開始搜尋與整理」  →  3. 查看整理清單與摘要後，點擊「匯出報表（Excel + 網頁版）」"
        )
        root.addWidget(self.step_guide)

        # ---- Top Mode Switch + Online/Offline Toggle Bar (responsive FlowLayout for 14-16pt safety) ----
        mode_bar = FlowLayout(h_spacing=8, v_spacing=6)

        self.btn_mode_web = QPushButton("外網搜尋整理（新聞／產業）")
        self.btn_mode_web.setCheckable(True)
        self.btn_mode_web.setChecked(True)
        self.btn_mode_web.setProperty("segmented", True)

        self.btn_mode_local = QPushButton("本地表格數據統計（CSV／Excel）")
        self.btn_mode_local.setCheckable(True)
        self.btn_mode_local.setProperty("segmented", True)

        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self.btn_mode_web)
        self._mode_group.addButton(self.btn_mode_local)
        self.btn_mode_web.clicked.connect(lambda: self._switch_mode("web"))
        self.btn_mode_local.clicked.connect(lambda: self._switch_mode("local"))

        mode_bar.addWidget(self.btn_mode_web)
        mode_bar.addWidget(self.btn_mode_local)

        self.online_check = QCheckBox("允許聯網搜尋外網")
        self.online_check.setChecked(default_online)
        self.online_check.toggled.connect(self._refresh_online_badge)
        mode_bar.addWidget(self.online_check)

        self.online_badge = QLabel()
        mode_bar.addWidget(self.online_badge)

        self.btn_search = QPushButton("開始搜尋與整理")
        self.btn_search.setProperty("primary", True)
        self.btn_search.clicked.connect(self.on_run_action)
        self.btn_push = QPushButton("推送簡報…")
        self.btn_push.setEnabled(False)
        self.btn_push.clicked.connect(self._on_push_digest)
        self.btn_export = QPushButton("匯出簡報（AI 精簡報告）")
        self.btn_export.setEnabled(False)
        self.btn_export.clicked.connect(self.on_export_action)
        self.btn_toggle_right = QPushButton("顯示摘要面板")
        self.btn_toggle_right.setCheckable(True)
        self.btn_toggle_right.setChecked(False)
        self.btn_toggle_right.setProperty("ghost", True)
        self.btn_toggle_right.toggled.connect(self._toggle_right_pane)
        mode_bar.addWidget(self.btn_search)
        mode_bar.addWidget(self.btn_push)
        mode_bar.addWidget(self.btn_export)
        mode_bar.addWidget(self.btn_toggle_right)
        root.addLayout(mode_bar)

        # ---- Local File Bar (only shown in local mode) ----
        self.local_file_bar = QWidget()
        lf_lay = QHBoxLayout(self.local_file_bar)
        lf_lay.setContentsMargins(0, 0, 0, 0)
        lf_lay.addWidget(QLabel("本地數據檔："))
        self.file_path_edit = QLineEdit()
        self.file_path_edit.setPlaceholderText("選擇 CSV / Excel 營運、銷售、客訴或紀錄檔案")
        lf_lay.addWidget(self.file_path_edit, 1)
        btn_browse = QPushButton("選擇數據檔…")
        btn_browse.clicked.connect(self.on_import_action)
        lf_lay.addWidget(btn_browse)
        self.local_file_bar.setVisible(False)
        root.addWidget(self.local_file_bar)

        # ---- Compact KPI Metric Strip ----
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(8)
        self.tile_raw = _MetricTile("蒐集總筆數", "-")
        self.tile_matched = _MetricTile("有效命中筆數", "-")
        self.tile_third = _MetricTile("來源網站數", "-")
        self.tile_dup = _MetricTile("排除重複筆數", "-")
        for tile in (self.tile_raw, self.tile_matched, self.tile_third, self.tile_dup):
            kpi_row.addWidget(tile, 1)
        root.addLayout(kpi_row)

        # ---- 3-Pane Master-Detail QSplitter ----
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        # Left pane: Search criteria (stacked vertical layout so inputs never clip horizontally)
        left = QGroupBox("搜尋與篩選條件")
        left_lay = QVBoxLayout(left)
        left_lay.setSpacing(8)

        self.keywords_edit = QLineEdit()
        self.keywords_edit.setPlaceholderText("輸入關鍵詞（逗號分隔），如：室內空氣品質, 智慧節能")
        self.keywords_edit.returnPressed.connect(self.on_run_action)

        self.channel_combo = QComboBox()
        self.channel_combo.addItem("全部（標書＋日報＋視頻＋百科）", "全部")
        self.channel_combo.addItem("政府公開標書（招標／採購）", "公開標書")
        self.channel_combo.addItem("日報與行業新聞文章", "新聞動態")
        self.channel_combo.addItem("行業公開視頻（YouTube）", "行業視頻")
        self.channel_combo.addItem("百科與知識條目", "百科知識")

        self.site_preset_combo = QComboBox()
        for preset_label, domains in PRESET_MONITOR_SITES.items():
            self.site_preset_combo.addItem(preset_label, ", ".join(domains))
        self.site_preset_combo.currentIndexChanged.connect(self._on_site_preset_changed)

        self.sites_edit = QLineEdit(", ".join(next(iter(PRESET_MONITOR_SITES.values()))))
        self.sites_edit.setPlaceholderText("以逗號分隔指定網站，如：dsop.gov.mo, iam.gov.mo")

        self.max_results_spin = QSpinBox()
        self.max_results_spin.setRange(5, 60)
        self.max_results_spin.setValue(20)

        self.match_mode_combo = QComboBox()
        self.match_mode_combo.addItem("符合任一關鍵詞（寬鬆）", "any")
        self.match_mode_combo.addItem("同時符合全部關鍵詞（嚴格）", "all")

        self.source_combo = QComboBox()
        self.source_combo.addItem("全部來源", "全部")
        self.source_combo.addItem("銷售紀錄", "sales")
        self.source_combo.addItem("客訴服務", "support")
        self.source_combo.addItem("系統日誌", "log")

        for cb in (self.channel_combo, self.site_preset_combo, self.match_mode_combo, self.source_combo):
            cb.setMinimumContentsLength(8)
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)

        self.start_date_check = QCheckBox("限制起始日期")
        self.start_date_edit = QDateEdit(QDate(2026, 1, 1))
        self.start_date_edit.setCalendarPopup(True)
        self.start_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.start_date_edit.setEnabled(False)
        self.start_date_check.toggled.connect(self.start_date_edit.setEnabled)

        self.end_date_check = QCheckBox("限制結束日期")
        self.end_date_edit = QDateEdit(QDate(2026, 12, 31))
        self.end_date_edit.setCalendarPopup(True)
        self.end_date_edit.setDisplayFormat("yyyy-MM-dd")
        self.end_date_edit.setEnabled(False)
        self.end_date_check.toggled.connect(self.end_date_edit.setEnabled)

        self.dedup_check = QCheckBox("自動排除重複項目")
        self.dedup_check.setChecked(True)

        # Daily automatic scan schedule (e.g. 09:00 every morning -> auto-generates 1-page briefing)
        self._radar_settings = QSettings("CompanyAIWorkbench", "TenderRadar")
        self.daily_schedule_check = QCheckBox("每日定時自動巡查簡報")
        self.daily_schedule_check.setChecked(
            bool(self._radar_settings.value("daily_enabled", False, type=bool))
        )
        self.daily_time_edit = QTimeEdit()
        self.daily_time_edit.setDisplayFormat("HH:mm")
        saved_hm = str(self._radar_settings.value("daily_time", "09:00") or "09:00")
        qt_time = QTime.fromString(saved_hm, "HH:mm")
        self.daily_time_edit.setTime(qt_time if qt_time.isValid() else QTime(9, 0))
        self.daily_time_edit.setEnabled(self.daily_schedule_check.isChecked())
        self.daily_schedule_check.toggled.connect(self._on_daily_schedule_changed)
        self.daily_time_edit.timeChanged.connect(lambda _t: self._on_daily_schedule_changed(self.daily_schedule_check.isChecked()))
        self._last_auto_scan_date: str = ""
        self._pending_auto_digest: bool = False
        self._daily_timer = QTimer(self)
        self._daily_timer.setInterval(30_000)
        self._daily_timer.timeout.connect(self._check_daily_schedule_tick)
        if self.daily_schedule_check.isChecked():
            self._daily_timer.start()

        # Primary fields (always visible, cleanly stacked)
        left_lay.addWidget(QLabel("關鍵詞："))
        left_lay.addWidget(self.keywords_edit)

        self.lbl_channel = QLabel("情報類型：")
        left_lay.addWidget(self.lbl_channel)
        left_lay.addWidget(self.channel_combo)

        self.lbl_site_preset = QLabel("網站範本：")
        left_lay.addWidget(self.lbl_site_preset)
        left_lay.addWidget(self.site_preset_combo)

        self.lbl_match = QLabel("搜尋方式：")
        left_lay.addWidget(self.lbl_match)
        left_lay.addWidget(self.match_mode_combo)

        self.lbl_source = QLabel("來源類型：")
        left_lay.addWidget(self.lbl_source)
        left_lay.addWidget(self.source_combo)

        # Collapsible advanced settings (prevents clutter and horizontal overflow)
        self.advanced_section = CollapsibleSection("更多篩選與排程設定", expanded=False)
        adv = self.advanced_section.content_layout

        self.lbl_sites = QLabel("監控網站（逗號分隔）：")
        adv.addWidget(self.lbl_sites)
        adv.addWidget(self.sites_edit)

        max_row = QHBoxLayout()
        self.lbl_max = QLabel("最多抓幾篇：")
        max_row.addWidget(self.lbl_max)
        max_row.addWidget(self.max_results_spin, 1)
        adv.addLayout(max_row)

        adv.addWidget(self.start_date_check)
        adv.addWidget(self.start_date_edit)
        adv.addWidget(self.end_date_check)
        adv.addWidget(self.end_date_edit)
        adv.addWidget(self.dedup_check)

        sched_row = QHBoxLayout()
        sched_row.addWidget(self.daily_schedule_check, 1)
        sched_row.addWidget(self.daily_time_edit)
        adv.addLayout(sched_row)

        self.boot_autostart_check = QCheckBox("開機自動在背景啟動（確保重開機也定時巡查）")
        self.boot_autostart_check.setChecked(is_autostart_enabled())
        self.boot_autostart_check.toggled.connect(self._on_boot_autostart_toggled)
        adv.addWidget(self.boot_autostart_check)

        adv.addWidget(QLabel("資料品質："))
        self.kpi_box = QTextBrowser()
        self.kpi_box.setMaximumHeight(110)
        adv.addWidget(self.kpi_box)

        left_lay.addWidget(self.advanced_section)
        left_lay.addStretch(1)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setMinimumWidth(250)
        left_scroll.setWidget(left)
        self.splitter.addWidget(left_scroll)

        # Middle pane: Tabbed results
        self.tabs = QTabWidget()
        self.records_table = QTableWidget(0, 0)
        configure_accessible_table(self.records_table)
        self.records_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.records_table.setSortingEnabled(True)
        self.records_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.records_table.currentCellChanged.connect(self._on_record_selected)
        self.tabs.addTab(self.records_table, "搜尋整理清單")

        self.trend_table = QTableWidget(0, 3)
        configure_accessible_table(self.trend_table)
        self.trend_table.setHorizontalHeaderLabels(["月份", "筆數", "金額加總"])
        self.trend_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.trend_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.trend_table, "月份趨勢")

        self.group_table = QTableWidget(0, 4)
        configure_accessible_table(self.group_table)
        self.group_table.setHorizontalHeaderLabels(["維度", "分組", "筆數", "金額加總"])
        self.group_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.group_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.tabs.addTab(self.group_table, "來源／分組統計")
        self.splitter.addWidget(self.tabs)

        # Right pane: Summary + Selected item preview with clickable URL
        right = QGroupBox("重點整理摘要與內容預覽")
        r_lay = QVBoxLayout(right)
        r_lay.addWidget(QLabel("系統整理摘要："))
        self.summary_view = QTextBrowser()
        r_lay.addWidget(self.summary_view, 2)

        r_lay.addWidget(QLabel("選中項目原文與連結："))
        self.item_preview = QTextBrowser()
        self.item_preview.setOpenExternalLinks(True)
        self.item_preview.setMaximumHeight(170)
        r_lay.addWidget(self.item_preview, 1)

        self.btn_make_video = QPushButton("一鍵轉 AI 短片")
        self.btn_make_video.setProperty("teal", True)
        self.btn_make_video.setEnabled(False)
        self.btn_make_video.setToolTip(
            "自動下載選中的文章／原片，交由 AI 觀看整理並生成分鏡，直接調用影片生成模型產出 AI 短片（支援 Ctrl/Shift 多選）"
        )
        self.btn_make_video.clicked.connect(self._on_send_selected_to_video)
        r_lay.addWidget(self.btn_make_video)

        self.btn_open_url = QPushButton("在瀏覽器中開啟選中原文")
        self.btn_open_url.setEnabled(False)
        self.btn_open_url.clicked.connect(self._open_selected_url)
        r_lay.addWidget(self.btn_open_url)
        self.right_pane = right
        self.right_pane.setVisible(False)
        self.splitter.addWidget(self.right_pane)

        self.splitter.setSizes([280, 740, 315])
        root.addWidget(self.splitter, 1)

        self._selected_url = ""
        self._refresh_online_badge()
        self._switch_mode("web")

    def _toggle_right_pane(self, show: bool) -> None:
        self.right_pane.setVisible(show)
        self.btn_toggle_right.setText("收合摘要面板" if show else "顯示摘要面板")
        if show:
            self.splitter.setSizes([270, 560, 315])

    def _refresh_online_badge(self) -> None:
        is_on = self.online_check.isChecked()
        if is_on:
            self.online_badge.setObjectName("OnlineBadgeOn")
            self.online_badge.setText("外網搜尋：已開啟")
        else:
            self.online_badge.setObjectName("OnlineBadgeOff")
            self.online_badge.setText("外網搜尋：已關閉")
        self.online_badge.style().unpolish(self.online_badge)
        self.online_badge.style().polish(self.online_badge)
        self.online_toggled.emit(is_on)

    def _on_boot_autostart_toggled(self, checked: bool) -> None:
        ok, msg = set_autostart_enabled(bool(checked), minimized=True)
        if not ok:
            self.boot_autostart_check.blockSignals(True)
            self.boot_autostart_check.setChecked(not checked)
            self.boot_autostart_check.blockSignals(False)
            show_friendly_error(self, "開機自啟動設定失敗", msg)
            return
        self.status_message.emit(msg)

    def _on_site_preset_changed(self) -> None:
        self.sites_edit.setText(str(self.site_preset_combo.currentData() or ""))

    def _clear_results(self) -> None:
        self.current_report = None
        self.btn_export.setEnabled(False)
        self.btn_push.setEnabled(False)
        self.tile_raw.set_metric("蒐集總筆數", "-")
        self.tile_matched.set_metric("有效命中筆數", "-")
        self.tile_dup.set_metric("排除重複筆數", "-")
        self.tile_third.set_metric("來源網站數" if self._mode == "web" else "命中金額加總", "-")
        self.kpi_box.clear()
        self.summary_view.clear()
        self.item_preview.clear()
        self.records_table.setRowCount(0)
        self.trend_table.setRowCount(0)
        self.group_table.setRowCount(0)
        self._selected_url = ""
        self.btn_open_url.setEnabled(False)
        self.btn_make_video.setEnabled(False)

    def _switch_mode(self, mode: str) -> None:
        mode_changed = mode != self._mode
        self._mode = mode
        is_web = mode == "web"
        self.btn_mode_web.setChecked(is_web)
        self.btn_mode_local.setChecked(not is_web)

        self.local_file_bar.setVisible(not is_web)
        self.online_check.setVisible(is_web)
        self.online_badge.setVisible(is_web)
        self.lbl_channel.setVisible(is_web)
        self.channel_combo.setVisible(is_web)
        self.lbl_site_preset.setVisible(is_web)
        self.site_preset_combo.setVisible(is_web)
        self.lbl_sites.setVisible(is_web)
        self.sites_edit.setVisible(is_web)
        self.lbl_max.setVisible(is_web)
        self.max_results_spin.setVisible(is_web)
        self.btn_push.setVisible(is_web)

        self.lbl_match.setVisible(not is_web)
        self.match_mode_combo.setVisible(not is_web)
        self.lbl_source.setVisible(not is_web)
        self.source_combo.setVisible(not is_web)
        self.btn_open_url.setVisible(is_web)
        self.btn_make_video.setVisible(is_web)

        if mode_changed:
            self._clear_results()
            self.emit_count_summary("資料筆數：-")

        if is_web:
            self.btn_export.setText("匯出簡報（AI 精簡報告）")
            self.step_guide.setText(
                "操作步驟（外網搜尋模式）：1. 開啟「允許聯網搜尋外網」並輸入關鍵詞  →  "
                "2. 按「開始搜尋與整理」  →  3. 點「匯出簡報（AI 精簡報告）」由 AI 深度理解來源並產出精簡報告"
            )
            self.tile_third.set_metric("來源網站數", "-")
        else:
            self.btn_export.setText("匯出報表（AI 精簡報告）")
            self.step_guide.setText(
                "操作步驟（本地表格模式）：1. 選擇本地 CSV / Excel 數據檔  →  "
                "2. 左側輸入關鍵詞與日期並點擊藍色「開始搜尋與整理」  →  3. 點「匯出報表（AI 精簡報告）」"
            )
            self.tile_third.set_metric("命中金額加總", "-")

    def _fit_records_columns(self, font_pt: int = 11) -> None:
        if self.records_table.columnCount() == 0:
            return
        scale = max(1.0, font_pt / 11.0)
        self.records_table.resizeColumnsToContents()
        if self._mode == "web":
            min_widths = [105, 110, 82, 260, 240]
        else:
            min_widths = [110, 72, 120, 110, 68, 220, 95]
        for col in range(self.records_table.columnCount()):
            base = min_widths[col] if col < len(min_widths) else 100
            target = max(self.records_table.columnWidth(col) + 14, int(base * scale))
            self.records_table.setColumnWidth(col, min(target, int(360 * scale)))

    def on_font_changed(self, font_pt: int) -> None:
        self._fit_records_columns(font_pt)

    def reset_layout(self) -> None:
        self.splitter.setSizes([310, 540, 315])

    def on_import_action(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "選取本地數據檔案", "", "數據檔案 (*.csv *.xlsx *.xls);;所有檔案 (*.*)"
        )
        if path:
            self._switch_mode("local")
            self.file_path_edit.setText(path)
            self.file_path_edit.setCursorPosition(0)

    def on_load_sample_data(self) -> None:
        if self._mode == "web":
            self.keywords_edit.setText("室內空氣品質監測器, 智慧節能")
            # NEVER silently change user's online permission toggle
            if self.online_check.isChecked():
                self.status_message.emit("已填入外網搜尋範例關鍵詞，請點擊「開始搜尋與整理」。")
            else:
                self.status_message.emit("已填入範例關鍵詞（目前外網搜尋為關閉狀態，如需聯網請自行勾選上方開關）。")
            return
        csv_p = get_test_data_dir() / "module3_reports" / "business_records.csv"
        if not csv_p.exists():
            show_friendly_error(self, "找不到示範數據檔", "請先執行示範測試資料生成。")
            return
        self.file_path_edit.setText(str(csv_p))
        self.file_path_edit.setCursorPosition(0)
        self.keywords_edit.setText("IAQS, 節能")
        self.status_message.emit("已載入跨月份示範銷售／客訴／日誌數據表格。")

    def on_run_action(self) -> None:
        kws = [k.strip() for k in self.keywords_edit.text().replace("，", ",").split(",") if k.strip()]
        start_str = self.start_date_edit.date().toString("yyyy-MM-dd") if self.start_date_check.isChecked() else ""
        end_str = self.end_date_edit.date().toString("yyyy-MM-dd") if self.end_date_check.isChecked() else ""

        if self._mode == "web":
            if not kws:
                show_friendly_error(
                    self,
                    "請先輸入搜尋關鍵詞",
                    "請在左側「關鍵詞」欄位輸入您想從外網搜尋的主題（例如：室內空氣品質、智慧節能）。",
                )
                return
            if not self.online_check.isChecked():
                show_friendly_error(
                    self,
                    "目前為離線模式",
                    "您已關閉「允許聯網搜尋外網」開關，系統不會連線外網。",
                    "請勾選上方「允許聯網搜尋外網」，或切換至「本地表格數據統計」。",
                )
                return
            target_sites = [s.strip() for s in self.sites_edit.text().replace("，", ",").split(",") if s.strip()]
            self.run_in_background(
                self.service.search_web_and_aggregate,
                kws,
                online_enabled=True,
                start_date=start_str,
                end_date=end_str,
                channel_filter=str(self.channel_combo.currentData() or "全部"),
                max_results=self.max_results_spin.value(),
                deduplicate=self.dedup_check.isChecked(),
                target_sites=target_sites,
                on_success=self._on_report_ready,
                on_error=lambda err: show_friendly_error(
                    self, "外網搜尋未完成", err, "請檢查網路連線，或稍後重試。"
                ),
            )
            return

        # Local CSV / Excel mode
        fp = self.file_path_edit.text().strip()
        if not fp or not Path(fp).exists():
            show_friendly_error(self, "請先選取數據檔", "找不到指定的本地數據檔案，請選擇 CSV 或 Excel 檔案。")
            return
        self.run_in_background(
            self.service.search_and_aggregate,
            fp,
            kws,
            start_date=start_str,
            end_date=end_str,
            source_filter=str(self.source_combo.currentData() or "全部"),
            deduplicate=self.dedup_check.isChecked(),
            match_mode=str(self.match_mode_combo.currentData() or "any"),
            on_success=self._on_report_ready,
            on_error=lambda err: show_friendly_error(self, "搜查統計失敗", err),
        )

    def _on_report_ready(self, rep: KeywordReportResult) -> None:
        self.current_report = rep
        self.btn_export.setEnabled(True)
        self.btn_push.setEnabled(rep.search_mode == "web" and rep.matched_rows > 0)
        self.btn_make_video.setEnabled(rep.search_mode == "web" and len(rep.matched_records) > 0)
        self.tile_raw.set_metric("蒐集總筆數", str(rep.total_raw_rows))
        self.tile_matched.set_metric("有效命中筆數", str(rep.matched_rows))
        self.tile_dup.set_metric("排除重複筆數", str(rep.duplicate_rows))
        if rep.search_mode == "web":
            self.tile_third.set_metric("來源網站數", str(len(rep.by_region)))
        else:
            self.tile_third.set_metric("命中金額加總", f"{rep.amount_sum:,.2f}")

        miss_txt = (
            "、".join(f"{COL_ZH_MAP.get(k, k)}({v}筆)" for k, v in rep.missing_field_counts.items())
            if rep.missing_field_counts
            else "無缺漏"
        )
        warn_txt = f"\n提醒：{'；'.join(rep.warnings)}" if rep.warnings else ""
        self.kpi_box.setPlainText(
            f"模式：{'外網聯網搜尋' if rep.search_mode == 'web' else '本地表格統計'}\n"
            f"缺漏標註：{miss_txt}{warn_txt}"
        )
        self.summary_view.setPlainText(rep.narrative_summary)

        # Populate main records table
        self.records_table.setSortingEnabled(False)
        if rep.matched_records:
            raw_cols = list(rep.matched_records[0].keys())
            if rep.search_mode == "web":
                preferred = ["date", "channel", "relevance_score", "source", "title", "deadline", "recommended_action"]
                cols = [c for c in preferred if c in raw_cols]
            else:
                preferred = ["date", "region", "product_line", "amount", "source_type", "description", "record_id"]
                cols = [c for c in preferred if c in raw_cols] + [c for c in raw_cols if c not in preferred]

            self.records_table.setColumnCount(len(cols))
            self.records_table.setHorizontalHeaderLabels([COL_ZH_MAP.get(c, c) for c in cols])
            self.records_table.setRowCount(len(rep.matched_records))
            for r, rec in enumerate(rep.matched_records):
                for c, col_name in enumerate(cols):
                    raw_val = rec.get(col_name, "")
                    if col_name == "source_type":
                        item = QTableWidgetItem(SOURCE_ZH_MAP.get(str(raw_val).lower(), str(raw_val)))
                    elif _is_amount_column(col_name):
                        num, ok = _parse_numeric_sort_val(raw_val)
                        if ok:
                            raw_s = str(raw_val).strip()
                            if isinstance(raw_val, (int, float)) or re.fullmatch(r"[-+]?\d[\d,]*(?:\.\d+)?", raw_s):
                                disp = f"{num:,.2f}"
                            else:
                                disp = raw_s
                        else:
                            disp = "" if raw_val == "" else str(raw_val)
                        item = _NumericTableItem(disp)
                        item.setData(Qt.ItemDataRole.UserRole + 1, num)
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    elif _is_score_column(col_name):
                        num, _ok = _parse_numeric_sort_val(raw_val)
                        item = _NumericTableItem(str(raw_val))
                        item.setData(Qt.ItemDataRole.UserRole + 1, num)
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    else:
                        item = QTableWidgetItem(str(raw_val))
                    if c == 0:
                        item.setData(Qt.ItemDataRole.UserRole, r)
                    self.records_table.setItem(r, c, item)
            self._fit_records_columns()
            self.records_table.selectRow(0)
            self._on_record_selected(0, 0, -1, -1)
        else:
            self.records_table.setRowCount(0)
            self.item_preview.clear()
            self._selected_url = ""
            self.btn_open_url.setEnabled(False)
        self.records_table.setSortingEnabled(True)

        # Monthly trend table
        self.trend_table.setRowCount(len(rep.monthly_trend))
        for r, row in enumerate(rep.monthly_trend):
            self.trend_table.setItem(r, 0, QTableWidgetItem(row["month"]))
            self.trend_table.setItem(r, 1, QTableWidgetItem(str(row["count"])))
            amt_txt = "-" if rep.search_mode == "web" else f"{row['amount_sum']:,.2f}"
            self.trend_table.setItem(r, 2, QTableWidgetItem(amt_txt))

        # Group breakdown table
        dim1 = "來源網站" if rep.search_mode == "web" else "地區"
        dim2 = "資訊類型" if rep.search_mode == "web" else "產品線"
        all_groups = [(dim1, g) for g in rep.by_region] + [(dim2, g) for g in rep.by_product_line]
        self.group_table.setRowCount(len(all_groups))
        for r, (dim, g) in enumerate(all_groups):
            self.group_table.setItem(r, 0, QTableWidgetItem(dim))
            self.group_table.setItem(r, 1, QTableWidgetItem(g["group"]))
            self.group_table.setItem(r, 2, QTableWidgetItem(str(g["count"])))
            amt_txt = "-" if rep.search_mode == "web" else f"{g['amount_sum']:,.2f}"
            self.group_table.setItem(r, 3, QTableWidgetItem(amt_txt))

        if rep.search_mode == "web":
            self.status_message.emit(f"外網搜尋整理完成：共整理 {rep.matched_rows} 篇有效資訊。")
            self.emit_count_summary(f"外網整理：{rep.matched_rows} 篇（{len(rep.by_region)} 個來源）")
            if getattr(self, "_pending_auto_digest", False):
                self._pending_auto_digest = False
                self.run_in_background(
                    self.service.push_report_digest,
                    rep,
                    on_success=self._on_auto_digest_done,
                    on_error=lambda err: self.status_message.emit(f"每日定時簡報輸出失敗：{err}"),
                )
        else:
            self._pending_auto_digest = False
            self.status_message.emit(f"本地搜查完成：共命中 {rep.matched_rows} 筆，金額總計 {rep.amount_sum:,.2f}。")
            self.emit_count_summary(f"命中紀錄：{rep.matched_rows} / {rep.total_raw_rows} 筆")

    def _on_auto_digest_done(self, res: PushResult) -> None:
        self._last_output_path = Path(res.digest_html_path) if res.digest_html_path else None
        if self.current_report and self.current_report.ai_executive_report:
            self.summary_view.setMarkdown(self.current_report.ai_executive_report)
        name = Path(res.digest_html_path).name if res.digest_html_path else ""
        self.status_message.emit(f"每日定時巡查完成！已自動產出《每日簡報》：{name}")

    def _on_record_selected(self, row: int, _c: int, _pr: int, _pc: int) -> None:
        if not self.current_report or row < 0 or row >= self.records_table.rowCount():
            return
        anchor = self.records_table.item(row, 0)
        orig_idx = anchor.data(Qt.ItemDataRole.UserRole) if anchor is not None else row
        if not isinstance(orig_idx, int) or not (0 <= orig_idx < len(self.current_report.matched_records)):
            return
        rec = self.current_report.matched_records[orig_idx]
        if self.current_report.search_mode == "web":
            raw_url = str(rec.get("url", "")).strip()
            safe_url = raw_url if raw_url.startswith(("http://", "https://")) else ""
            self._selected_url = safe_url
            self.btn_open_url.setEnabled(bool(safe_url))
            esc_url = html.escape(safe_url, quote=True)
            link_html = f'<a href="{esc_url}">{esc_url}</a>' if safe_url else "無連結"
            self.item_preview.setHtml(
                f"<b>{html.escape(str(rec.get('title', '')))}</b><br/>"
                f"<span style='color:#64748B;'>日期：{html.escape(str(rec.get('date', '')))} ｜ "
                f"來源：{html.escape(str(rec.get('source', '')))}</span>"
                f"<p>{html.escape(str(rec.get('snippet', '')))}</p>"
                f"<div>原文：{link_html}</div>"
            )
        else:
            self._selected_url = ""
            self.btn_open_url.setEnabled(False)
            lines = [
                f"<b>{html.escape(str(COL_ZH_MAP.get(k, k)))}：</b>{html.escape(str(v))}"
                for k, v in rec.items()
            ]
            self.item_preview.setHtml("<br/>".join(lines))

    def _open_selected_url(self) -> None:
        if self._selected_url and self._selected_url.startswith(("http://", "https://")):
            QDesktopServices.openUrl(QUrl(self._selected_url))

    def _on_send_selected_to_video(self) -> None:
        if not self.current_report or self.current_report.search_mode != "web" or not self.current_report.matched_records:
            show_friendly_error(self, "尚無外網素材", "請先執行外網搜尋並點選至少一筆文章、標書或影片項目。")
            return

        selected_rows = sorted({idx.row() for idx in self.records_table.selectedIndexes()})
        if not selected_rows:
            cur = self.records_table.currentRow()
            selected_rows = [cur] if cur >= 0 else [0]

        chosen: list[dict] = []
        seen_idx: set[int] = set()
        for r in selected_rows:
            anchor = self.records_table.item(r, 0)
            orig_idx = anchor.data(Qt.ItemDataRole.UserRole) if anchor is not None else r
            if isinstance(orig_idx, int) and 0 <= orig_idx < len(self.current_report.matched_records) and orig_idx not in seen_idx:
                seen_idx.add(orig_idx)
                chosen.append(dict(self.current_report.matched_records[orig_idx]))
        if not chosen:
            chosen = [dict(self.current_report.matched_records[0])]

        kws = [k.strip() for k in self.keywords_edit.text().replace("，", ",").split(",") if k.strip()]
        self.status_message.emit(f"已送出 {len(chosen)} 筆網路素材至影片工坊，開始下載與 AI 觀影分鏡…")
        self.send_to_video_studio.emit(chosen, kws)

    def on_export_action(self) -> None:
        if not self.current_report or self.current_report.search_mode != self._mode:
            show_friendly_error(self, "尚無目前模式的報表", "請先在目前模式下執行「開始搜尋與整理」，再匯出簡報。")
            return
        self.run_in_background(
            self.service.export_report,
            self.current_report,
            output_dir=get_exports_dir("keyword_reports"),
            on_success=self._on_export_done,
            on_error=lambda err: show_friendly_error(self, "簡報匯出失敗", err),
        )

    def _on_export_done(self, paths: tuple[Path, Path]) -> None:
        xlsx_p, html_p = paths
        self._last_output_path = html_p
        concise_md = (
            (self.current_report.ai_executive_report or self.current_report.narrative_summary)
            if self.current_report
            else ""
        )
        if concise_md:
            self.summary_view.setMarkdown(concise_md)
        self.status_message.emit("AI 已完成來源內容理解並產出精簡報告與 Excel／網頁版簡報。")
        dlg = _ConciseReportDialog(
            title="AI 精簡情報報告（已完成匯出）",
            report_markdown=concise_md,
            subtitle=f"已同步儲存網頁版簡報（{html_p.name}）與 Excel 明細（{xlsx_p.name}）。",
            html_path=html_p,
            secondary_path=xlsx_p,
            secondary_label="開啟 Excel 明細",
            parent=self,
        )
        dlg.exec()

    def _on_push_digest(self) -> None:
        if not self.current_report or self.current_report.search_mode != "web":
            show_friendly_error(self, "尚無外網情報結果", "請先執行外網標書與行業資訊搜尋。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("整理並推送行業情報與標書簡報")
        dlg.resize(520, 320)
        form = QFormLayout(dlg)
        webhook_ed = QLineEdit()
        webhook_ed.setPlaceholderText("選填：企業微信 / 釘釘 / 飛書 / Telegram Webhook 網址（留空則輸出本地簡報檔）")
        smtp_host_ed = QLineEdit()
        smtp_host_ed.setPlaceholderText("選填：SMTP 郵件伺服器（如 smtp.office365.com）")
        smtp_to_ed = QLineEdit()
        smtp_to_ed.setPlaceholderText("選填：收件人 Email（如 team@company.com）")
        smtp_user_ed = QLineEdit()
        smtp_user_ed.setPlaceholderText("選填：寄件帳號")
        smtp_pwd_ed = QLineEdit()
        smtp_pwd_ed.setEchoMode(QLineEdit.EchoMode.Password)
        smtp_pwd_ed.setPlaceholderText("選填：SMTP 授權碼或密碼")
        form.addRow("Webhook 網址：", webhook_ed)
        form.addRow("SMTP 伺服器：", smtp_host_ed)
        form.addRow("收件人 Email：", smtp_to_ed)
        form.addRow("寄件帳號：", smtp_user_ed)
        form.addRow("授權碼／密碼：", smtp_pwd_ed)
        tip = QLabel("提示：若尚未設定 Webhook 或郵件，直接點擊「立即整理並推送」仍會自動產生精美的 Markdown＋網頁版簡報供立即轉發。")
        tip.setWordWrap(True)
        tip.setObjectName("StepGuideLabel")
        form.addRow("", tip)
        btns = QHBoxLayout()
        b_cancel = QPushButton("取消")
        b_cancel.clicked.connect(dlg.reject)
        b_go = QPushButton("立即整理並推送")
        b_go.setProperty("teal", True)
        b_go.clicked.connect(dlg.accept)
        btns.addWidget(b_cancel)
        btns.addWidget(b_go)
        form.addRow("", btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        smtp_cfg = (
            {
                "host": smtp_host_ed.text().strip(),
                "to_email": smtp_to_ed.text().strip(),
                "username": smtp_user_ed.text().strip(),
                "password": smtp_pwd_ed.text().strip(),
            }
            if smtp_host_ed.text().strip() and smtp_to_ed.text().strip()
            else None
        )
        self.run_in_background(
            self.service.push_report_digest,
            self.current_report,
            webhook_url=webhook_ed.text().strip(),
            smtp_config=smtp_cfg,
            on_success=self._on_push_done,
            on_error=lambda err: show_friendly_error(self, "簡報推送失敗", err),
        )

    def _on_push_done(self, res: PushResult) -> None:
        self._last_output_path = Path(res.digest_html_path) if res.digest_html_path else None
        concise_md = (
            (self.current_report.ai_executive_report or self.current_report.narrative_summary)
            if self.current_report
            else ""
        )
        if concise_md:
            self.summary_view.setMarkdown(concise_md)
        self.status_message.emit(res.message)
        dlg = _ConciseReportDialog(
            title=f"AI 精簡情報簡報（{res.channel}）",
            report_markdown=concise_md,
            subtitle=res.message,
            html_path=Path(res.digest_html_path) if res.digest_html_path else None,
            secondary_path=Path(res.digest_md_path) if res.digest_md_path else None,
            secondary_label="開啟 Markdown 簡報",
            parent=self,
        )
        dlg.exec()

    def _on_daily_schedule_changed(self, enabled: bool) -> None:
        self.daily_time_edit.setEnabled(bool(enabled))
        t_str = self.daily_time_edit.time().toString("HH:mm")
        self._radar_settings.setValue("daily_enabled", bool(enabled))
        self._radar_settings.setValue("daily_time", t_str)
        if enabled:
            if not self._daily_timer.isActive():
                self._daily_timer.start()
            self.status_message.emit(f"已開啟每日定時自動巡查（每日 {t_str} 自動掃描並產出《每日簡報》）。")
        else:
            self._daily_timer.stop()
            self.status_message.emit("已關閉每日定時自動巡查。")

    def _check_daily_schedule_tick(self, now_time: Optional[QTime] = None, today_str: Optional[str] = None) -> bool:
        """Check whether the daily scheduled scan time has arrived; returns True if triggered."""
        if not self.daily_schedule_check.isChecked():
            return False
        if self._mode != "web" or not self.online_check.isChecked():
            return False
        if self._active_worker and self._active_worker.isRunning():
            return False
        cur_t = now_time or QTime.currentTime()
        sched_t = self.daily_time_edit.time()
        day = today_str or date.today().isoformat()
        if self._last_auto_scan_date == day:
            return False
        if cur_t.hour() == sched_t.hour() and cur_t.minute() == sched_t.minute():
            if not self.keywords_edit.text().strip():
                self.keywords_edit.setText("機電, 空調, 環保節能, 水質監測")
            self._last_auto_scan_date = day
            self._pending_auto_digest = True
            self.status_message.emit(f"已達排程時間（{sched_t.toString('HH:mm')}），自動執行每日標書與新聞巡查…")
            self.on_run_action()
            return True
        return False
