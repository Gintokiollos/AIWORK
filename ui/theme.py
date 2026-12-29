"""Modern 2026 Fluent-2 / Linear-inspired SaaS desktop QSS design system."""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from ui.icons import ensure_checkbox_check_icon, ensure_dropdown_arrow_icon


FONT_STEPS_PT = [10, 11, 12, 14, 16]
DEFAULT_FONT_PT = 11


LIGHT_TOKENS = {
    "bg": "#F5F7F2",
    "surface": "#FFFFFF",
    "surface_alt": "#F9FBF6",
    "surface_hover": "#F0F5E8",
    "sidebar_bg": "#FFFFFF",
    "sidebar_hover": "#F2F7EA",
    "sidebar_sel_bg": "#ECF7D8",
    "sidebar_sel_fg": "#3F6212",
    "accent": "#5D9600",
    "accent_hover": "#4D7C0F",
    "accent_pressed": "#3F6212",
    "accent_fg": "#FFFFFF",
    "brand_teal": "#15803D",
    "brand_teal_bg": "#F0FDF4",
    "brand_teal_border": "#BBF7D0",
    "text": "#111827",
    "text_secondary": "#374151",
    "text_muted": "#6B7280",
    "border": "#E4EBDC",
    "border_strong": "#CBD7BE",
    "btn_bg": "#FFFFFF",
    "btn_hover": "#F7FBF1",
    "btn_pressed": "#ECF7D8",
    "table_alt": "#FAFDF6",
    "table_header": "#F4F8EE",
    "table_sel_bg": "#ECF7D8",
    "table_sel_fg": "#111827",
    "guide_bg": "#F3FAE8",
    "guide_border": "#D4EBB2",
    "guide_fg": "#3F6212",
    "warn_bg": "#FFFBEB",
    "warn_border": "#FDE68A",
    "warn_fg": "#92400E",
    "danger_bg": "#FEF2F2",
    "danger_fg": "#B91C1C",
    "danger_border": "#FECACA",
    "danger_hover": "#FEE2E2",
    "disabled_bg": "#F1F5EE",
    "disabled_fg": "#9CA3AF",
    "grand_fg": "#4D7C0F",
    "focus_ring": "#65A30D",
    "scroll_handle": "#CBD7BE",
    "scroll_hover": "#9CB089",
    "hero_bg": "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #F2F9E6, stop:1 #ECFDF5)",
    "hero_border": "#C5E49A",
}

DARK_TOKENS = {
    "bg": "#0E1310",
    "surface": "#161E19",
    "surface_alt": "#1D2821",
    "surface_hover": "#25332A",
    "sidebar_bg": "#121915",
    "sidebar_hover": "#1D2821",
    "sidebar_sel_bg": "#243817",
    "sidebar_sel_fg": "#BEF264",
    "accent": "#65A30D",
    "accent_hover": "#4D7C0F",
    "accent_pressed": "#3F6212",
    "accent_fg": "#FFFFFF",
    "brand_teal": "#16A34A",
    "brand_teal_bg": "#122B1C",
    "brand_teal_border": "#166534",
    "text": "#F3F6F1",
    "text_secondary": "#CBD5C8",
    "text_muted": "#94A392",
    "border": "#263329",
    "border_strong": "#394B3E",
    "btn_bg": "#1C2620",
    "btn_hover": "#26342B",
    "btn_pressed": "#151D18",
    "table_alt": "#19221C",
    "table_header": "#131A16",
    "table_sel_bg": "#243817",
    "table_sel_fg": "#F8FAFC",
    "guide_bg": "#1A2B15",
    "guide_border": "#2E4C1F",
    "guide_fg": "#D9F99D",
    "warn_bg": "#2B1E08",
    "warn_border": "#854D0E",
    "warn_fg": "#FDE68A",
    "danger_bg": "#2D1215",
    "danger_fg": "#FCA5A5",
    "danger_border": "#7F1D1D",
    "danger_hover": "#451A1F",
    "disabled_bg": "#141A16",
    "disabled_fg": "#4B5A4E",
    "grand_fg": "#A3E635",
    "focus_ring": "#84CC16",
    "scroll_handle": "#344438",
    "scroll_hover": "#4A6150",
    "hero_bg": "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1A2B15, stop:1 #112920)",
    "hero_border": "#2E4C1F",
}


def build_stylesheet(dark: bool = False, font_pt: int = DEFAULT_FONT_PT) -> str:
    t = DARK_TOKENS if dark else LIGHT_TOKENS
    btn_h = max(34, int(font_pt * 3.0))
    input_pad = max(7, int(font_pt * 0.6))
    check_url = ensure_checkbox_check_icon()
    arrow_url = ensure_dropdown_arrow_icon(dark=dark)
    return f"""
    QMainWindow, QDialog, QWidget {{
        background-color: {t['bg']};
        color: {t['text']};
        font-family: "Segoe UI", "Microsoft JhengHei UI", "Microsoft JhengHei", sans-serif;
        font-size: {font_pt}pt;
    }}
    QLabel, QCheckBox, QRadioButton {{
        background-color: transparent;
    }}

    /* ---- Minimal Seamless MenuBar ---- */
    QMenuBar {{
        background-color: {t['sidebar_bg']};
        border-bottom: 1px solid {t['border']};
        padding: 2px 10px;
        font-size: {max(9, font_pt - 1)}pt;
    }}
    QMenuBar::item {{
        padding: 5px 10px;
        border-radius: 6px;
        color: {t['text_secondary']};
    }}
    QMenuBar::item:selected {{
        background-color: {t['sidebar_hover']};
        color: {t['text']};
    }}
    QMenu {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 10px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 7px 24px 7px 14px;
        border-radius: 6px;
        color: {t['text']};
    }}
    QMenu::item:selected {{
        background-color: {t['sidebar_sel_bg']};
        color: {t['sidebar_sel_fg']};
    }}
    QMenu::separator {{
        height: 1px;
        background: {t['border']};
        margin: 4px 8px;
    }}

    /* ---- Modern Top Header Bar (replaces Win97 QToolBar) ---- */
    QFrame#AppHeaderBar {{
        background-color: {t['surface']};
        border-bottom: 1px solid {t['border']};
    }}
    QLabel#HeaderTitle {{
        font-size: {font_pt + 3}pt;
        font-weight: 700;
        color: {t['text']};
    }}
    QLabel#HeaderSubtitle {{
        font-size: {max(9, font_pt - 1)}pt;
        color: {t['text_muted']};
    }}
    QPushButton[ghost="true"] {{
        background-color: transparent;
        color: {t['text_secondary']};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 6px 12px;
        min-height: {btn_h - 8}px;
        font-weight: 600;
    }}
    QPushButton[ghost="true"]:hover {{
        background-color: {t['surface_hover']};
        color: {t['text']};
        border-color: {t['border']};
    }}
    QPushButton[ghost="true"]:disabled {{
        background-color: transparent;
        color: {t['disabled_fg']};
        border-color: transparent;
    }}

    /* ---- Left Navigation Sidebar ---- */
    QFrame#SidebarContainer {{
        background-color: {t['sidebar_bg']};
        border-right: 1px solid {t['border']};
    }}
    QLabel#BrandTitle {{
        font-size: {font_pt + 1}pt;
        font-weight: 800;
        color: {t['text']};
    }}
    QLabel#BrandSub {{
        font-size: {max(8, font_pt - 2)}pt;
        color: {t['brand_teal']};
        font-weight: 700;
    }}
    QListWidget#SidebarRail {{
        background-color: transparent;
        border: none;
        outline: none;
        padding: 4px 8px;
    }}
    QListWidget#SidebarRail::item {{
        padding: 10px 12px;
        margin: 2px 0px;
        border-radius: 8px;
        border-left: 3px solid transparent;
        color: {t['text_secondary']};
        font-weight: 600;
    }}
    QListWidget#SidebarRail::item:hover {{
        background-color: {t['sidebar_hover']};
        color: {t['text']};
    }}
    QListWidget#SidebarRail::item:selected {{
        background-color: {t['sidebar_sel_bg']};
        color: {t['sidebar_sel_fg']};
        border-left: 3px solid {t['accent']};
        font-weight: 700;
    }}
    QListWidget#SidebarRail::item:disabled {{
        background-color: transparent;
        color: {t['text_muted']};
        font-size: {max(8, font_pt - 2)}pt;
        font-weight: 700;
        padding: 10px 10px 3px 10px;
        border-left: none;
    }}

    /* ---- Modern Tactile Buttons ---- */
    QPushButton {{
        background-color: {t['btn_bg']};
        color: {t['text']};
        border: 1px solid {t['border_strong']};
        border-radius: 8px;
        padding: 6px 14px;
        min-height: {btn_h - 10}px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {t['btn_hover']};
        border-color: {t['accent']};
    }}
    QPushButton:pressed {{
        background-color: {t['btn_pressed']};
    }}
    QPushButton:focus {{
        border: 2px solid {t['focus_ring']};
    }}
    QPushButton:disabled {{
        background-color: {t['disabled_bg']};
        color: {t['disabled_fg']};
        border: 1px solid {t['border']};
    }}
    QPushButton[primary="true"] {{
        background-color: {t['accent']};
        color: {t['accent_fg']};
        border: 1px solid {t['accent']};
    }}
    QPushButton[primary="true"]:hover {{
        background-color: {t['accent_hover']};
        border-color: {t['accent_hover']};
    }}
    QPushButton[primary="true"]:pressed {{
        background-color: {t['accent_pressed']};
    }}
    QPushButton[teal="true"] {{
        background-color: {t['brand_teal']};
        color: #FFFFFF;
        border: 1px solid {t['brand_teal']};
    }}
    QPushButton[teal="true"]:hover {{
        background-color: #0F766E;
        border-color: #0F766E;
    }}
    QPushButton[segmented="true"] {{
        background-color: {t['surface']};
        color: {t['text_muted']};
        border: 1px solid {t['border']};
        border-radius: 8px;
        padding: 6px 14px;
        font-weight: 600;
    }}
    QPushButton[segmented="true"]:hover {{
        background-color: {t['surface_hover']};
        color: {t['text']};
    }}
    QPushButton[segmented="true"]:checked {{
        background-color: {t['accent']};
        color: {t['accent_fg']};
        border: 1px solid {t['accent']};
    }}
    QPushButton[danger="true"] {{
        background-color: {t['danger_bg']};
        color: {t['danger_fg']};
        border: 1px solid {t['danger_border']};
    }}
    QPushButton[danger="true"]:hover {{
        background-color: {t['danger_hover']};
        border-color: {t['danger_fg']};
    }}

    /* ---- Modern Rounded Inputs ---- */
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QDateEdit, QTextEdit, QTextBrowser {{
        background-color: {t['surface']};
        color: {t['text']};
        border: 1px solid {t['border_strong']};
        border-radius: 8px;
        padding: {input_pad}px 10px;
    }}
    QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QDateEdit:hover {{
        border-color: {t['text_muted']};
    }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QDateEdit:disabled {{
        background-color: {t['disabled_bg']};
        color: {t['disabled_fg']};
        border: 1px solid {t['border']};
    }}
    QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateEdit:focus, QTextEdit:focus {{
        border: 2px solid {t['focus_ring']};
    }}
    QComboBox {{
        padding: {input_pad}px 32px {input_pad}px 10px;
    }}
    QComboBox QLineEdit {{
        border: none;
        border-radius: 0px;
        background-color: transparent;
        padding: 0px;
        margin: 0px;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: border;
        subcontrol-position: top right;
        width: 28px;
        margin: 1px 1px 1px 0px;
        border: none;
        border-left: 1px solid {t['border']};
        border-top-right-radius: 7px;
        border-bottom-right-radius: 7px;
        background-color: {t['surface_alt']};
    }}
    QComboBox::drop-down:hover {{
        background-color: {t['surface_hover']};
    }}
    QComboBox::down-arrow {{
        image: url({arrow_url});
        width: 14px;
        height: 14px;
    }}
    QComboBox::down-arrow:on {{
        top: 1px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t['surface']};
        color: {t['text']};
        border: 1px solid {t['border']};
        border-radius: 8px;
        selection-background-color: {t['sidebar_sel_bg']};
        selection-color: {t['sidebar_sel_fg']};
        padding: 4px;
    }}
    QCheckBox {{
        spacing: 8px;
        color: {t['text']};
        font-weight: 500;
    }}
    QCheckBox::indicator {{
        width: 17px;
        height: 17px;
        border-radius: 5px;
        border: 1.5px solid {t['border_strong']};
        background-color: {t['surface']};
    }}
    QCheckBox::indicator:hover {{
        border-color: {t['accent']};
    }}
    QCheckBox::indicator:checked {{
        background-color: {t['accent']};
        border-color: {t['accent']};
        image: url({check_url});
    }}
    QLabel#GrandTotalLabel {{
        color: {t['grand_fg']};
        font-weight: 800;
        font-size: {font_pt + 5}pt;
    }}

    /* ---- Modern Elevated Card Containers (Replaces Win97 QGroupBox) ---- */
    QGroupBox {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 12px;
        margin-top: 22px;
        padding: 14px 14px 12px 14px;
        font-weight: 700;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 6px;
        top: 2px;
        padding: 0 4px;
        color: {t['text']};
        font-weight: 700;
    }}
    QFrame#CardSurface {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 12px;
    }}
    QFrame#HeroCard {{
        background: {t['hero_bg']};
        border: 1px solid {t['hero_border']};
        border-radius: 14px;
    }}
    QFrame#FeatureCard {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 12px;
    }}
    QFrame#FeatureCard:hover {{
        border-color: {t['accent']};
    }}

    /* ---- Modern Clean Tabs ---- */
    QTabWidget::pane {{
        border: 1px solid {t['border']};
        border-radius: 10px;
        background-color: {t['surface']};
        top: -1px;
    }}
    QTabBar::tab {{
        background: transparent;
        color: {t['text_muted']};
        padding: 8px 16px;
        margin-right: 4px;
        border-bottom: 2.5px solid transparent;
        font-weight: 600;
    }}
    QTabBar::tab:hover {{
        color: {t['text']};
        background-color: {t['surface_hover']};
        border-top-left-radius: 6px;
        border-top-right-radius: 6px;
    }}
    QTabBar::tab:selected {{
        color: {t['accent']};
        border-bottom: 2.5px solid {t['accent']};
        font-weight: 700;
    }}

    /* ---- Modern Borderless-Grid Data Tables & Lists ---- */
    QTableWidget, QListWidget {{
        background-color: {t['surface']};
        alternate-background-color: {t['table_alt']};
        color: {t['text']};
        border: 1px solid {t['border']};
        border-radius: 10px;
        gridline-color: {t['border']};
        selection-background-color: {t['table_sel_bg']};
        selection-color: {t['table_sel_fg']};
        outline: none;
    }}
    QTableWidget::item {{
        padding: 4px 8px;
    }}
    QHeaderView::section {{
        background-color: {t['table_header']};
        color: {t['text_muted']};
        border: none;
        border-bottom: 1px solid {t['border']};
        padding: 9px 10px;
        font-weight: 700;
    }}

    /* ---- Ultra-Slim Modern Scrollbars ---- */
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t['scroll_handle']};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t['scroll_hover']};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {t['scroll_handle']};
        border-radius: 4px;
        min-width: 28px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {t['scroll_hover']};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
    }}

    /* ---- Subtle Splitter ---- */
    QSplitter::handle {{
        background-color: transparent;
        width: 6px;
        height: 6px;
    }}
    QSplitter::handle:horizontal {{
        border-left: 1px solid {t['border']};
        margin: 16px 2px;
    }}
    QSplitter::handle:hover {{
        background-color: {t['border_strong']};
        border-radius: 2px;
    }}

    /* ---- Minimal StatusBar & Pills ---- */
    QStatusBar {{
        background-color: {t['surface']};
        border-top: 1px solid {t['border']};
        padding: 3px 12px;
        color: {t['text_muted']};
    }}
    QProgressBar {{
        background-color: {t['surface_hover']};
        border: none;
        border-radius: 4px;
        height: 7px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background-color: {t['accent']};
        border-radius: 4px;
    }}

    /* ---- Semantic Banners & Status Pills ---- */
    QFrame#StepGuideBar {{
        background-color: {t['guide_bg']};
        border: 1px solid {t['guide_border']};
        border-radius: 8px;
    }}
    QLabel#StepGuideLabel {{
        background-color: transparent;
        border: none;
        color: {t['guide_fg']};
        padding: 2px 4px;
        font-size: {max(9, font_pt - 1)}pt;
        font-weight: 500;
    }}
    QLabel#WarningBanner {{
        background-color: {t['warn_bg']};
        border: 1px solid {t['warn_border']};
        color: {t['warn_fg']};
        border-radius: 10px;
        padding: 8px 14px;
        font-weight: 600;
    }}
    QLabel#OnlineBadgeOn {{
        background-color: {t['brand_teal_bg']};
        color: {t['brand_teal']};
        border: 1px solid {t['brand_teal_border']};
        border-radius: 12px;
        padding: 3px 10px;
        font-weight: 700;
    }}
    QLabel#OnlineBadgeOff {{
        background-color: {t['surface_hover']};
        color: {t['text_muted']};
        border: 1px solid {t['border']};
        border-radius: 12px;
        padding: 3px 10px;
        font-weight: 700;
    }}
    QLabel#PillTag {{
        background-color: {t['sidebar_sel_bg']};
        color: {t['sidebar_sel_fg']};
        border-radius: 10px;
        padding: 2px 9px;
        font-size: {max(8, font_pt - 2)}pt;
        font-weight: 700;
    }}
    QFrame#MetricTile {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 10px;
        padding: 6px 12px;
    }}
    """


def apply_app_theme(app: QApplication, dark: bool = False, font_pt: int = DEFAULT_FONT_PT) -> None:
    """Apply modern 2026 Fluent-2 / SaaS desktop stylesheet and update base application font."""
    font = QFont("Microsoft JhengHei UI", font_pt)
    app.setFont(font)
    app.setStyleSheet(build_stylesheet(dark=dark, font_pt=font_pt))
