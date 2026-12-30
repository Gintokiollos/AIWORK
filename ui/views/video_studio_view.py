"""Module 6 View: AI Video Studio (Tab 1: Storyboard Planner + Tab 2: FFmpeg Highlight Auto-Clipper)."""

from __future__ import annotations

import html
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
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
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.paths import get_exports_dir, get_test_data_dir
from core.video_adapter import VideoJobResult
from core.video_clipper import DEFAULT_BUSINESS_KEYWORDS, HighlightReelResult, VideoHighlightClip, find_ffmpeg_bins
from services.video_studio import MediaToVideoPackage, StoryboardScene, VideoStudioService
from ui.views.base_view import BaseModuleView
from ui.widgets.common import (
    FlowLayout,
    configure_accessible_table,
    create_step_guide,
    show_export_success_dialog,
    show_friendly_error,
)


class VideoStudioView(BaseModuleView):
    """Dual-tab workspace: AI Storyboard Planner + Local FFmpeg Highlight Short-Video Auto-Clipper."""

    def __init__(self, service: VideoStudioService, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.service = service
        self.scenes: List[StoryboardScene] = []
        self.clips: List[VideoHighlightClip] = []
        self._current_media_pkg: Optional[MediaToVideoPackage] = None
        self._updating_table = False
        self._updating_clips = False

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        self.mode_tabs = QTabWidget()
        root.addWidget(self.mode_tabs, 1)

        # =====================================================================
        # TAB 1: AI Storyboard Planner (100% preserved existing workflow)
        # =====================================================================
        tab1 = QWidget()
        t1_lay = QVBoxLayout(tab1)
        t1_lay.setContentsMargins(8, 8, 8, 8)
        t1_lay.setSpacing(8)

        self.step_guide = create_step_guide("")
        t1_lay.addWidget(self.step_guide)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)

        left = QGroupBox("影片腳本參數")
        left_lay = QVBoxLayout(left)
        left_lay.setSpacing(8)
        form = QFormLayout()
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setSpacing(6)
        self.topic_edit = QLineEdit()
        self.topic_edit.setPlaceholderText("例如：多合一室內空氣品質監測器新品介紹")
        self.audience_edit = QLineEdit("企業設施管理主管與系統整合商")
        self.duration_spin = QSpinBox()
        self.duration_spin.setRange(12, 180)
        self.duration_spin.setValue(30)
        self.style_combo = QComboBox()
        self.style_combo.addItems(["專業商務科技風", "簡潔產品實拍風", "節能環保紀實風", "教育訓練解說風"])
        self.short_aspect_combo = QComboBox()
        self.short_aspect_combo.addItem("豎屏短片 9:16", "9:16")
        self.short_aspect_combo.addItem("橫屏短片 16:9", "16:9")
        self.short_aspect_combo.addItem("方形 1:1", "1:1")
        self.resolution_combo = QComboBox()
        self.resolution_combo.addItem("480p 省錢標準（約省 55% 費用）", "480p")
        self.resolution_combo.addItem("720p 高清（平衡畫質與費用）", "720p")
        self.resolution_combo.addItem("1080p 超清（費用最高）", "1080p")
        self.gen_mode_combo = QComboBox()
        self.gen_mode_combo.addItem("合併分鏡單次生成（快速省額度）", "single")
        self.gen_mode_combo.addItem("逐幕調用 AI 模型並拼接（多鏡頭）", "per_shot")
        self.brief_edit = QTextEdit()
        self.brief_edit.setMinimumHeight(90)
        self.brief_edit.setPlaceholderText("可貼上產品簡介，或從「標書情報」點擊「一鍵轉 AI 短片」自動帶入整理內容")

        form.addRow("影片主題：", self.topic_edit)
        form.addRow("給誰看（觀眾）：", self.audience_edit)
        form.addRow("總片長(秒)：", self.duration_spin)
        form.addRow("視覺風格：", self.style_combo)
        form.addRow("輸出比例：", self.short_aspect_combo)
        form.addRow("影片清晰度：", self.resolution_combo)
        form.addRow("AI 生成方式：", self.gen_mode_combo)
        form.addRow("素材／簡介：", self.brief_edit)
        left_lay.addLayout(form, 1)

        btn_gen = QPushButton("1. 自動產生每幕腳本")
        btn_gen.setProperty("primary", True)
        btn_gen.clicked.connect(self.on_run_action)
        self.btn_video = QPushButton()
        self.btn_video.clicked.connect(self.on_export_action)
        self.btn_cut_source = QPushButton("剪輯已下載原片 (.mp4)")
        self.btn_cut_source.setVisible(False)
        self.btn_cut_source.setToolTip("直接以 FFmpeg 裁剪並拼接剛下載的原始影片精華片段")
        self.btn_cut_source.clicked.connect(self._on_cut_downloaded_source)
        left_lay.addWidget(btn_gen)
        left_lay.addWidget(self.btn_video)
        left_lay.addWidget(self.btn_cut_source)

        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setWidget(left)
        left_scroll.setMinimumWidth(295)
        self.splitter.addWidget(left_scroll)

        mid = QWidget()
        m_lay = QVBoxLayout(mid)
        m_lay.setContentsMargins(0, 0, 0, 0)
        m_lbl = QLabel("分鏡腳本表（雙擊任意欄位可直接修改秒數、畫面、旁白與畫面提示詞）")
        m_lbl.setWordWrap(True)
        m_lay.addWidget(m_lbl)
        self.table = QTableWidget(0, 6)
        configure_accessible_table(self.table)
        self.table.setWordWrap(True)
        self.table.setHorizontalHeaderLabels(["鏡頭", "秒數", "畫面描述", "旁白台詞", "畫面生成提示詞", "素材來源"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setStretchLastSection(False)
        self._apply_table_widths(11)
        self.table.itemChanged.connect(self._on_cell_changed)
        m_lay.addWidget(self.table, 1)

        row_btns = QHBoxLayout()
        btn_add = QPushButton("新增鏡頭")
        btn_add.clicked.connect(self._on_add_scene)
        btn_del = QPushButton("刪除選取鏡頭")
        btn_del.clicked.connect(self._on_del_scene)
        row_btns.addWidget(btn_add)
        row_btns.addWidget(btn_del)
        row_btns.addStretch()
        m_lay.addLayout(row_btns)
        self.splitter.addWidget(mid)

        right = QGroupBox("輸出結果與製作包說明")
        r_lay = QVBoxLayout(right)
        self.output_browser = QTextBrowser()
        r_lay.addWidget(self.output_browser)
        self.splitter.addWidget(right)

        self.splitter.setSizes([315, 560, 265])
        mid.setMinimumWidth(340)
        right.setMinimumWidth(230)
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        t1_lay.addWidget(self.splitter, 1)
        self._refresh_video_mode_ui()
        self.mode_tabs.addTab(tab1, "1. AI 分鏡腳本規劃")

        # =====================================================================
        # TAB 2: FFmpeg Highlight Short-Video Auto-Clipper (NEW!)
        # =====================================================================
        tab2 = QWidget()
        t2_lay = QVBoxLayout(tab2)
        t2_lay.setContentsMargins(8, 8, 8, 8)
        t2_lay.setSpacing(8)

        ffmpeg_bin, _ = find_ffmpeg_bins()
        ff_status = "已偵測本機 FFmpeg，可直接自動剪片成 MP4" if ffmpeg_bin else "未偵測 FFmpeg（將匯出剪輯時間軸清單）"
        t2_lay.addWidget(
            create_step_guide(
                f"短片自動剪輯步驟：1. 選擇本地長影片（可附字幕 .srt/.vtt）或輸入影片網址  →  "
                f"2. 按藍色「AI 偵測業務精華片段」  →  3. 勾選／微調秒數後按「一鍵剪輯成短片 (.mp4)」（狀態：{ff_status}）"
            )
        )

        # Source controls (FlowLayout responsive)
        src_bar = FlowLayout(h_spacing=8, v_spacing=6)
        src_bar.addWidget(QLabel("原始影片："))
        self.clip_video_edit = QLineEdit()
        self.clip_video_edit.setMinimumWidth(220)
        self.clip_video_edit.setPlaceholderText("選擇本地 .mp4 / .mov / .mkv 影片")
        btn_pick_vid = QPushButton("選擇影片…")
        btn_pick_vid.clicked.connect(self._on_pick_clip_video)
        src_bar.addWidget(self.clip_video_edit)
        src_bar.addWidget(btn_pick_vid)

        src_bar.addWidget(QLabel("字幕檔(選填)："))
        self.clip_sub_edit = QLineEdit()
        self.clip_sub_edit.setMinimumWidth(160)
        self.clip_sub_edit.setPlaceholderText("自動配對同名 .srt/.vtt")
        btn_pick_sub = QPushButton("選擇字幕…")
        btn_pick_sub.clicked.connect(self._on_pick_clip_sub)
        src_bar.addWidget(self.clip_sub_edit)
        src_bar.addWidget(btn_pick_sub)
        t2_lay.addLayout(src_bar)

        url_bar = FlowLayout(h_spacing=8, v_spacing=6)
        url_bar.addWidget(QLabel("或公開影片網址："))
        self.clip_url_edit = QLineEdit()
        self.clip_url_edit.setMinimumWidth(260)
        self.clip_url_edit.setPlaceholderText("貼上公開影片連結（需本機裝有 yt-dlp）")
        btn_fetch_url = QPushButton("下載網路影片")
        btn_fetch_url.clicked.connect(self._on_fetch_online_video)
        url_bar.addWidget(self.clip_url_edit)
        url_bar.addWidget(btn_fetch_url)
        t2_lay.addLayout(url_bar)

        param_bar = FlowLayout(h_spacing=8, v_spacing=6)
        param_bar.addWidget(QLabel("業務關鍵詞："))
        self.clip_kw_edit = QLineEdit(", ".join(DEFAULT_BUSINESS_KEYWORDS[:8]))
        self.clip_kw_edit.setMinimumWidth(240)
        param_bar.addWidget(self.clip_kw_edit)

        param_bar.addWidget(QLabel("輸出比例："))
        self.clip_aspect_combo = QComboBox()
        self.clip_aspect_combo.addItem("保持原比例", "original")
        self.clip_aspect_combo.addItem("橫屏 16:9 (1280×720)", "16:9")
        self.clip_aspect_combo.addItem("豎屏短片 9:16 (720×1280)", "9:16")
        param_bar.addWidget(self.clip_aspect_combo)

        param_bar.addWidget(QLabel("最多段數："))
        self.clip_max_spin = QSpinBox()
        self.clip_max_spin.setRange(1, 10)
        self.clip_max_spin.setValue(4)
        param_bar.addWidget(self.clip_max_spin)

        btn_detect_clips = QPushButton("1. AI 偵測業務精華片段")
        btn_detect_clips.setProperty("primary", True)
        btn_detect_clips.clicked.connect(self._on_detect_highlights)
        self.btn_render_reel = QPushButton("2. 一鍵剪輯成短片 (.mp4)")
        self.btn_render_reel.setEnabled(False)
        self.btn_render_reel.clicked.connect(self._on_render_highlight_reel)
        param_bar.addWidget(btn_detect_clips)
        param_bar.addWidget(self.btn_render_reel)
        t2_lay.addLayout(param_bar)

        self.clip_table = QTableWidget(0, 7)
        configure_accessible_table(self.clip_table)
        self.clip_table.setWordWrap(True)
        self.clip_table.setHorizontalHeaderLabels(
            ["保留", "片段", "開始(秒)", "結束(秒)", "相關度", "精華標題", "入選理由"]
        )
        self.clip_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.clip_table.horizontalHeader().setStretchLastSection(True)
        for ci, w in enumerate([52, 52, 78, 78, 68, 190]):
            self.clip_table.setColumnWidth(ci, w)
        self.clip_table.itemChanged.connect(self._on_clip_cell_changed)
        t2_lay.addWidget(self.clip_table, 1)

        self.mode_tabs.addTab(tab2, "2. 影片精華自動剪輯（短片製作）")

    def _refresh_video_mode_ui(self) -> None:
        is_live = self.service.video_adapter.is_live
        model_name = self.service.video_adapter.config.video_model_name or "影片生成模型"
        export_btn_label = (
            "2. 一鍵生成 AI 影片" if is_live else "2. 匯出分鏡腳本與製作包"
        )
        self.btn_video.setText(export_btn_label)
        self.btn_video.setToolTip(
            "使用 AI 自動生成影片並下載成 MP4"
            if is_live
            else "請先在系統設定啟用 AI 影片功能"
        )
        self.step_guide.setText(
            f"操作步驟：1. 左側填寫主題（或由「標書情報」一鍵送入素材）並產生分鏡  →  "
            f"2. 在中間雙擊微調各幕畫面與提示詞  →  3. 點擊「{export_btn_label}」（目前模型：{model_name}）"
        )
        if not self.scenes:
            if is_live:
                self.output_browser.setPlainText(
                    f"已就緒的 AI 影片生成模型：{model_name}\n"
                    "• 點擊「2. 調用 AI 模型生成影片」後，系統會提交分鏡至 API 影片生成模型、自動輪詢進度、下載生成的 MP4 並完成多鏡頭拼接。\n"
                    "• 同時會自動保存完整分鏡表與 Prompt 製作檔；若需從本機長片直接裁剪精華，請切換至上方分頁 2。"
                )
            else:
                self.output_browser.setPlainText(
                    "貼心說明：\n"
                    "• 目前尚未啟用線上影片生成 API（請於「系統設定 → 進階／資訊人員連線設定」確認連線金鑰與影片模型名稱）。\n"
                    "• 離線模式下按下按鈕將匯出完整分鏡腳本與 Prompt 製作包。"
                )

    def on_config_changed(self) -> None:
        self._refresh_video_mode_ui()

    def _apply_table_widths(self, font_pt: int) -> None:
        scale = max(1.0, font_pt / 11.0)
        widths = [50, 54, 210, 210, 230, 145]
        for idx, w in enumerate(widths):
            self.table.setColumnWidth(idx, int(w * scale))
        self.table.resizeRowsToContents()

    def on_font_changed(self, font_pt: int) -> None:
        self._apply_table_widths(font_pt)

    def reset_layout(self) -> None:
        self.splitter.setSizes([315, 560, 265])

    def on_load_sample_data(self) -> None:
        sample_cfg = get_test_data_dir() / "module6_video" / "video_params.json"
        brief_file = get_test_data_dir() / "module6_video" / "product_brief.txt"
        if not sample_cfg.exists():
            show_friendly_error(self, "找不到示範影片腳本參數", "請先執行示範測試資料生成。")
            return
        params = json.loads(sample_cfg.read_text(encoding="utf-8"))
        self.topic_edit.setText(params.get("topic", ""))
        self.topic_edit.setCursorPosition(0)
        self.audience_edit.setText(params.get("audience", ""))
        self.audience_edit.setCursorPosition(0)
        self.duration_spin.setValue(int(params.get("total_duration", 30)))
        if brief_file.exists():
            self.brief_edit.setPlainText(brief_file.read_text(encoding="utf-8"))
        self.status_message.emit("已載入示範產品簡介與影片分鏡參數。")

    def on_run_action(self) -> None:
        if self.mode_tabs.currentIndex() == 1:
            self._on_detect_highlights()
            return
        topic = self.topic_edit.text().strip()
        if not topic:
            show_friendly_error(self, "請輸入影片主題", "請先在左側填寫影片主題。")
            return
        self.run_in_background(
            self.service.generate_storyboard,
            topic,
            self.audience_edit.text().strip() or "企業客戶",
            total_duration=self.duration_spin.value(),
            style=self.style_combo.currentText(),
            brief=self.brief_edit.toPlainText(),
            on_success=self._on_storyboard_ready,
            on_error=lambda err: show_friendly_error(self, "分鏡生成失敗", err),
        )

    def _on_storyboard_ready(self, scenes: List[StoryboardScene]) -> None:
        # Clear any previous web-material attachment so manual storyboards never inherit stale video/keyframes
        self._current_media_pkg = None
        self.btn_cut_source.setVisible(False)
        self.scenes = scenes
        self._render_table()
        total_s = sum(s.duration_sec for s in scenes)
        self.status_message.emit(f"已產生 {len(scenes)} 個分鏡鏡頭（總片長 {total_s} 秒）。")
        self.emit_count_summary(f"分鏡鏡頭：{len(scenes)} 幕（{total_s} 秒）")

    def start_web_material_pipeline(self, records: List[Dict[str, Any]], keywords: List[str]) -> None:
        """Triggered from KeywordReportView: download original video/article -> AI watch -> generate storyboard."""
        self.mode_tabs.setCurrentIndex(0)
        titles = "、".join(str(r.get("title") or "未命名")[:24] for r in records[:3])
        self.output_browser.setHtml(
            "<b>正在執行：網路素材下載 → AI 觀影與文章整理 → 生成分鏡腳本</b><br/><br/>"
            f"選取素材（共 {len(records)} 筆）：{html.escape(titles)}<br/>"
            "步驟 1：下載原片（含字幕）或抓取原文章全文…<br/>"
            "步驟 2：擷取原片關鍵影格，調用多模態 AI 觀看影片並結合公司業務整理…<br/>"
            "步驟 3：自動生成結構化分鏡腳本並準備短片生成…"
        )
        self.status_message.emit("開始下載網路素材並調用 AI 觀影整理分鏡…")
        self.run_in_background(
            self.service.prepare_video_from_web_materials,
            records,
            business_keywords=keywords or None,
            total_duration=self.duration_spin.value(),
            style=self.style_combo.currentText(),
            on_success=self._on_web_material_ready,
            on_error=lambda err: show_friendly_error(self, "素材下載與 AI 觀影分鏡失敗", err),
        )

    def _on_web_material_ready(self, pkg: MediaToVideoPackage) -> None:
        self._current_media_pkg = pkg
        self.topic_edit.setText(pkg.suggested_topic)
        self.topic_edit.setCursorPosition(0)
        self.audience_edit.setText(pkg.target_audience)
        self.audience_edit.setCursorPosition(0)
        self.duration_spin.setValue(max(12, min(180, int(pkg.suggested_duration or 30))))

        brief_lines = [
            f"【AI 觀影／閱讀整理】\n{pkg.ai_watch_summary}",
            f"\n【公司業務切入點】\n{pkg.business_angle}",
        ]
        if pkg.visual_observations:
            brief_lines.append("\n【原片關鍵畫面觀察】\n" + "\n".join(f"• {o}" for o in pkg.visual_observations[:6]))
        self.brief_edit.setPlainText("\n".join(brief_lines).strip())

        self.scenes = pkg.scenes
        self.btn_cut_source.setVisible(bool(pkg.primary_video_path and Path(pkg.primary_video_path).exists()))
        self._render_table()

        # Sync Tab 2 automatically whenever a source video was downloaded
        if pkg.primary_video_path:
            self.clip_video_edit.setText(pkg.primary_video_path)
            if pkg.primary_subtitle_path:
                self.clip_sub_edit.setText(pkg.primary_subtitle_path)
            if pkg.highlights:
                self.clips = pkg.highlights
                self.btn_render_reel.setEnabled(True)
                self._render_clip_table()

        # Render rich HTML watch & download summary with resolved real URLs, original PDF/video files, and thumbnails
        mat_rows = []
        for idx, m in enumerate(pkg.materials, start=1):
            badge = "原片" if m.material_type == "video" else ("原始文件" if m.material_type == "document" else "原文章")
            saved_items = []
            if m.video_path:
                saved_items.append(f"原片：{m.video_path}")
            if m.original_file_path and m.original_file_path != m.video_path:
                saved_items.append(f"原始檔：{m.original_file_path}")
            if m.attachment_paths:
                saved_items.append(f"附件：{', '.join(Path(a).name for a in m.attachment_paths)}")
            if m.article_path:
                saved_items.append(f"全文筆記：{m.article_path}")
            real_u = m.resolved_url or m.url
            mat_rows.append(
                f"<li><b>[{badge}] {html.escape(m.title)}</b><br/>"
                f"<span style='color:#475569;'>狀態：{html.escape(m.download_status)}</span><br/>"
                f"<span style='color:#2563eb;font-size:11px;'>真實來源：{html.escape(real_u)}</span><br/>"
                f"<span style='color:#64748B;font-size:11px;'>{' ｜ '.join(html.escape(x) for x in saved_items)}</span></li>"
            )

        kf_html = ""
        if pkg.keyframe_paths:
            imgs = "".join(
                f'<img src="{Path(p).as_uri()}" width="105" style="margin:3px;border:1px solid #cbd5e1;border-radius:4px;"/>'
                for p in pkg.keyframe_paths[:6]
                if Path(p).exists()
            )
            if imgs:
                kf_html = f"<div style='margin:8px 0;'><b>AI 觀看之原片關鍵影格（{len(pkg.keyframe_paths)} 張）：</b><br/>{imgs}</div>"

        obs_html = ""
        if pkg.visual_observations:
            obs_li = "".join(f"<li>{html.escape(o)}</li>" for o in pkg.visual_observations[:6])
            obs_html = f"<b>原片畫面觀察：</b><ul>{obs_li}</ul>"

        warn_html = ""
        if pkg.warnings:
            w_li = "".join(f"<li>{html.escape(w)}</li>" for w in pkg.warnings[:4])
            warn_html = f"<div style='color:#b45309;'><b>提醒：</b><ul>{w_li}</ul></div>"

        model_name = self.service.video_adapter.config.video_model_name or "影片生成模型"
        mode_hint = (
            f"已下載原片並完成 AI 觀影整理！分鏡表已自動將原片精彩片段標記為「原片剪輯」、其餘鏡頭標記為「AI 模型生成」——點擊「2. 調用 AI 模型生成影片」（{model_name}）將自動把原片精華剪進最終 AI 短片並無縫拼接！"
            if pkg.primary_video_path
            else f"已下載真實原始資料並完成分鏡腳本！請確認或微調分鏡後，點擊左側「2. 調用 AI 模型生成影片」（模型：{model_name}）調用 API 生成真實 AI 影片。"
        )
        self.output_browser.setHtml(
            f"<h4 style='margin:0 0 6px 0;color:#1d4ed8;'>AI 觀影整理與分鏡已完成（{len(pkg.scenes)} 幕）</h4>"
            f"<p style='background:#ecfdf5;padding:8px;border-radius:6px;color:#065f46;'>{html.escape(mode_hint)}</p>"
            f"<b>已下載素材：</b><ul>{''.join(mat_rows)}</ul>"
            f"{kf_html}"
            f"<b>AI 重點整理：</b><p>{html.escape(pkg.ai_watch_summary)}</p>"
            f"<b>公司業務切入點：</b><p>{html.escape(pkg.business_angle)}</p>"
            f"{obs_html}"
            f"{warn_html}"
        )
        total_s = sum(s.duration_sec for s in pkg.scenes)
        self.status_message.emit(f"已完成下載、AI 觀影整理與 {len(pkg.scenes)} 幕分鏡，可立即調用 AI 模型生成影片！")
        self.emit_count_summary(f"AI 觀影分鏡：{len(pkg.scenes)} 幕（{total_s} 秒）")

    def _on_cut_downloaded_source(self) -> None:
        if not self._current_media_pkg or not self._current_media_pkg.primary_video_path:
            show_friendly_error(self, "尚無已下載原片", "目前素材未包含下載的原始影片，請點擊「2. 調用 AI 模型生成影片」。")
            return
        topic = self.topic_edit.text().strip() or "原片精華短片"
        aspect = str(self.short_aspect_combo.currentData() or "9:16")
        active_clips = self.clips or self._current_media_pkg.highlights
        self.run_in_background(
            self.service.cut_downloaded_source_video,
            topic,
            self.scenes,
            source_video_path=self._current_media_pkg.primary_video_path,
            aspect_mode=aspect,
            clips=active_clips,
            on_success=self._on_short_rendered,
            on_error=lambda err: show_friendly_error(self, "原片剪輯失敗", err),
        )

    def _on_short_rendered(self, res: HighlightReelResult) -> None:
        self.status_message.emit(res.message)
        if not res.output_video_path and not res.report_md_path:
            show_friendly_error(self, "原片剪輯失敗", res.message)
            return
        primary = Path(res.output_video_path) if res.output_video_path else Path(res.report_md_path)
        self._last_output_path = primary
        show_export_success_dialog(
            self,
            "原片精華剪輯完成" if res.success else "已匯出剪輯時間軸清單",
            f"{res.message}\n\n短片檔案：{res.output_video_path or '（未成片）'}\n剪輯清單：{res.report_md_path}",
            primary_file=primary,
            preview_file=res.report_md_path if res.output_video_path else None,
        )

    def _render_table(self) -> None:
        self._updating_table = True
        self.table.setRowCount(len(self.scenes))
        for r, s in enumerate(self.scenes):
            shot_item = QTableWidgetItem(str(s.shot_no))
            shot_item.setFlags(shot_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(r, 0, shot_item)
            self.table.setItem(r, 1, QTableWidgetItem(str(s.duration_sec)))
            self.table.setItem(r, 2, QTableWidgetItem(s.visual))
            self.table.setItem(r, 3, QTableWidgetItem(s.voiceover))
            self.table.setItem(r, 4, QTableWidgetItem(s.prompt))
            if s.shot_source == "original_clip" and s.source_start_sec is not None and s.source_end_sec is not None:
                src_label = f"原片剪輯 ({s.source_start_sec:.1f}s~{s.source_end_sec:.1f}s)"
            else:
                src_label = "AI 模型生成"
            src_item = QTableWidgetItem(src_label)
            src_item.setFlags(src_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.table.setItem(r, 5, src_item)
        self._updating_table = False
        self.table.resizeRowsToContents()

    def _on_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        r = item.row()
        if not (0 <= r < len(self.scenes)):
            return
        c = item.column()
        txt = item.text().strip()
        if c == 1:
            try:
                val = max(1, int(txt))
                self.scenes[r].duration_sec = val
                if str(val) != txt:
                    self._updating_table = True
                    item.setText(str(val))
                    self._updating_table = False
                total_s = sum(s.duration_sec for s in self.scenes)
                self.emit_count_summary(f"分鏡鏡頭：{len(self.scenes)} 幕（{total_s} 秒）")
            except ValueError:
                self._updating_table = True
                item.setText(str(self.scenes[r].duration_sec))
                self._updating_table = False
                self.status_message.emit("秒數欄位請輸入正整數，已自動還原原數值。")
        elif c == 2:
            self.scenes[r].visual = txt
        elif c == 3:
            self.scenes[r].voiceover = txt
        elif c == 4:
            self.scenes[r].prompt = txt

    def _on_add_scene(self) -> None:
        self.scenes.append(
            StoryboardScene(
                shot_no=len(self.scenes) + 1,
                duration_sec=5,
                visual="新增畫面描述",
                voiceover="新增旁白內容",
                prompt="Clean corporate product shot, 4k",
            )
        )
        self._render_table()

    def _on_del_scene(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            if 0 <= r < len(self.scenes):
                self.scenes.pop(r)
        for idx, s in enumerate(self.scenes, start=1):
            s.shot_no = idx
        self._render_table()

    def on_export_action(self) -> None:
        if self.mode_tabs.currentIndex() == 1:
            self._on_render_highlight_reel()
            return
        if not self.scenes:
            show_friendly_error(self, "尚無分鏡腳本", "請先點擊「1. 自動產生每幕腳本」。")
            return
        meta = {
            "topic": self.topic_edit.text().strip() or "未命名影片",
            "audience": self.audience_edit.text().strip(),
            "style": self.style_combo.currentText(),
        }
        aspect = str(self.short_aspect_combo.currentData() or "9:16")
        resolution = str(self.resolution_combo.currentData() or "480p")
        gen_mode = str(self.gen_mode_combo.currentData() or "single")
        kfs = list(self._current_media_pkg.keyframe_paths) if self._current_media_pkg else []
        src_vid = self._current_media_pkg.primary_video_path if self._current_media_pkg else ""
        self.run_in_background(
            self.service.generate_or_export_video,
            meta,
            self.scenes,
            output_dir=get_exports_dir("video_clips"),
            aspect_ratio=aspect,
            generation_mode=gen_mode,
            keyframe_paths=kfs,
            source_video_path=src_vid,
            resolution=resolution,
            on_success=self._on_video_done,
            on_error=lambda err: show_friendly_error(self, "AI 影片生成失敗", err),
        )

    def _on_video_done(self, res: VideoJobResult) -> None:
        primary = Path(res.output_video_path) if res.output_video_path else (Path(res.pack_md_path) if res.pack_md_path else None)
        self._last_output_path = primary
        self.output_browser.setPlainText(
            f"執行模式：{res.mode}\n"
            f"狀態：{res.status}\n"
            f"模型：{self.service.video_adapter.config.video_model_name}\n"
            f"訊息：{res.message}\n"
            f"任務編號：{res.job_id or '（無）'}\n"
            f"影片網址：{res.video_url or '（無）'}\n"
            f"本機 AI 短片：{res.output_video_path or '（未下載成片）'}\n"
            f"Markdown 分鏡表：{res.pack_md_path}\n"
            f"JSON Prompt 包：{res.pack_json_path}"
        )
        self.status_message.emit(res.message)
        if res.output_video_path and Path(res.output_video_path).exists():
            show_export_success_dialog(
                self,
                "AI 影片生成完成",
                f"{res.message}\n\n本機 MP4：{res.output_video_path}\n分鏡腳本：{res.pack_md_path}",
                primary_file=res.output_video_path,
                preview_file=res.pack_md_path or None,
            )
        elif res.status == "error_degraded":
            show_friendly_error(
                self,
                "AI 影片生成失敗",
                res.message,
                f"已為您保留完整分鏡與 Prompt 製作包：{res.pack_md_path}\n請檢查系統設定中的 API 網址、金鑰餘額與影片模型名稱是否支援影片生成路由。",
            )
        else:
            QMessageBox.information(self, "影片任務／製作包已完成", res.message)

    # ---- Tab 2: FFmpeg Highlight Auto-Clipper Handlers ----
    def _on_pick_clip_video(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "選取原始長影片", "", "影片檔案 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v);;所有檔案 (*.*)"
        )
        if p:
            self.clip_video_edit.setText(p)
            self.clip_video_edit.setCursorPosition(0)

    def _on_pick_clip_sub(self) -> None:
        p, _ = QFileDialog.getOpenFileName(
            self, "選取字幕檔案", "", "字幕檔案 (*.srt *.vtt);;所有檔案 (*.*)"
        )
        if p:
            self.clip_sub_edit.setText(p)
            self.clip_sub_edit.setCursorPosition(0)

    def _on_fetch_online_video(self) -> None:
        url = self.clip_url_edit.text().strip()
        if not url:
            show_friendly_error(self, "請輸入影片網址", "請先貼上公開影片連結。")
            return
        self.run_in_background(
            self.service.fetch_online_video,
            url,
            pass_callbacks=False,
            on_success=self._on_fetch_done,
            on_error=lambda err: show_friendly_error(self, "下載影片失敗", err),
        )

    def _on_fetch_done(self, res) -> None:
        ok, msg, vid_p, sub_p = res
        if not ok:
            show_friendly_error(self, "無法自動下載網路影片", msg)
            return
        if vid_p:
            self.clip_video_edit.setText(str(vid_p))
        if sub_p:
            self.clip_sub_edit.setText(str(sub_p))
        self.status_message.emit(msg)

    def _on_detect_highlights(self) -> None:
        vp = self.clip_video_edit.text().strip()
        if not vp or not Path(vp).exists():
            show_friendly_error(self, "請先選擇影片檔案", "找不到指定的本地影片，請點擊「選擇影片…」。")
            return
        kws = [k.strip() for k in self.clip_kw_edit.text().replace("，", ",").split(",") if k.strip()]
        sp = self.clip_sub_edit.text().strip() or None
        self.run_in_background(
            self.service.analyze_video_highlights,
            vp,
            business_keywords=kws,
            subtitle_path=sp,
            max_clips=self.clip_max_spin.value(),
            on_success=self._on_highlights_ready,
            on_error=lambda err: show_friendly_error(self, "偵測精華片段失敗", err),
        )

    def _on_highlights_ready(self, clips: List[VideoHighlightClip]) -> None:
        self.clips = clips
        self.btn_render_reel.setEnabled(bool(clips))
        self._render_clip_table()
        total_s = sum(c.duration_sec for c in clips if c.selected)
        self.status_message.emit(f"已挑選出 {len(clips)} 段業務精華（預估總長 {total_s:.1f} 秒）。")
        self.emit_count_summary(f"精華片段：{len(clips)} 段（{total_s:.1f} 秒）")

    def _render_clip_table(self) -> None:
        self._updating_clips = True
        self.clip_table.setRowCount(len(self.clips))
        for r, c in enumerate(self.clips):
            chk = QTableWidgetItem()
            chk.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            chk.setCheckState(Qt.CheckState.Checked if c.selected else Qt.CheckState.Unchecked)
            self.clip_table.setItem(r, 0, chk)

            no_item = QTableWidgetItem(str(c.clip_no))
            no_item.setFlags(no_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.clip_table.setItem(r, 1, no_item)

            self.clip_table.setItem(r, 2, QTableWidgetItem(f"{c.start_sec:.1f}"))
            self.clip_table.setItem(r, 3, QTableWidgetItem(f"{c.end_sec:.1f}"))

            sc_item = QTableWidgetItem(f"{c.relevance_score}分")
            sc_item.setFlags(sc_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.clip_table.setItem(r, 4, sc_item)

            self.clip_table.setItem(r, 5, QTableWidgetItem(c.title))
            rs_item = QTableWidgetItem(c.reason)
            rs_item.setFlags(rs_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.clip_table.setItem(r, 6, rs_item)
        self._updating_clips = False
        self.clip_table.resizeRowsToContents()

    def _on_clip_cell_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_clips:
            return
        r = item.row()
        if not (0 <= r < len(self.clips)):
            return
        col = item.column()
        c = self.clips[r]
        if col == 0:
            c.selected = item.checkState() == Qt.CheckState.Checked
        elif col == 2:
            try:
                val = float(item.text().strip())
                if not math.isfinite(val):
                    raise ValueError("non-finite")
                c.start_sec = max(0.0, val)
                self._updating_clips = True
                item.setText(f"{c.start_sec:.1f}")
                if c.end_sec <= c.start_sec:
                    c.end_sec = round(c.start_sec + 0.5, 2)
                    end_item = self.clip_table.item(r, 3)
                    if end_item is not None:
                        end_item.setText(f"{c.end_sec:.1f}")
                self._updating_clips = False
            except ValueError:
                self._updating_clips = True
                item.setText(f"{c.start_sec:.1f}")
                self._updating_clips = False
        elif col == 3:
            try:
                val = float(item.text().strip())
                if not math.isfinite(val):
                    raise ValueError("non-finite")
                c.end_sec = max(round(c.start_sec + 0.5, 2), val)
                self._updating_clips = True
                item.setText(f"{c.end_sec:.1f}")
                self._updating_clips = False
            except ValueError:
                self._updating_clips = True
                item.setText(f"{c.end_sec:.1f}")
                self._updating_clips = False
        elif col == 5:
            c.title = item.text().strip() or c.title

    def _on_render_highlight_reel(self) -> None:
        vp = self.clip_video_edit.text().strip()
        if not vp or not Path(vp).exists():
            show_friendly_error(self, "找不到原始影片", "請先選擇有效的本地影片檔。")
            return
        if not self.clips:
            show_friendly_error(self, "尚無剪輯片段", "請先點擊「1. AI 偵測業務精華片段」。")
            return
        title = Path(vp).stem + "_業務精華"
        aspect = str(self.clip_aspect_combo.currentData() or "original")
        self.run_in_background(
            self.service.cut_highlight_short_video,
            vp,
            self.clips,
            aspect_mode=aspect,
            project_title=title,
            on_success=self._on_reel_done,
            on_error=lambda err: show_friendly_error(self, "短片剪輯失敗", err),
        )

    def _on_reel_done(self, res: HighlightReelResult) -> None:
        self.status_message.emit(res.message)
        if not res.output_video_path and not res.report_md_path:
            show_friendly_error(self, "短片剪輯失敗", res.message)
            return
        primary = Path(res.output_video_path) if res.output_video_path else Path(res.report_md_path)
        self._last_output_path = primary
        show_export_success_dialog(
            self,
            "業務精華短片剪輯完成" if res.success else "已匯出剪輯時間軸清單",
            f"{res.message}\n\n短片檔案：{res.output_video_path or '（未成片）'}\n剪輯清單：{res.report_md_path}",
            primary_file=primary,
            preview_file=res.report_md_path if res.output_video_path else None,
        )
