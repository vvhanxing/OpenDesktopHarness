"""设计令牌、QSS 样式表、Fusion 调色板、矢量图标与主题热切换机制。

- 双主题（dark / light）× 4 种强调色（violet / blue / green / orange）
- 全部图标由 QPainter 实时绘制，无任何外部资源依赖
- ThemeManager 提供订阅机制，切换主题时自动重刷 QSS / QPalette 并通知订阅者
"""
from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import (QObject, QPointF, QRectF, QSize, Qt, Signal)
from PySide6.QtGui import (QBrush, QColor, QIcon, QPainter, QPainterPath,
                           QPalette, QPen, QPixmap, QPolygonF)
from PySide6.QtWidgets import QApplication, QWidget

# ============================================================ 设计令牌
_THEMES: Dict[str, Dict[str, str]] = {
    "light": dict(
        bg="#f7f7f8", surface="#ffffff", surface2="#f1f2f4", surface3="#e6e8eb",
        border="#e3e5e8", border_strong="#d3d6da",
        text="#1f2328", text_muted="#6b7280", text_faint="#9aa1a9",
        user_bubble="#e8f0fe", user_bubble_text="#17233b",
        term_bg="#20242c", term_header="#191d24", term_text="#d7e0ea",
        code_bg="#f2f3f5", code_text="#31373d", quote_bar="#c9ced4",
        shadow="rgba(15, 23, 42, 26)",
    ),
    "dark": dict(
        bg="#1e2025", surface="#26282e", surface2="#2e3138", surface3="#3a3e46",
        border="#34373e", border_strong="#454a53",
        text="#e8eaee", text_muted="#9ba1aa", text_faint="#6d737c",
        user_bubble="#33373f", user_bubble_text="#eef1f5",
        term_bg="#15171c", term_header="#101216", term_text="#d7e0ea",
        code_bg="#1b1e24", code_text="#dfe4ea", quote_bar="#4a4f58",
        shadow="rgba(0, 0, 0, 90)",
    ),
}

_ACCENTS: Dict[str, Dict[str, str]] = {
    "violet": dict(accent="#8b5cf6", accent_hover="#7c4ff0", accent_soft="rgba(139,92,246,0.15)"),
    "blue":   dict(accent="#3b82f6", accent_hover="#2f6fe0", accent_soft="rgba(59,130,246,0.15)"),
    "green":  dict(accent="#10b981", accent_hover="#0d9f6f", accent_soft="rgba(16,185,129,0.15)"),
    "orange": dict(accent="#f59e0b", accent_hover="#dd8c06", accent_soft="rgba(245,158,11,0.15)"),
}

THEME_NAMES = ("dark", "light")
ACCENT_NAMES = ("violet", "blue", "green", "orange")
ACCENT_LABELS = {"violet": "紫罗兰", "blue": "海蓝", "green": "翡翠绿", "orange": "琥珀橙"}
THEME_LABELS = {"dark": "深色", "light": "浅色"}

_STATUS_COLORS = {
    "ok": "#22c55e", "busy": "#f59e0b", "error": "#ef4444",
    "info": "#3b82f6", "muted": "#8b93a0",
}

MONO_FAMILIES = ["Cascadia Mono", "Consolas", "JetBrains Mono", "Menlo",
                 "DejaVu Sans Mono", "monospace"]


def _shift(color: str, amount: int) -> str:
    c = QColor(color)
    fn = c.lighter if amount > 0 else c.darker
    c = fn(abs(amount))
    return c.name()


def build_tokens(theme: str = "dark", accent: str = "violet") -> Dict[str, str]:
    """合并主题令牌 + 强调色令牌，并派生辅助色。"""
    t = dict(_THEMES.get(theme) or _THEMES["dark"])
    a = dict(_ACCENTS.get(accent) or _ACCENTS["violet"])
    t.update(a)
    t["theme"] = theme
    t["accent_name"] = accent
    t["accent_text"] = "#ffffff"
    t["accent_contrast"] = a["accent_hover"]
    t["on_soft"] = a["accent"]
    t["sel_bg"] = a["accent_soft"]
    t["hover_bg"] = _shift(t["surface2"], 12 if theme == "dark" else -8)
    t.update(_STATUS_COLORS)
    return t


# ============================================================ Fusion 调色板
def build_palette(tokens: Dict[str, str]) -> QPalette:
    p = QPalette()
    c = {k: QColor(v) for k, v in tokens.items() if isinstance(v, str)
         and v.startswith("#")}
    role_map = {
        QPalette.ColorRole.Window: "bg",
        QPalette.ColorRole.WindowText: "text",
        QPalette.ColorRole.Base: "surface",
        QPalette.ColorRole.AlternateBase: "surface2",
        QPalette.ColorRole.Text: "text",
        QPalette.ColorRole.Button: "surface2",
        QPalette.ColorRole.ButtonText: "text",
        QPalette.ColorRole.BrightText: "text",
        QPalette.ColorRole.Highlight: "accent",
        QPalette.ColorRole.HighlightedText: "accent_text",
        QPalette.ColorRole.ToolTipBase: "surface2",
        QPalette.ColorRole.ToolTipText: "text",
        QPalette.ColorRole.Link: "accent",
        QPalette.ColorRole.LinkVisited: "accent_hover",
        QPalette.ColorRole.PlaceholderText: "text_faint",
        QPalette.ColorRole.Mid: "border",
        QPalette.ColorRole.Midlight: "border",
        QPalette.ColorRole.Dark: "border_strong",
        QPalette.ColorRole.Light: "surface3",
        QPalette.ColorRole.Shadow: "border_strong",
    }
    for role, key in role_map.items():
        if key in c:
            p.setColor(role, c[key])
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text,
               QColor(tokens["text_faint"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText,
               QColor(tokens["text_faint"]))
    p.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Highlight,
               QColor(tokens["surface3"]))
    return p


# ============================================================ QSS
def build_qss(tk: Dict[str, str]) -> str:
    mono = ", ".join(f'"{f}"' for f in MONO_FAMILIES)
    return f"""
* {{ outline: none; }}
QMainWindow, QDialog, QMessageBox {{ background: {tk['bg']}; }}
QWidget {{
    background: transparent; color: {tk['text']};
    font-size: 13px; font-family: "Segoe UI", "Microsoft YaHei UI",
        "PingFang SC", "Noto Sans CJK SC", sans-serif;
    selection-background-color: {tk['accent']};
    selection-color: {tk['accent_text']};
}}

/* ---------- 菜单 ---------- */
QMenuBar {{
    background: {tk['bg']}; border-bottom: 1px solid {tk['border']};
    padding: 2px 6px; spacing: 2px;
}}
QMenuBar::item {{
    background: transparent; padding: 5px 10px; border-radius: 6px;
    color: {tk['text_muted']};
}}
QMenuBar::item:selected {{ background: {tk['surface2']}; color: {tk['text']}; }}
QMenu {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 10px; padding: 6px;
}}
QMenu::item {{ padding: 6px 22px 6px 12px; border-radius: 6px; }}
QMenu::item:selected {{ background: {tk['sel_bg']}; color: {tk['text']}; }}
QMenu::separator {{ height: 1px; background: {tk['border']}; margin: 5px 8px; }}

/* ---------- 滚动条 ---------- */
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
QScrollBar::handle:vertical {{
    background: {tk['surface3']}; border-radius: 4px; min-height: 32px;
}}
QScrollBar::handle:vertical:hover {{ background: {tk['text_faint']}; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 2px; }}
QScrollBar::handle:horizontal {{
    background: {tk['surface3']}; border-radius: 4px; min-width: 32px;
}}
QScrollBar::handle:horizontal:hover {{ background: {tk['text_faint']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ---------- 侧边栏 ---------- */
QFrame#sidebar {{
    background: {tk['surface']}; border: none;
    border-right: 1px solid {tk['border']};
}}
QLabel#brandTitle {{ font-size: 14px; font-weight: 700; color: {tk['text']}; }}
QLabel#brandSub {{ font-size: 10px; color: {tk['text_faint']}; }}
QLabel#sectionLabel {{
    font-size: 11px; font-weight: 600; color: {tk['text_faint']};
    padding: 4px 6px 2px 6px;
}}
QLineEdit#searchEdit {{
    background: {tk['surface2']}; border: 1px solid transparent;
    border-radius: 8px; padding: 6px 10px 6px 30px; color: {tk['text']};
}}
QLineEdit#searchEdit:focus {{
    border: 1px solid {tk['accent']}; background: {tk['surface']};
}}
QListWidget#convList {{ background: transparent; border: none; padding: 2px; }}
QListWidget#convList::item {{
    padding: 0; margin: 2px 4px; border-radius: 9px;
    border: none; color: {tk['text_muted']}; background: transparent;
}}
QListWidget#convList::item:hover {{
    background: {tk['surface2']}; color: {tk['text']};
}}
QListWidget#convList::item:selected {{
    background: {tk['sel_bg']}; color: {tk['text']}; font-weight: 600;
}}
QFrame#connCard {{
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 10px;
}}
QLabel#connText {{ color: {tk['text_muted']}; font-size: 11px; }}
QWidget#convRow {{ background: transparent; border: none; border-radius: 9px; }}
QLabel#convTitle {{
    color: {tk['text_muted']}; font-size: 12.5px; background: transparent;
}}
QLabel#convTitle[selected="true"] {{
    color: {tk['text']}; font-weight: 600;
}}
QLabel#convMeta {{
    color: {tk['text_faint']}; font-size: 10.5px; background: transparent;
}}
QLabel#convEmpty {{ color: {tk['text_faint']}; font-size: 11.5px; }}
QWidget#convRow:hover {{ background: {tk['surface2']}; }}
QWidget#convRow[selected="true"] {{ background: {tk['sel_bg']}; }}
QPushButton#convDelete {{
    background: transparent; border: none; border-radius: 6px; padding: 3px;
}}
QPushButton#convDelete:hover {{ background: rgba(239,68,68,0.13); }}
QLabel#hintLabel {{ color: {tk['text_muted']}; font-size: 11px; }}

/* ---------- 按钮 ---------- */
QPushButton {{
    background: {tk['surface2']}; color: {tk['text']};
    border: 1px solid {tk['border']}; border-radius: 8px;
    padding: 6px 14px; font-weight: 500;
}}
QPushButton:hover {{ background: {tk['surface3']}; }}
QPushButton:pressed {{ background: {tk['surface3']}; }}
QPushButton:disabled {{
    color: {tk['text_faint']}; background: {tk['surface2']};
    border-color: transparent;
}}
QPushButton#primary {{
    background: {tk['accent']}; color: {tk['accent_text']};
    border: none; font-weight: 600; padding: 8px 14px; border-radius: 9px;
}}
QPushButton#primary:hover {{ background: {tk['accent_hover']}; }}
QPushButton#primary:disabled {{
    background: {tk['surface3']}; color: {tk['text_faint']};
}}
QPushButton#danger {{
    background: transparent; color: #ef4444; border: 1px solid rgba(239,68,68,0.33);
}}
QPushButton#danger:hover {{ background: rgba(239,68,68,0.09); }}
QPushButton#iconButton, QPushButton#toolButton {{
    background: transparent; border: none; border-radius: 8px; padding: 5px;
}}
QPushButton#iconButton:hover, QPushButton#toolButton:hover {{
    background: {tk['surface2']};
}}
QPushButton#iconButton:pressed, QPushButton#toolButton:pressed {{
    background: {tk['surface3']};
}}
QPushButton#iconButton:checked, QPushButton#toolButton:checked {{
    background: {tk['sel_bg']};
}}
QPushButton#ghostButton {{
    background: transparent; border: 1px solid {tk['border']};
    color: {tk['text_muted']};
}}
QPushButton#ghostButton:hover {{
    background: {tk['surface2']}; color: {tk['text']};
}}
QPushButton#chipButton {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 999px; padding: 7px 14px; color: {tk['text_muted']};
    text-align: left; font-weight: 400;
}}
QPushButton#chipButton:hover {{
    border-color: {tk['accent']}; color: {tk['text']};
    background: {tk['surface2']};
}}
QPushButton#circleButton {{
    background: {tk['accent']}; border: none; border-radius: 17px;
    min-width: 34px; max-width: 34px; min-height: 34px; max-height: 34px;
    padding: 0;
}}
QPushButton#circleButton:hover {{ background: {tk['accent_hover']}; }}
QPushButton#circleButton:disabled {{ background: {tk['surface3']}; }}
QPushButton#stopButton {{
    background: {tk['surface3']}; border: 1px solid {tk['border_strong']};
    border-radius: 17px; min-width: 34px; max-width: 34px;
    min-height: 34px; max-height: 34px; padding: 0;
}}
QPushButton#stopButton:hover {{ background: rgba(239,68,68,0.20); border-color: #ef4444; }}
QPushButton#stopButton:disabled {{
    background: {tk['surface2']}; border-color: {tk['border']};
}}

/* ---------- 输入控件 ---------- */
QLineEdit, QPlainTextEdit, QTextBrowser, QSpinBox, QComboBox {{
    background: {tk['surface']}; color: {tk['text']};
    border: 1px solid {tk['border']}; border-radius: 8px; padding: 6px 8px;
    selection-background-color: {tk['accent']};
}}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QComboBox:focus {{
    border: 1px solid {tk['accent']};
}}
QLineEdit:disabled, QPlainTextEdit:disabled, QSpinBox:disabled {{
    color: {tk['text_faint']}; background: {tk['surface2']};
}}
QComboBox::drop-down {{ border: none; width: 24px; }}
QComboBox QAbstractItemView {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 8px; padding: 4px; selection-background-color: {tk['sel_bg']};
    selection-color: {tk['text']};
}}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: none; }}
QCheckBox {{ spacing: 7px; color: {tk['text']}; background: transparent; }}
QCheckBox::indicator {{
    width: 17px; height: 17px; border-radius: 5px;
    border: 1.5px solid {tk['border_strong']}; background: {tk['surface']};
}}
QCheckBox::indicator:hover {{ border-color: {tk['accent']}; }}
QCheckBox::indicator:checked {{
    background: {tk['accent']}; border-color: {tk['accent']};
    image: none;
}}
QRadioButton::indicator {{
    width: 16px; height: 16px; border-radius: 8px;
    border: 1.5px solid {tk['border_strong']}; background: {tk['surface']};
}}
QRadioButton::indicator:checked {{
    border: 5px solid {tk['accent']}; background: {tk['surface']};
}}

/* ---------- 聊天头部 / 状态药丸 ---------- */
QFrame#chatHeader {{
    background: {tk['bg']}; border: none;
    border-bottom: 1px solid {tk['border']};
}}
QLabel#chatTitle {{ font-size: 14px; font-weight: 600; color: {tk['text']}; }}
QLabel#pill {{
    background: {tk['surface2']}; color: {tk['text_muted']};
    border: 1px solid {tk['border']}; border-radius: 999px;
    padding: 2px 10px; font-size: 11px; font-weight: 600;
}}
QLabel#pill[state="busy"], QLabel#pill[state="warn"] {{
    background: rgba(245,158,11,0.12); color: #f59e0b; border: 1px solid rgba(245,158,11,0.33);
}}
QLabel#pill[state="ok"] {{
    background: rgba(34,197,94,0.12); color: #22c55e; border: 1px solid rgba(34,197,94,0.33);
}}
QLabel#pill[state="error"], QLabel#pill[state="danger"] {{
    background: rgba(239,68,68,0.12); color: #ef4444; border: 1px solid rgba(239,68,68,0.33);
}}
QLabel#pill[state="accent"] {{
    background: {tk['accent_soft']}; color: {tk['accent']};
    border: 1px solid {tk['accent']}55;
}}

/* ---------- 消息区 ---------- */
QWidget#chatContainer {{ background: {tk['bg']}; }}
QLabel#emptyTitle {{ font-size: 22px; font-weight: 700; color: {tk['text']}; }}
QLabel#emptySub {{ font-size: 13px; color: {tk['text_muted']}; }}
QLabel#roleName {{ font-size: 12px; font-weight: 600; color: {tk['text']}; }}
QLabel#timeLabel {{ font-size: 10px; color: {tk['text_faint']}; }}
QLabel#metaLabel {{ font-size: 11px; color: {tk['text_faint']}; }}
QTextBrowser#bubbleBody, QTextBrowser#systemBody {{
    background: transparent; border: none; padding: 0;
}}
QTextBrowser#bubbleBody:focus, QTextBrowser#systemBody:focus {{
    border: none;
}}
QFrame#userBubble {{
    background: {tk['user_bubble']}; border: 1px solid {tk['border']};
    border-radius: 14px; border-top-right-radius: 4px;
}}
QFrame#assistantBody {{ background: transparent; border: none; }}
QFrame#systemBar {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 10px;
}}
QLabel#systemText {{ color: {tk['text_muted']}; font-size: 12px; }}
QFrame#messageRow {{ background: transparent; border: none; }}
QLabel#avatar {{
    background: {tk['accent_soft']}; border-radius: 15px;
}}
QLabel#avatarUser {{ background: {tk['accent']}; border-radius: 15px; }}
QLabel#avatarMuted {{
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 15px;
}}
QTextBrowser#messageView {{
    background: transparent; border: none; padding: 0;
}}

/* ---------- 工具终端卡片 ---------- */
QFrame#termCard {{
    background: {tk['term_bg']}; border: 1px solid {tk['border_strong']};
    border-radius: 12px;
}}
QFrame#termHeader {{
    background: {tk['term_header']}; border: none;
    border-top-left-radius: 12px; border-top-right-radius: 12px;
    border-bottom: 1px solid rgba(255,255,255,0.08);
}}
QLabel#termTitle {{
    color: {tk['term_text']}; font-size: 12px; font-weight: 600;
    background: transparent;
}}
QLabel#termMeta {{ color: #8b93a0; font-size: 10.5px; background: transparent; }}
QLabel#termPill {{
    border-radius: 999px; padding: 1px 9px; font-size: 10px;
    font-weight: 700; background: #3a3e46; color: #c3cad3;
}}
QLabel#termPill[state="running"] {{
    background: rgba(59,130,246,0.15); color: #7fb0ff;
}}
QLabel#termPill[state="succeeded"], QLabel#termPill[state="ok"] {{
    background: rgba(34,197,94,0.15); color: #5fd98a;
}}
QLabel#termPill[state="failed"], QLabel#termPill[state="error"],
QLabel#termPill[state="denied"] {{
    background: rgba(239,68,68,0.15); color: #ff8a8a;
}}
QLabel#termPill[state="stopped"], QLabel#termPill[state="cancelled"] {{
    background: rgba(245,158,11,0.15); color: #ffc95e;
}}
QPlainTextEdit#termBody, QTextBrowser#termBody {{
    background: {tk['term_bg']}; color: {tk['term_text']};
    border: none; border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px; padding: 8px 10px;
    font-family: {mono};
}}

/* ---------- 输入区 Composer ---------- */
QFrame#composer {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 16px;
}}
QFrame#composer[focused="true"] {{
    border: 1.5px solid {tk['accent']};
}}
QPlainTextEdit#composerInput {{
    background: transparent; border: none; padding: 4px 6px;
    font-size: 13.5px;
}}
QPlainTextEdit#composerInput QScrollBar:vertical {{
    background: transparent; width: 8px; margin: 2px 2px 2px 0;
}}
QPlainTextEdit#composerInput QScrollBar::handle:vertical {{
    background: {tk['surface3']}; border-radius: 4px; min-height: 24px;
}}
QPlainTextEdit#composerInput QScrollBar::handle:vertical:hover {{
    background: {tk['text_faint']};
}}
QPlainTextEdit#composerInput QScrollBar::add-line:vertical,
QPlainTextEdit#composerInput QScrollBar::sub-line:vertical {{
    height: 0; background: transparent;
}}
QLabel#composerHint {{ color: {tk['text_faint']}; font-size: 10.5px; }}
QFrame#attachChip {{
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 999px;
}}
QLabel#attachChipText {{ color: {tk['text_muted']}; font-size: 11px; }}

/* ---------- Skill @ 联想浮层 ---------- */
QFrame#skillPopup {{
    background: {tk['surface']}; border: 1px solid {tk['border_strong']};
    border-radius: 12px;
}}
QListWidget#skillPopupList {{
    background: transparent; border: none; outline: none; padding: 2px;
}}
QListWidget#skillPopupList::item {{
    padding: 7px 10px; margin: 1px; border-radius: 7px;
    color: {tk['text']}; border: none;
}}
QListWidget#skillPopupList::item:selected {{
    background: {tk['sel_bg']}; color: {tk['text']};
}}
QListWidget#skillPopupList::item:hover {{
    background: {tk['hover_bg']};
}}
QListWidget#skillList {{
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 10px; padding: 3px;
}}
QListWidget#skillList::item {{
    padding: 8px 10px; margin: 1px; border-radius: 7px;
    color: {tk['text']}; border: none; font-size: 13px;
}}
QListWidget#skillList::item:selected {{
    background: {tk['sel_bg']}; color: {tk['text']}; font-weight: 600;
}}
QLabel#skillTabIntro {{
    font-size: 12px; color: {tk['text_muted']};
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 10px; padding: 8px 10px;
}}
QLabel#skillPreviewTitle {{ font-size: 15px; font-weight: 700; color: {tk['text']}; }}
QLabel#skillPreviewDesc {{ font-size: 12px; color: {tk['text_muted']}; }}
QPlainTextEdit#skillPreview {{
    background: {tk['term_bg']}; color: {tk['term_text']};
    border: 1px solid {tk['border']}; border-radius: 10px;
    padding: 8px; font-family: {mono}; font-size: 11.5px;
}}

/* ---------- 状态栏 ---------- */
QStatusBar {{
    background: {tk['bg']}; border-top: 1px solid {tk['border']};
    color: {tk['text_faint']}; font-size: 11px; min-height: 24px;
}}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {tk['text_faint']}; font-size: 11px; }}

/* ---------- Tooltip ---------- */
QToolTip {{
    background: {tk['surface2']}; color: {tk['text']};
    border: 1px solid {tk['border_strong']}; border-radius: 6px;
    padding: 5px 8px; font-size: 11px;
}}

/* ---------- Inspector / 分段标签 ---------- */
QFrame#inspector {{
    background: {tk['surface']}; border: none;
    border-left: 1px solid {tk['border']};
}}
QLabel#inspectorTitle {{
    font-size: 11px; font-weight: 700; color: {tk['text_faint']};
}}
QTabWidget#segmentTabs::pane {{
    border: none; background: transparent; top: -1px;
}}
QTabWidget::pane {{
    border: 1px solid {tk['border']}; border-radius: 10px;
    background: {tk['surface']}; top: -1px;
}}
QTabWidget#segmentTabs QTabBar {{
    background: {tk['surface2']}; border-radius: 9px; padding: 2px;
}}
QTabBar::tab {{
    background: transparent; border: none; color: {tk['text_muted']};
    padding: 5px 12px; margin: 1px; border-radius: 7px; font-size: 12px;
}}
QTabBar::tab:selected {{
    background: {tk['surface']}; color: {tk['text']}; font-weight: 600;
}}
QTabBar::tab:hover:!selected {{ color: {tk['text']}; }}

/* ---------- 表格 ---------- */
QTableWidget, QTableView {{
    background: transparent; border: none; gridline-color: transparent;
    alternate-background-color: {tk['surface2']};
}}
QTableWidget::item, QTableView::item {{
    padding: 6px 8px; border: none; border-radius: 6px;
}}
QTableWidget::item:selected, QTableView::item:selected {{
    background: {tk['sel_bg']}; color: {tk['text']};
}}
QHeaderView::section {{
    background: transparent; border: none; color: {tk['text_faint']};
    font-size: 11px; font-weight: 600; padding: 4px 8px;
    border-bottom: 1px solid {tk['border']};
}}
QTableCornerButton::section {{ background: transparent; border: none; }}

/* ---------- 卡片 / 统计 chips ---------- */
QFrame#card {{
    background: {tk['surface']}; border: 1px solid {tk['border']};
    border-radius: 12px;
}}
QLabel#cardTitle {{ font-size: 13px; font-weight: 700; color: {tk['text']}; }}
QLabel#cardHint {{ font-size: 11px; color: {tk['text_muted']}; }}
QFrame#statChip {{
    background: {tk['surface2']}; border: 1px solid {tk['border']};
    border-radius: 9px;
}}
QLabel#statChipKey {{ font-size: 10px; color: {tk['text_faint']}; }}
QLabel#statChipVal {{ font-size: 13px; font-weight: 700; color: {tk['text']}; }}

/* ---------- 日志 ---------- */
QPlainTextEdit#logView, QTextBrowser#logView {{
    background: {tk['term_bg']}; color: {tk['term_text']};
    border: 1px solid {tk['border']}; border-radius: 10px;
    padding: 8px; font-family: {mono}; font-size: 11.5px;
}}
QPlainTextEdit#composerLog {{ background: transparent; }}

/* ---------- 对话框 ---------- */
QDialogButtonBox QPushButton {{ min-width: 76px; }}
QSplitter::handle {{ background: transparent; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QGroupBox {{
    border: 1px solid {tk['border']}; border-radius: 10px;
    margin-top: 12px; padding-top: 6px; font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin; left: 12px; padding: 0 4px;
    color: {tk['text_muted']};
}}
QProgressBar {{
    background: {tk['surface2']}; border: none; border-radius: 5px;
    height: 10px; text-align: center; color: transparent;
}}
QProgressBar::chunk {{ background: {tk['accent']}; border-radius: 5px; }}
"""


# ============================================================ 矢量图标
def _pen(color: QColor, s: float, w: float) -> QPen:
    pen = QPen(color)
    pen.setWidthF(w * s / 24.0)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _icon_plus(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawLine(QPointF(s * .5, s * .21), QPointF(s * .5, s * .79))
    p.drawLine(QPointF(s * .21, s * .5), QPointF(s * .79, s * .5))


def _icon_search(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(s * .17, s * .17, s * .5, s * .5))
    p.drawLine(QPointF(s * .62, s * .62), QPointF(s * .83, s * .83))


def _icon_send(p, s, c):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    poly = QPolygonF([QPointF(s * .13, s * .5), QPointF(s * .87, s * .17),
                      QPointF(s * .56, s * .87), QPointF(s * .48, s * .56)])
    p.drawPolygon(poly)


def _icon_stop(p, s, c):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawRoundedRect(QRectF(s * .3, s * .3, s * .4, s * .4), s * .06, s * .06)


def _icon_upload(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawLine(QPointF(s * .5, s * .71), QPointF(s * .5, s * .21))
    p.drawPolyline(QPolygonF([QPointF(s * .31, s * .4), QPointF(s * .5, s * .21),
                              QPointF(s * .69, s * .4)]))
    p.drawLine(QPointF(s * .21, s * .83), QPointF(s * .79, s * .83))


def _icon_download(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawLine(QPointF(s * .5, s * .21), QPointF(s * .5, s * .71))
    p.drawPolyline(QPolygonF([QPointF(s * .31, s * .52), QPointF(s * .5, s * .71),
                              QPointF(s * .69, s * .52)]))
    p.drawLine(QPointF(s * .21, s * .83), QPointF(s * .79, s * .83))


def _icon_terminal(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(s * .1, s * .17, s * .8, s * .66), s * .1, s * .1)
    p.drawPolyline(QPolygonF([QPointF(s * .25, s * .38), QPointF(s * .37, s * .5),
                              QPointF(s * .25, s * .62)]))
    p.drawLine(QPointF(s * .48, s * .64), QPointF(s * .68, s * .64))


def _icon_trash(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.drawLine(QPointF(s * .21, s * .29), QPointF(s * .79, s * .29))
    p.drawLine(QPointF(s * .4, s * .29), QPointF(s * .4, s * .19))
    p.drawLine(QPointF(s * .6, s * .29), QPointF(s * .6, s * .19))
    p.drawPolyline(QPolygonF([QPointF(s * .28, s * .29), QPointF(s * .33, s * .83),
                              QPointF(s * .67, s * .83), QPointF(s * .72, s * .29)]))
    p.drawLine(QPointF(s * .44, s * .42), QPointF(s * .44, s * .71))
    p.drawLine(QPointF(s * .56, s * .42), QPointF(s * .56, s * .71))


def _icon_refresh(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(s * .19, s * .19, s * .62, s * .62), 40 * 16, 280 * 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawPolygon(QPolygonF([QPointF(s * .84, s * .28), QPointF(s * .84, s * .52),
                             QPointF(s * .62, s * .34)]))


def _icon_copy(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(s * .36, s * .36, s * .47, s * .47), s * .08, s * .08)
    p.drawPolyline(QPolygonF([QPointF(s * .64, s * .21), QPointF(s * .25, s * .21),
                              QPointF(s * .25, s * .6), QPointF(s * .3, s * .64)]))


def _icon_check(p, s, c):
    p.setPen(_pen(c, s, 2.2))
    p.drawPolyline(QPolygonF([QPointF(s * .21, s * .52), QPointF(s * .42, s * .73),
                              QPointF(s * .79, s * .29)]))


def _icon_chevron_down(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawPolyline(QPolygonF([QPointF(s * .25, s * .38), QPointF(s * .5, s * .63),
                              QPointF(s * .75, s * .38)]))


def _icon_chevron_up(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawPolyline(QPolygonF([QPointF(s * .25, s * .63), QPointF(s * .5, s * .38),
                              QPointF(s * .75, s * .63)]))


def _icon_chevron_right(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawPolyline(QPolygonF([QPointF(s * .38, s * .25), QPointF(s * .63, s * .5),
                              QPointF(s * .38, s * .75)]))


def _icon_x(p, s, c):
    p.setPen(_pen(c, s, 2))
    p.drawLine(QPointF(s * .27, s * .27), QPointF(s * .73, s * .73))
    p.drawLine(QPointF(s * .73, s * .27), QPointF(s * .27, s * .73))


def _icon_sun(p, s, c):
    p.setPen(_pen(c, s, 1.9))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(s * .32, s * .32, s * .36, s * .36))
    for i in range(8):
        ang = math.radians(i * 45)
        x1 = s * .5 + math.cos(ang) * s * .33
        y1 = s * .5 + math.sin(ang) * s * .33
        x2 = s * .5 + math.cos(ang) * s * .44
        y2 = s * .5 + math.sin(ang) * s * .44
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _icon_moon(p, s, c):
    path = QPainterPath()
    path.addEllipse(QRectF(s * .17, s * .17, s * .66, s * .66))
    cut = QPainterPath()
    cut.addEllipse(QRectF(s * .33, s * .04, s * .66, s * .66))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawPath(path.subtracted(cut))


def _icon_panel(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(s * .13, s * .21, s * .74, s * .58), s * .08, s * .08)
    p.drawLine(QPointF(s * .58, s * .21), QPointF(s * .58, s * .79))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawRoundedRect(QRectF(s * .64, s * .33, s * .16, s * .34), s * .04, s * .04)


def _icon_settings(p, s, c):
    p.setPen(_pen(c, s, 1.9))
    p.drawLine(QPointF(s * .17, s * .33), QPointF(s * .83, s * .33))
    p.drawLine(QPointF(s * .17, s * .67), QPointF(s * .83, s * .67))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawEllipse(QPointF(s * .38, s * .33), s * .09, s * .09)
    p.drawEllipse(QPointF(s * .62, s * .67), s * .09, s * .09)


def _icon_pencil(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPolygon(QPolygonF([QPointF(s * .63, s * .2), QPointF(s * .8, s * .37),
                             QPointF(s * .37, s * .8), QPointF(s * .17, s * .83),
                             QPointF(s * .2, s * .63)]))
    p.drawLine(QPointF(s * .55, s * .28), QPointF(s * .72, s * .45))


def _icon_paperclip(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(s * .31, s * .13, s * .38, s * .74), s * .19, s * .19)
    p.drawLine(QPointF(s * .5, s * .33), QPointF(s * .5, s * .67))


def _icon_bot(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRoundedRect(QRectF(s * .17, s * .33, s * .66, s * .5), s * .12, s * .12)
    p.drawLine(QPointF(s * .5, s * .33), QPointF(s * .5, s * .19))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawEllipse(QPointF(s * .5, s * .15), s * .05, s * .05)
    p.drawEllipse(QPointF(s * .38, s * .55), s * .055, s * .055)
    p.drawEllipse(QPointF(s * .62, s * .55), s * .055, s * .055)
    p.setPen(_pen(c, s, 1.6))
    p.drawLine(QPointF(s * .41, s * .71), QPointF(s * .59, s * .71))


def _icon_user(p, s, c):
    p.setPen(_pen(c, s, 1.9))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(s * .34, s * .15, s * .32, s * .32))
    p.drawArc(QRectF(s * .19, s * .52, s * .62, s * .62), 0, 180 * 16)


def _icon_info(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QRectF(s * .17, s * .17, s * .66, s * .66))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawEllipse(QPointF(s * .5, s * .33), s * .05, s * .05)
    p.setPen(_pen(c, s, 1.9))
    p.drawLine(QPointF(s * .5, s * .46), QPointF(s * .5, s * .69))


def _icon_logo(p, s, c):
    path = QPainterPath()
    path.moveTo(s * .5, s * .08)
    path.quadTo(QPointF(s * .57, s * .43), QPointF(s * .92, s * .5))
    path.quadTo(QPointF(s * .57, s * .57), QPointF(s * .5, s * .92))
    path.quadTo(QPointF(s * .43, s * .57), QPointF(s * .08, s * .5))
    path.quadTo(QPointF(s * .43, s * .43), QPointF(s * .5, s * .08))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawPath(path)


def _icon_eye(p, s, c):
    p.setPen(_pen(c, s, 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    path = QPainterPath()
    path.moveTo(s * .1, s * .5)
    path.quadTo(QPointF(s * .5, s * .17), QPointF(s * .9, s * .5))
    path.quadTo(QPointF(s * .5, s * .83), QPointF(s * .1, s * .5))
    p.drawPath(path)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    p.drawEllipse(QPointF(s * .5, s * .5), s * .11, s * .11)


def _icon_eye_off(p, s, c):
    _icon_eye(p, s, c)
    p.setPen(_pen(c, s, 1.9))
    p.drawLine(QPointF(s * .19, s * .81), QPointF(s * .81, s * .19))


def _icon_dots(p, s, c):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))
    for x in (.29, .5, .71):
        p.drawEllipse(QPointF(s * x, s * .5), s * .07, s * .07)


def _icon_sparkles(p, s, c):
    """✨ 四角星火花图标（用于 Skill @ 联想）。"""
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))

    def _star(cx, cy, rx, ry):
        poly = QPolygonF([QPointF(cx, cy - ry), QPointF(cx + rx, cy),
                          QPointF(cx, cy + ry), QPointF(cx - rx, cy)])
        p.drawPolygon(poly)

    _star(s * .3, s * .27, s * .11, s * .17)
    _star(s * .68, s * .62, s * .14, s * .21)
    _star(s * .68, s * .21, s * .05, s * .08)


_ICON_PAINTERS = {
    "plus": _icon_plus, "search": _icon_search, "send": _icon_send,
    "stop": _icon_stop, "upload": _icon_upload, "download": _icon_download,
    "export": _icon_download, "terminal": _icon_terminal, "trash": _icon_trash,
    "refresh": _icon_refresh, "copy": _icon_copy, "check": _icon_check,
    "chevron_down": _icon_chevron_down, "chevron_up": _icon_chevron_up,
    "chevron_right": _icon_chevron_right, "x": _icon_x, "sun": _icon_sun,
    "moon": _icon_moon, "panel": _icon_panel, "settings": _icon_settings,
    "pencil": _icon_pencil, "paperclip": _icon_paperclip, "bot": _icon_bot,
    "user": _icon_user, "info": _icon_info, "logo": _icon_logo,
    "eye": _icon_eye, "eye_off": _icon_eye_off, "dots": _icon_dots,
    "sparkles": _icon_sparkles,
}


def render_icon_pixmap(name: str, color: str, size: int = 20) -> QPixmap:
    """按设计尺寸绘制图标（自动适配设备像素比，无外部资源）。"""
    painter_fn = _ICON_PAINTERS.get(name)
    app = QApplication.instance()
    scale = float(app.devicePixelRatio()) if app is not None else 1.0
    pm = QPixmap(max(1, int(size * scale)), max(1, int(size * scale)))
    pm.setDevicePixelRatio(scale)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    try:
        if painter_fn is not None:
            painter_fn(p, float(size), QColor(color))
    finally:
        p.end()
    return pm


# ============================================================ 主题管理器
class ThemeManager(QObject):
    """全局主题单例：设计令牌 + QSS + Fusion 调色板 + 图标 + 订阅热切换。"""

    changed = Signal(str, str)          # (theme, accent)

    _instance: Optional["ThemeManager"] = None

    def __init__(self) -> None:
        super().__init__()
        self._theme = "dark"
        self._accent = "violet"
        self._tokens = build_tokens(self._theme, self._accent)
        self._icon_cache: Dict[Tuple[str, str, int], QIcon] = {}
        self._subscribers: List[Callable[[], None]] = []

    @classmethod
    def instance(cls) -> "ThemeManager":
        if cls._instance is None:
            cls._instance = ThemeManager()
        return cls._instance

    # ---------------- 状态 ----------------
    @property
    def theme(self) -> str:
        return self._theme

    @property
    def accent(self) -> str:
        return self._accent

    @property
    def tokens(self) -> Dict[str, str]:
        return self._tokens

    @property
    def is_dark(self) -> bool:
        return self._theme == "dark"

    def color(self, key: str, fallback: str = "#888888") -> str:
        return self._tokens.get(key, fallback)

    # ---------------- 切换 / 应用 ----------------
    def set_theme(self, theme: Optional[str] = None,
                  accent: Optional[str] = None) -> None:
        changed = False
        if theme and theme in _THEMES and theme != self._theme:
            self._theme = theme
            changed = True
        if accent and accent in _ACCENTS and accent != self._accent:
            self._accent = accent
            changed = True
        if not changed:
            return
        self._tokens = build_tokens(self._theme, self._accent)
        self._icon_cache.clear()
        self.apply()
        self.changed.emit(self._theme, self._accent)
        for callback in list(self._subscribers):
            try:
                callback()
            except Exception as exc:                      # noqa: BLE001
                print(f"[theme] 订阅者刷新失败: {exc}")

    def toggle_theme(self) -> None:
        self.set_theme(theme="light" if self.is_dark else "dark")

    def apply(self) -> None:
        """把当前主题应用到 QApplication（Fusion + palette + QSS）。"""
        app = QApplication.instance()
        if app is None:
            return
        app.setStyle("Fusion")
        app.setPalette(build_palette(self._tokens))
        app.setStyleSheet(build_qss(self._tokens))

    # ---------------- 订阅 ----------------
    def subscribe(self, callback: Callable[[], None]) -> Callable[[], None]:
        """注册主题变化回调（无参函数），返回该回调以便反注册。"""
        if callback not in self._subscribers:
            self._subscribers.append(callback)
        return callback

    def unsubscribe(self, callback: Callable[[], None]) -> None:
        if callback in self._subscribers:
            self._subscribers.remove(callback)

    # ---------------- 图标 ----------------
    def icon(self, name: str, size: int = 20,
             color: Optional[str] = None) -> QIcon:
        """返回按当前主题着色的矢量图标（带缓存）。"""
        color = color or self._tokens["text_muted"]
        key = (name, color, size)
        cached = self._icon_cache.get(key)
        if cached is None:
            cached = QIcon(render_icon_pixmap(name, color, size))
            self._icon_cache[key] = cached
        return cached

    def status_dot(self, color: str, size: int = 10) -> QPixmap:
        """圆形状态点（连接状态指示）。"""
        app = QApplication.instance()
        scale = float(app.devicePixelRatio()) if app is not None else 1.0
        pm = QPixmap(max(1, int(size * scale)), max(1, int(size * scale)))
        pm.setDevicePixelRatio(scale)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(color)))
        p.drawEllipse(QPointF(size / 2, size / 2), size / 2 - 1, size / 2 - 1)
        p.end()
        return pm


# ============================================================ 模块级快捷方式
def theme_manager() -> ThemeManager:
    return ThemeManager.instance()


def icon(name: str, size: int = 20, color: Optional[str] = None) -> QIcon:
    return ThemeManager.instance().icon(name, size, color)


def color(key: str, fallback: str = "#888888") -> str:
    return ThemeManager.instance().color(key, fallback)


def restyle(widget: QWidget) -> None:
    """动态属性变化后强制 QSS 重新生效。"""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def set_pill(label, text: str, state: str = "") -> None:
    """更新状态药丸 QLabel（objectName=pill / termPill）的文本与状态色。"""
    label.setText(text)
    label.setProperty("state", state)
    restyle(label)


def make_pill(text: str = "", state: str = "", object_name: str = "pill"):
    """创建状态药丸 QLabel。"""
    from PySide6.QtWidgets import QLabel
    label = QLabel(text)
    label.setObjectName(object_name)
    label.setProperty("state", state)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def make_icon_button(name: str, tooltip: str = "", size: int = 18,
                     object_name: str = "iconButton",
                     color_key: str = "text_muted", checkable: bool = False):
    """创建统一风格的图标按钮（登记元数据供主题热切换重绘）。"""
    from PySide6.QtWidgets import QPushButton
    tm = ThemeManager.instance()
    btn = QPushButton()
    btn.setObjectName(object_name)
    if tooltip:
        btn.setToolTip(tooltip)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setIcon(tm.icon(name, size, tm.color(color_key)))
    btn.setIconSize(QSize(size, size))
    btn.setCheckable(checkable)
    btn._theme_icon = (name, size, color_key)   # noqa: SLF001
    return btn


def refresh_themed_icons(widget: QWidget) -> None:
    """递归刷新子树上所有 make_icon_button 创建的图标（主题切换时调用）。"""
    from PySide6.QtWidgets import QAbstractButton
    tm = ThemeManager.instance()
    for btn in widget.findChildren(QAbstractButton):
        meta = getattr(btn, "_theme_icon", None)
        if meta:
            name, size, color_key = meta
            btn.setIcon(tm.icon(name, size, tm.color(color_key)))


def markdown_css(tk: Optional[Dict[str, str]] = None) -> str:
    """QTextBrowser 渲染 Markdown 时的默认样式表（代码块/引用/表格/链接）。"""
    tk = tk or ThemeManager.instance().tokens
    mono = ", ".join(MONO_FAMILIES)
    return f"""
body {{ font-size: 13.5px; color: {tk['text']}; }}
p {{ margin: 4px 0; line-height: 155%; }}
h1 {{ font-size: 19px; margin: 12px 0 6px 0; color: {tk['text']}; }}
h2 {{ font-size: 17px; margin: 10px 0 5px 0; color: {tk['text']}; }}
h3 {{ font-size: 15px; margin: 8px 0 4px 0; color: {tk['text']}; }}
h4 {{ font-size: 14px; margin: 6px 0 3px 0; color: {tk['text']}; }}
a {{ color: {tk['accent']}; text-decoration: none; }}
code {{
    background-color: {tk['code_bg']}; color: {tk['code_text']};
    font-family: {mono}; font-size: 12px;
}}
pre {{
    background-color: {tk['code_bg']}; color: {tk['code_text']};
    font-family: {mono}; font-size: 12px; padding: 10px;
}}
blockquote {{
    color: {tk['text_muted']}; background-color: {tk['surface2']};
    margin: 6px 0; padding: 4px 10px;
}}
table {{ border-collapse: collapse; margin: 6px 0; }}
th, td {{ border: 1px solid {tk['border_strong']}; padding: 4px 10px; }}
th {{ background-color: {tk['surface2']}; font-weight: 600; }}
ul, ol {{ margin: 4px 0; padding-left: 22px; }}
li {{ margin: 2px 0; }}
hr {{ background-color: {tk['border']}; }}
"""









