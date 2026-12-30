"""Native tabbed settings dialog separating General Company Settings from Advanced IT AI Settings."""

from __future__ import annotations

import atexit
import os
import warnings

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.autostart import is_autostart_enabled, set_autostart_enabled
from core.config import ALL_TOGGLEABLE_MODULES, AppConfig, INDUSTRY_PROFILES
from core.llm_adapter import LLMAdapter, PRESET_MODEL_CATALOG, categorize_model_ids
from core.mqtt_sync import check_bind_code_availability, generate_unique_bind_code, normalize_bind_code
from ui.workers import TaskWorker

# Keep detached slow probe threads alive until their finished signal fires
# so closing/cancelling SettingsDialog never destroys a running QThread (SIGABRT).
_ORPHAN_PROBE_WORKERS: list[TaskWorker] = []


def wait_for_orphan_probe_workers(timeout_ms: int = 5000) -> None:
    """Cancel and wait for all detached SettingsDialog probe threads before app/process exit."""
    for w in list(_ORPHAN_PROBE_WORKERS):
        try:
            if w.isRunning():
                w.request_cancel()
                w.wait(timeout_ms)
        except RuntimeError:
            pass
        if w in _ORPHAN_PROBE_WORKERS:
            _ORPHAN_PROBE_WORKERS.remove(w)


atexit.register(wait_for_orphan_probe_workers)


class SettingsDialog(QDialog):
    """Two-tab settings dialog: General Office Settings (default) and Advanced IT Connection Settings."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("系統與公司設定")
        self._config = config
        self._probe_worker: TaskWorker | None = None
        self._closing = False
        self._fetched_catalog: dict[str, list[str]] = {}
        self.resize(620, 540)
        self.setMaximumHeight(720)

        layout = QVBoxLayout(self)
        tabs = QTabWidget()

        def _wrap_scroll(inner: QWidget) -> QScrollArea:
            sa = QScrollArea()
            sa.setWidgetResizable(True)
            sa.setFrameShape(QFrame.Shape.NoFrame)
            sa.setWidget(inner)
            return sa

        # ---- Tab 1: General Company Settings (Friendly for non-tech office users) ----
        general_tab = QWidget()
        gen_lay = QVBoxLayout(general_tab)

        comp_group = QGroupBox("報價單與日常辦公預設")
        comp_form = QFormLayout(comp_group)

        self.company_edit = QLineEdit(config.company_name)
        self.currency_combo = QComboBox()
        for label, code in [
            ("港幣 (HKD)", "HKD"),
            ("新台幣 (TWD)", "TWD"),
            ("澳門幣 (MOP)", "MOP"),
            ("人民幣 (CNY)", "CNY"),
            ("美金 (USD)", "USD"),
        ]:
            self.currency_combo.addItem(label, code)
        c_idx = self.currency_combo.findData(config.default_currency)
        self.currency_combo.setCurrentIndex(c_idx if c_idx >= 0 else 0)

        self.tax_spin = QDoubleSpinBox()
        self.tax_spin.setRange(0.0, 30.0)
        self.tax_spin.setSingleStep(0.5)
        self.tax_spin.setDecimals(1)
        self.tax_spin.setSuffix(" %")
        self.tax_spin.setValue(round(config.default_tax_rate * 100.0, 2))

        self.web_search_check = QCheckBox("預設允許「搜尋報表」聯網搜尋外網")
        self.web_search_check.setChecked(config.enable_web_search)

        self.tray_check = QCheckBox("關閉視窗時縮到右下角背景常駐（確保每日標書定時巡查與手機打卡不中斷）")
        self.tray_check.setChecked(config.minimize_to_tray)

        self.autostart_check = QCheckBox("Windows 開機時自動在背景靜默啟動 AIWORK（免系統管理員權限）")
        self.autostart_check.setChecked(config.auto_start_on_boot or is_autostart_enabled())

        self.bind_code_edit = QLineEdit(config.company_bind_code)
        self.bind_code_edit.setPlaceholderText("例如：CLEAN88 或 ENG2026（不可與其他公司重複）")
        self._initial_bind_code = normalize_bind_code(config.company_bind_code)
        self._verified_available_code = ""
        self._pending_save_after_check = False
        self.bind_code_edit.textChanged.connect(self._on_bind_code_edited)

        self.btn_check_bind_code = QPushButton("檢查重複")
        self.btn_check_bind_code.clicked.connect(lambda _checked=False: self._on_check_bind_code(save_after=False))
        self.btn_gen_bind_code = QPushButton("隨機產生")
        self.btn_gen_bind_code.clicked.connect(self._on_generate_bind_code)

        bind_row = QHBoxLayout()
        bind_row.setContentsMargins(0, 0, 0, 0)
        bind_row.setSpacing(6)
        bind_row.addWidget(self.bind_code_edit, 1)
        bind_row.addWidget(self.btn_check_bind_code)
        bind_row.addWidget(self.btn_gen_bind_code)

        self.bind_code_status_lbl = QLabel("")
        self.bind_code_status_lbl.setWordWrap(True)
        self.bind_code_status_lbl.setStyleSheet("color: #64748B; font-size: 9pt;")
        self.bind_code_status_lbl.setVisible(False)

        bind_wrap = QWidget()
        bind_wrap_lay = QVBoxLayout(bind_wrap)
        bind_wrap_lay.setContentsMargins(0, 0, 0, 0)
        bind_wrap_lay.setSpacing(4)
        bind_wrap_lay.addLayout(bind_row)
        bind_wrap_lay.addWidget(self.bind_code_status_lbl)

        comp_form.addRow("公司抬頭名稱：", self.company_edit)
        comp_form.addRow("手機端公司綁定碼：", bind_wrap)
        comp_form.addRow("報價單預設幣別：", self.currency_combo)
        comp_form.addRow("報價單預設稅率：", self.tax_spin)
        comp_form.addRow("外網搜尋權限：", self.web_search_check)
        comp_form.addRow("背景常駐：", self.tray_check)
        comp_form.addRow("開機自啟動：", self.autostart_check)
        gen_lay.addWidget(comp_group)

        # Industry template & module visibility controls
        tpl_group = QGroupBox("行業功能模版（快速隱藏不需要的模組）")
        tpl_lay = QVBoxLayout(tpl_group)
        p_row = QHBoxLayout()
        p_row.addWidget(QLabel("套用行業模版："))
        self.profile_combo = QComboBox()
        for key, (label, _mods) in INDUSTRY_PROFILES.items():
            self.profile_combo.addItem(label, key)
        p_idx = self.profile_combo.findData(config.industry_profile)
        self.profile_combo.setCurrentIndex(p_idx if p_idx >= 0 else 0)
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        p_row.addWidget(self.profile_combo, 1)
        tpl_lay.addLayout(p_row)

        mod_grid = QHBoxLayout()
        col_left = QVBoxLayout()
        col_right = QVBoxLayout()
        self.module_checks: dict[str, QCheckBox] = {}
        active_keys = config.get_enabled_module_keys()
        for idx_m, (m_key, m_label) in enumerate(ALL_TOGGLEABLE_MODULES):
            cb = QCheckBox(m_label)
            cb.setChecked(m_key in active_keys)
            cb.toggled.connect(self._on_module_check_toggled)
            self.module_checks[m_key] = cb
            (col_left if idx_m % 2 == 0 else col_right).addWidget(cb)
        mod_grid.addLayout(col_left, 1)
        mod_grid.addLayout(col_right, 1)
        tpl_lay.addLayout(mod_grid)
        gen_lay.addWidget(tpl_group)

        tip_lbl = QLabel(
            "說明：\n"
            "• 一般日常行政與報價操作，只需要修改本頁設定即可。\n"
            "• 如需調整畫面文字大小，請直接點擊主視窗上方工具列的「字體放大 A+」或「字體縮小 A-」。\n"
            "• AI 連線金鑰與模型參數已收納於「進階／資訊人員連線設定」分頁，平常無需更動。"
        )
        tip_lbl.setWordWrap(True)
        tip_lbl.setObjectName("StepGuideLabel")
        gen_lay.addWidget(tip_lbl)
        gen_lay.addStretch()
        tabs.addTab(_wrap_scroll(general_tab), "一般公司設定（常用）")

        # ---- Tab 2: Advanced IT AI Connection Settings ----
        it_tab = QWidget()
        it_lay = QVBoxLayout(it_tab)

        it_warn = QLabel("提醒：本頁供資訊人員設定 AI 模型連線；儲存時所有 API 金鑰與權杖將自動以 Windows DPAPI 系統級加密存入 .env，不會以明文保存。")
        it_warn.setObjectName("WarningBanner")
        it_warn.setWordWrap(True)
        it_lay.addWidget(it_warn)

        llm_group = QGroupBox("主模型連線（文字／視覺多模態）")
        llm_form = QFormLayout(llm_group)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("自動偵測（有金鑰即連線）", "auto")
        self.mode_combo.addItem("強制線上 AI 連線", "live")
        self.mode_combo.addItem("離線試用模式（不連網）", "mock")
        idx = self.mode_combo.findData(config.ai_mode)
        self.mode_combo.setCurrentIndex(idx if idx >= 0 else 0)

        self.base_url_edit = QLineEdit(config.llm_base_url or "https://router.gpufree.cn/v1")
        self.base_url_edit.setPlaceholderText("公司預設：https://router.gpufree.cn/v1")
        self.api_key_edit = QLineEdit(config.llm_api_key)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)

        def _make_model_combo(current_val: str, placeholder: str = "") -> QComboBox:
            cb = QComboBox()
            cb.setEditable(True)
            cb.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            cb.setMinimumContentsLength(22)
            cb.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            if cb.lineEdit() is not None and placeholder:
                cb.lineEdit().setPlaceholderText(placeholder)
            cb.setCurrentText(current_val)
            return cb

        self.model_combo = _make_model_combo(config.llm_model_name, "選擇或輸入文字對話模型")
        self.vision_model_combo = _make_model_combo(config.llm_vision_model, "選擇或輸入視覺／多模態模型")

        llm_form.addRow("運行模式：", self.mode_combo)
        llm_form.addRow("服務網址：", self.base_url_edit)
        llm_form.addRow("連線金鑰：", self.api_key_edit)
        llm_form.addRow("文字模型：", self.model_combo)
        llm_form.addRow("視覺模型：", self.vision_model_combo)
        it_lay.addWidget(llm_group)

        extra_group = QGroupBox("進階選配服務（留空自動使用內建功能或沿用主金鑰）")
        extra_form = QFormLayout(extra_group)
        self.emb_model_combo = _make_model_combo(config.embedding_model_name, "留空自動使用內建全文檢索")
        self.video_url_edit = QLineEdit(config.video_api_base_url)
        self.video_url_edit.setPlaceholderText("留空自動沿用上方主模型服務網址")
        self.video_key_edit = QLineEdit(config.video_api_key)
        self.video_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.video_key_edit.setPlaceholderText("留空自動沿用上方主模型連線金鑰")
        self.video_model_combo = _make_model_combo(config.video_model_name, "選擇或輸入 AI 影片生成模型")

        extra_form.addRow("向量檢索模型：", self.emb_model_combo)
        extra_form.addRow("影片服務網址：", self.video_url_edit)
        extra_form.addRow("影片服務金鑰：", self.video_key_edit)
        extra_form.addRow("影片生成模型：", self.video_model_combo)
        it_lay.addWidget(extra_group)

        upd_group = QGroupBox("遠端更新設定（GitHub Releases）")
        upd_form = QFormLayout(upd_group)
        self.update_repo_edit = QLineEdit(config.update_repo)
        self.update_repo_edit.setPlaceholderText("例如：Gintokiollos/AIWORK")
        self.update_token_edit = QLineEdit(config.update_github_token)
        self.update_token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.update_token_edit.setPlaceholderText("公開倉庫留空即可；私有倉庫請填唯讀 Token（Contents: Read-only）")
        upd_form.addRow("更新來源倉庫：", self.update_repo_edit)
        upd_form.addRow("私有倉庫權杖：", self.update_token_edit)
        it_lay.addWidget(upd_group)

        # Populate initial categorized presets so dropdowns are immediately usable before clicking fetch
        self._populate_model_dropdowns(PRESET_MODEL_CATALOG, preserve_current=True)

        action_row = QHBoxLayout()
        self.fetch_models_btn = QPushButton("從 API 載入可用模型清單")
        self.fetch_models_btn.setProperty("teal", True)
        self.fetch_models_btn.setToolTip("向目前設定的 API 網關查詢該金鑰可用的全部模型，並自動分類填入文字／視覺／影片／向量下拉選單")
        self.fetch_models_btn.clicked.connect(self._on_fetch_models)
        self.test_btn = QPushButton("測試目前連線是否正常")
        self.test_btn.clicked.connect(self._on_test_connection)
        action_row.addWidget(self.fetch_models_btn, 1)
        action_row.addWidget(self.test_btn, 1)
        it_lay.addLayout(action_row)

        self.show_all_models_check = QCheckBox("下拉選單同時附加 API 全部模型（若自訂模型名稱未自動分類可勾選）")
        self.show_all_models_check.setChecked(False)
        self.show_all_models_check.toggled.connect(self._on_show_all_toggled)
        it_lay.addWidget(self.show_all_models_check)

        self.models_status_lbl = QLabel("提示：點擊「從 API 載入可用模型清單」即可依用途分類挑選該金鑰底下的模型，也可直接手動輸入。")
        self.models_status_lbl.setWordWrap(True)
        self.models_status_lbl.setObjectName("StepGuideLabel")
        it_lay.addWidget(self.models_status_lbl)

        tabs.addTab(_wrap_scroll(it_tab), "進階／資訊人員連線設定")

        layout.addWidget(tabs, 1)

        # Explicit Chinese Save / Cancel buttons
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("儲存設定")
        btn_save.setProperty("primary", True)
        btn_save.clicked.connect(self._on_save)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_save)
        layout.addLayout(btn_row)

    def _fill_single_combo(
        self,
        combo: QComboBox,
        items: list[str],
        allow_empty: bool = False,
        fallback_all: list[str] | None = None,
    ) -> None:
        current_txt = combo.currentText().strip()
        combo.blockSignals(True)
        combo.clear()
        added: set[str] = set()
        if allow_empty:
            combo.addItem("")
            added.add("")
        if current_txt and current_txt not in added:
            combo.addItem(current_txt)
            added.add(current_txt)
        for mid in items:
            m = mid.strip()
            if m and m not in added:
                combo.addItem(m)
                added.add(m)
        if fallback_all:
            extras = [m.strip() for m in fallback_all if m.strip() and m.strip() not in added]
            if extras:
                combo.insertSeparator(combo.count())
                for m in extras:
                    combo.addItem(m)
                    added.add(m)
        if current_txt:
            match_idx = combo.findText(current_txt)
            if match_idx >= 0:
                combo.setCurrentIndex(match_idx)
            else:
                combo.setCurrentText(current_txt)
        elif allow_empty:
            combo.setCurrentIndex(0)
        else:
            combo.setCurrentIndex(-1)
            combo.setEditText("")
        combo.blockSignals(False)

    def _populate_model_dropdowns(self, catalog: dict[str, list[str]], preserve_current: bool = True) -> None:
        show_all = getattr(self, "show_all_models_check", None)
        include_all = bool(show_all and show_all.isChecked())
        if include_all:
            raw_all = catalog.get("all")
            if not raw_all:
                raw_all = []
                for k in ("text", "vision", "video", "embedding"):
                    raw_all.extend(catalog.get(k, []))
            all_models: list[str] | None = list(dict.fromkeys(raw_all))
        else:
            all_models = None

        # If a fetched bucket is empty (e.g. provider uses unusual names), gracefully fall back to 'all'
        text_list = catalog.get("text") or catalog.get("all") or PRESET_MODEL_CATALOG["text"]
        vision_list = catalog.get("vision") or catalog.get("text") or catalog.get("all") or PRESET_MODEL_CATALOG["vision"]
        video_list = catalog.get("video") or PRESET_MODEL_CATALOG["video"]
        emb_list = catalog.get("embedding") or PRESET_MODEL_CATALOG["embedding"]

        self._fill_single_combo(self.model_combo, text_list, allow_empty=False, fallback_all=all_models)
        self._fill_single_combo(self.vision_model_combo, vision_list, allow_empty=False, fallback_all=all_models)
        self._fill_single_combo(self.video_model_combo, video_list, allow_empty=False, fallback_all=all_models)
        self._fill_single_combo(self.emb_model_combo, emb_list, allow_empty=True, fallback_all=all_models)

    def _on_show_all_toggled(self, _checked: bool) -> None:
        src = self._fetched_catalog if self._fetched_catalog else PRESET_MODEL_CATALOG
        self._populate_model_dropdowns(src, preserve_current=True)

    def _apply_to_config(self, cfg: AppConfig) -> None:
        cfg.ai_mode = str(self.mode_combo.currentData() or "auto").strip()
        cfg.llm_base_url = self.base_url_edit.text().strip()
        cfg.llm_api_key = self.api_key_edit.text().strip()
        cfg.llm_model_name = self.model_combo.currentText().strip()
        cfg.llm_vision_model = self.vision_model_combo.currentText().strip()
        cfg.embedding_model_name = self.emb_model_combo.currentText().strip()
        cfg.video_api_base_url = self.video_url_edit.text().strip()
        cfg.video_api_key = self.video_key_edit.text().strip()
        cfg.video_model_name = self.video_model_combo.currentText().strip()
        cfg.company_name = self.company_edit.text().strip() or "示範企業科技有限公司"
        cfg.default_currency = str(self.currency_combo.currentData() or "HKD")
        cfg.default_tax_rate = round(float(self.tax_spin.value()) / 100.0, 4)
        cfg.enable_web_search = self.web_search_check.isChecked()
        cfg.minimize_to_tray = self.tray_check.isChecked()
        cfg.auto_start_on_boot = self.autostart_check.isChecked()
        cfg.industry_profile = str(self.profile_combo.currentData() or "full")
        cfg.company_bind_code = normalize_bind_code(self.bind_code_edit.text())
        checked_mods = [k for k, cb in self.module_checks.items() if cb.isChecked()]
        if cfg.industry_profile == "custom" and not checked_mods:
            cfg.enabled_modules = "home"
        else:
            cfg.enabled_modules = ",".join(checked_mods)
        cfg.update_repo = self.update_repo_edit.text().strip() or cfg.update_repo
        cfg.update_github_token = self.update_token_edit.text().strip()

    def _on_profile_changed(self, _idx: int) -> None:
        key = str(self.profile_combo.currentData() or "full")
        if key == "custom":
            return
        _, preset_keys = INDUSTRY_PROFILES.get(key, INDUSTRY_PROFILES["full"])
        preset_set = set(preset_keys)
        for m_key, cb in self.module_checks.items():
            cb.blockSignals(True)
            cb.setChecked(m_key in preset_set)
            cb.blockSignals(False)

    def _on_module_check_toggled(self, _checked: bool) -> None:
        custom_idx = self.profile_combo.findData("custom")
        if custom_idx >= 0 and self.profile_combo.currentIndex() != custom_idx:
            self.profile_combo.blockSignals(True)
            self.profile_combo.setCurrentIndex(custom_idx)
            self.profile_combo.blockSignals(False)

    def _fetch_models_worker_fn(self, probe: AppConfig) -> tuple[bool, str, dict[str, list[str]]]:
        adapter = LLMAdapter(probe)
        ok, msg, cats = adapter.list_available_models()
        # If a separate video router/key is configured, fetch & merge its video models too
        vid_url = probe.video_api_base_url.strip()
        vid_key = probe.video_api_key.strip() or probe.llm_api_key.strip()
        if vid_url and vid_key and vid_url != probe.llm_base_url.strip():
            v_ok, _v_msg, v_cats = adapter.list_available_models(base_url=vid_url, api_key=vid_key)
            if v_ok and v_cats:
                merged_all = list(dict.fromkeys((cats.get("all", []) if ok else []) + v_cats.get("all", [])))
                cats = categorize_model_ids(merged_all)
                # Ensure all models from dedicated video endpoint also appear in video dropdown
                cats["video"] = sorted(
                    list(dict.fromkeys(cats.get("video", []) + (v_cats.get("video") or v_cats.get("all", [])))),
                    key=lambda s: s.lower(),
                )
                ok = True
                msg = (
                    f"已合併載入 {len(cats['all'])} 個模型（文字 {len(cats['text'])} ｜ "
                    f"視覺 {len(cats['vision'])} ｜ 影片 {len(cats['video'])} ｜ 向量 {len(cats['embedding'])}）"
                )
        return ok, msg, cats

    def _on_fetch_models(self) -> None:
        if self._probe_worker and self._probe_worker.isRunning():
            return
        probe = AppConfig()
        self._apply_to_config(probe)
        self.fetch_models_btn.setEnabled(False)
        self.test_btn.setEnabled(False)
        self.fetch_models_btn.setText("正在向 API 載入模型清單…")
        worker = TaskWorker(self._fetch_models_worker_fn, probe, pass_callbacks=False)
        self._probe_worker = worker
        worker.finished_ok.connect(self._on_models_fetched)
        worker.failed.connect(lambda err: self._on_models_fetched((False, err, {})))
        worker.start()

    def _on_models_fetched(self, result: tuple[bool, str, dict[str, list[str]]]) -> None:
        if self._closing:
            return
        self.fetch_models_btn.setEnabled(True)
        self.test_btn.setEnabled(True)
        self.fetch_models_btn.setText("從 API 載入可用模型清單")
        ok, msg, cats = result
        self.models_status_lbl.setText(msg)
        if ok and cats:
            self._fetched_catalog = cats
            self._populate_model_dropdowns(cats, preserve_current=True)
            QMessageBox.information(self, "模型清單載入完成", f"{msg}\n\n現在可直接從各分類下拉選單挑選模型。")
        else:
            QMessageBox.warning(self, "無法載入模型清單", f"{msg}\n\n您仍可從預設清單挑選或直接手動輸入模型名稱。")

    def _on_test_connection(self) -> None:
        if self._probe_worker and self._probe_worker.isRunning():
            return
        probe = AppConfig()
        self._apply_to_config(probe)
        self.test_btn.setEnabled(False)
        self.fetch_models_btn.setEnabled(False)
        self.test_btn.setText("正在測試連線，請稍候…")
        worker = TaskWorker(LLMAdapter(probe).test_connection, pass_callbacks=False)
        self._probe_worker = worker
        worker.finished_ok.connect(self._on_probe_done)
        worker.failed.connect(lambda err: self._on_probe_done((False, err)))
        worker.start()

    def _on_probe_done(self, result: tuple[bool, str]) -> None:
        if self._closing:
            return
        self.test_btn.setEnabled(True)
        self.fetch_models_btn.setEnabled(True)
        self.test_btn.setText("測試目前連線是否正常")
        ok, msg = result
        if ok:
            QMessageBox.information(self, "連線測試結果", msg)
        else:
            QMessageBox.warning(self, "連線測試失敗", f"{msg}\n\n可切換為「離線試用模式」離線使用。")

    def _cleanup_probe_worker(self, wait_ms: int = 800) -> None:
        self._closing = True
        worker = self._probe_worker
        self._probe_worker = None
        if worker is None:
            return
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for sig in (worker.finished_ok, worker.failed):
                try:
                    sig.disconnect()
                except (RuntimeError, TypeError):
                    pass
        if worker.isRunning():
            worker.request_cancel()
            worker.wait(wait_ms)
        if worker.isRunning():
            worker.setParent(None)
            _ORPHAN_PROBE_WORKERS.append(worker)
            worker.finished.connect(
                lambda w=worker: _ORPHAN_PROBE_WORKERS.remove(w) if w in _ORPHAN_PROBE_WORKERS else None
            )

    def done(self, r: int) -> None:
        self._cleanup_probe_worker()
        super().done(r)

    def closeEvent(self, event) -> None:
        self._cleanup_probe_worker()
        super().closeEvent(event)

    def _on_bind_code_edited(self, _txt: str) -> None:
        self._verified_available_code = ""
        self.bind_code_status_lbl.setVisible(False)

    def _on_generate_bind_code(self) -> None:
        self.bind_code_edit.setText(generate_unique_bind_code("CO"))
        self.bind_code_status_lbl.setText("已產生專屬隨機綁定碼，建議點「檢查重複」或直接儲存。")
        self.bind_code_status_lbl.setStyleSheet("color: #4D7C0F; font-size: 9pt;")
        self.bind_code_status_lbl.setVisible(True)

    def _on_check_bind_code(self, save_after: bool = False) -> None:
        if self._probe_worker and self._probe_worker.isRunning():
            self.bind_code_status_lbl.setText("連線測試或檢查正在進行中，請稍候完成後再操作。")
            self.bind_code_status_lbl.setStyleSheet("color: #D97706; font-size: 9pt; font-weight: 600;")
            self.bind_code_status_lbl.setVisible(True)
            return
        if save_after:
            self._pending_save_after_check = True
        code = normalize_bind_code(self.bind_code_edit.text())
        self.bind_code_edit.blockSignals(True)
        self.bind_code_edit.setText(code)
        self.bind_code_edit.blockSignals(False)
        probe = AppConfig()
        self._apply_to_config(probe)
        probe.company_instance_id = self._config.ensure_company_instance_id()
        self.btn_check_bind_code.setEnabled(False)
        self.btn_check_bind_code.setText("檢查中…")
        self.bind_code_status_lbl.setText(f"正在向雲端確認綁定碼「{code}」是否已被其他公司使用…")
        self.bind_code_status_lbl.setStyleSheet("color: #475569; font-size: 9pt;")
        self.bind_code_status_lbl.setVisible(True)
        worker = TaskWorker(check_bind_code_availability, code, probe, pass_callbacks=False)
        self._probe_worker = worker
        worker.finished_ok.connect(lambda res: self._on_bind_code_checked(code, res))
        worker.failed.connect(lambda err: self._on_bind_code_checked(code, (True, str(err), False)))
        worker.start()

    def _on_bind_code_checked(self, code: str, result: tuple[bool, str, bool], save_after: bool = False) -> None:
        if self._closing:
            return
        should_save = bool(save_after or self._pending_save_after_check)
        self._pending_save_after_check = False
        self.btn_check_bind_code.setEnabled(True)
        self.btn_check_bind_code.setText("檢查重複")
        available, msg, verified = result
        self.bind_code_status_lbl.setText(msg)
        self.bind_code_status_lbl.setStyleSheet(
            "color: #15803D; font-size: 9pt; font-weight: 600;"
            if available
            else "color: #DC2626; font-size: 9pt; font-weight: 600;"
        )
        self.bind_code_status_lbl.setVisible(True)
        if available and verified:
            self._verified_available_code = code
        if not available:
            QMessageBox.warning(self, "綁定碼已被其他公司佔用", msg)
            return
        if should_save:
            self._commit_save()

    def _commit_save(self) -> None:
        self._apply_to_config(self._config)
        self._config.save_to_env()
        set_autostart_enabled(self._config.auto_start_on_boot, minimized=True)
        self.accept()

    def _on_save(self) -> None:
        new_code = normalize_bind_code(self.bind_code_edit.text())
        need_online_check = (
            new_code != self._initial_bind_code
            and new_code != self._verified_available_code
            and str(self.mode_combo.currentData() or "auto").strip().lower() != "mock"
            and not os.environ.get("PYTEST_CURRENT_TEST")
        )
        if need_online_check:
            self._on_check_bind_code(save_after=True)
            return
        self._commit_save()
