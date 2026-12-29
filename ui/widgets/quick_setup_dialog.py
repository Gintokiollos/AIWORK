"""30-Second First-Run Guided Setup Wizard for non-technical users."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.config import AppConfig

_PROFILE_CHOICES = [
    ("cleaning", "清潔／外判服務", "外勤派班打卡 · 物資清點 CSV · 報價 · 人事"),
    ("engineering", "工程／機電公司", "報價方案 · 澳門標書 · 工程巡查 · 監控電視牆 · 人事"),
    ("property", "物業設施管理", "派班打卡 · 物資清點 · 監控電視牆 · 巡查 · 報價"),
    ("general", "一般商務行政", "報價方案 · 人力資源 · 文檔歸檔 · 企業知識庫"),
    ("full", "全部功能（標準版）", "顯示系統內全部 11 個功能模組"),
]


class QuickSetupDialog(QDialog):
    """Single-screen friendly onboarding wizard: pick industry template + paste company API Key."""

    def __init__(self, config: AppConfig, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._selected_profile = config.industry_profile or "full"
        self.setWindowTitle("歡迎使用中小企 AI 工作台 — 30 秒快速設定")
        self.resize(660, 580)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(14)

        title = QLabel("歡迎使用 AIWORK！只需 2 步就能開工")
        title.setStyleSheet("font-size: 14pt; font-weight: 800; color: #0F2A4A;")
        root.addWidget(title)

        sub = QLabel("選好貴司行業，系統會自動把用不到的功能藏起來，介面立刻變清爽；設定會自動記住，之後不用重設。")
        sub.setWordWrap(True)
        sub.setStyleSheet("color: #475569; font-size: 9.5pt;")
        root.addWidget(sub)

        # ---- Step 1: Industry Profile Cards ----
        s1_lbl = QLabel("步驟 1：選擇貴司類型（可隨時在左下角切換）")
        s1_lbl.setStyleSheet("font-size: 10.5pt; font-weight: 700; color: #0F2A4A;")
        root.addWidget(s1_lbl)

        grid = QGridLayout()
        grid.setSpacing(8)
        self._btn_group = QButtonGroup(self)
        self._btn_group.setExclusive(True)
        self._profile_btns: dict[str, QPushButton] = {}

        for idx, (pkey, ptitle, pdesc) in enumerate(_PROFILE_CHOICES):
            btn = QPushButton("")
            btn.setCheckable(True)
            btn.setChecked(pkey == self._selected_profile)
            btn.setFixedHeight(78)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.setStyleSheet(
                "QPushButton { min-height: 78px; max-height: 78px; border-radius: 10px; "
                "border: 1.5px solid #CBD7BE; background: #F9FBF6; padding: 0px; }"
                "QPushButton:checked { border: 2px solid #5D9600; background: #ECF7D8; }"
                "QPushButton:hover { border-color: #84CC16; }"
            )
            inner = QVBoxLayout(btn)
            inner.setContentsMargins(14, 10, 14, 10)
            inner.setSpacing(4)
            lbl_t = QLabel(ptitle)
            lbl_t.setStyleSheet("font-size: 10.5pt; font-weight: 700; color: #1E293B; background: transparent; border: none;")
            lbl_t.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            lbl_d = QLabel(pdesc)
            lbl_d.setStyleSheet("font-size: 8.8pt; color: #475569; background: transparent; border: none;")
            lbl_d.setWordWrap(True)
            lbl_d.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            inner.addWidget(lbl_t)
            inner.addWidget(lbl_d)
            btn.clicked.connect(lambda _c=False, k=pkey: self._set_profile(k))
            self._btn_group.addButton(btn)
            self._profile_btns[pkey] = btn
            if idx < 4:
                grid.addWidget(btn, idx // 2, idx % 2)
            else:
                grid.addWidget(btn, 2, 0, 1, 2)
        root.addLayout(grid)

        # ---- Step 2: Company Name & API Key ----
        s2_lbl = QLabel("步驟 2：填入公司名稱與 AI 金鑰（可先留空離線試用）")
        s2_lbl.setStyleSheet("font-size: 10.5pt; font-weight: 700; color: #0F2A4A;")
        root.addWidget(s2_lbl)

        box = QFrame()
        box.setStyleSheet("QFrame { background: #F8FAFC; border: 1px solid #E2E8F0; border-radius: 10px; }")
        form = QFormLayout(box)
        form.setContentsMargins(14, 12, 14, 12)
        form.setSpacing(8)

        self.company_edit = QLineEdit(config.company_name)
        self.company_edit.setPlaceholderText("例如：澳門天誠清潔工程有限公司")

        self.base_url_edit = QLineEdit(config.llm_base_url or "https://router.gpufree.cn/v1")
        self.base_url_edit.setPlaceholderText("預設：https://router.gpufree.cn/v1")

        self.api_key_edit = QLineEdit(config.llm_api_key)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("貼上公司提供的 API Key（系統自動加密保存）")

        form.addRow("公司名稱：", self.company_edit)
        form.addRow("AI 服務網址：", self.base_url_edit)
        form.addRow("API 金鑰：", self.api_key_edit)
        root.addWidget(box)

        # ---- Footer Buttons ----
        foot = QHBoxLayout()
        btn_skip = QPushButton("先離線試用")
        btn_skip.setProperty("ghost", True)
        btn_skip.clicked.connect(self.reject)

        btn_start = QPushButton("儲存並開始使用 →")
        btn_start.setProperty("primary", True)
        btn_start.setMinimumHeight(38)
        btn_start.clicked.connect(self.accept)

        foot.addWidget(btn_skip)
        foot.addStretch()
        foot.addWidget(btn_start)
        root.addLayout(foot)

    def _set_profile(self, key: str) -> None:
        self._selected_profile = key

    def apply_to_config(self) -> AppConfig:
        self._config.industry_profile = self._selected_profile
        name = self.company_edit.text().strip()
        if name:
            self._config.company_name = name
        url = self.base_url_edit.text().strip()
        if url:
            self._config.llm_base_url = url
        key = self.api_key_edit.text().strip()
        if key:
            self._config.llm_api_key = key
            self._config.ai_mode = "auto"
        return self._config
