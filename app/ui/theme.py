"""界面主题：Fusion 风格 + 深色/浅色调色板 + QSS。"""
from __future__ import annotations

import logging
import re

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication

from app.config import STYLES_PATH

logger = logging.getLogger(__name__)

# 深色 QSS 中出现的颜色 → 浅色主题替换色。按最长优先替换，避免子串误伤。
LIGHT_MAP: dict[str, str] = {
    "#0F1115": "#F4F6FA",
    "#12151C": "#FFFFFF",
    "#12161D": "#FFFFFF",
    "#10141B": "#FFFFFF",
    "#161A22": "#FFFFFF",
    "#141922": "#F7F9FC",
    "#171C25": "#EEF2F7",
    "#1C2330": "#F1F5F9",
    "#232C3C": "#E8EDF5",
    "#182130": "#E2E8F0",
    "#2A3342": "#CBD5E1",
    "#242B39": "#DDE3EC",
    "#232A38": "#DDE3EC",
    "#1E2430": "#E2E8F0",
    "#1A2029": "#E2E8F0",
    "#1F2633": "#DDE3EC",
    "#0D1117": "#FFFFFF",
    "#E6EAF2": "#1F2937",
    "#F3F6FC": "#0F172A",
    "#DDE4EF": "#1F2937",
    "#C9D2E0": "#334155",
    "#B9C4D4": "#334155",
    "#A9B4C6": "#475569",
    "#9AA6B8": "#475569",
    "#8892A4": "#64748B",
    "#6F7B90": "#64748B",
    "#6B7585": "#94A3B8",
    "#5B6576": "#94A3B8",
    "#1E2A3E": "#DBEAFE",
    "#123524": "#DCFCE7",
    "#1E5C3C": "#86EFAC",
    "#4ADE80": "#15803D",
    "#3A2A12": "#FEF3C7",
    "#6B4A12": "#FCD34D",
    "#FBBF24": "#B45309",
    "#3A1717": "#FEE2E2",
    "#6B2323": "#FCA5A5",
    "#F87171": "#B91C1C",
    "#FCA5A5": "#B91C1C",
    "#7F1D1D": "#FCA5A5",
    "#4A1C1C": "#FECACA",
    "#3A475C": "#94A3B8",
    "#2563EB": "#2563EB",
    "#3B82F6": "#2563EB",
}
# 浅色下选择背景变浅蓝，选中文字要用深色
LIGHT_SELECTION_TEXT = "#0F172A"


def _light_qss(qss: str) -> str:
    for old in sorted(LIGHT_MAP, key=len, reverse=True):
        qss = qss.replace(old, LIGHT_MAP[old])
    # 选中项/日志文字：白字在浅蓝背景上不可读
    qss = qss.replace("selection-color: #FFFFFF;", f"selection-color: {LIGHT_SELECTION_TEXT};")
    qss = qss.replace("color: #FFFFFF;\n    font-weight: 600;", "color: #FFFFFF;\n    font-weight: 600;")
    return qss


def apply_theme(app: QApplication, theme: str = "dark") -> None:
    theme = "light" if str(theme).lower() == "light" else "dark"
    app.setProperty("theme", theme)
    app.setStyle("Fusion")
    font = QFont("Microsoft YaHei UI", 9)
    font.setHintingPreference(QFont.PreferFullHinting)
    app.setFont(font)

    palette = QPalette()
    if theme == "light":
        colors = {
            QPalette.Window: "#F4F6FA", QPalette.WindowText: "#1F2937",
            QPalette.Base: "#FFFFFF", QPalette.AlternateBase: "#F7F9FC",
            QPalette.Text: "#1F2937", QPalette.Button: "#F1F5F9",
            QPalette.ButtonText: "#1F2937", QPalette.Highlight: "#2563EB",
            QPalette.HighlightedText: "#FFFFFF", QPalette.ToolTipBase: "#FFFFFF",
            QPalette.ToolTipText: "#1F2937", QPalette.PlaceholderText: "#94A3B8",
        }
    else:
        colors = {
            QPalette.Window: "#0F1115", QPalette.WindowText: "#E6EAF2",
            QPalette.Base: "#12161D", QPalette.AlternateBase: "#141922",
            QPalette.Text: "#E6EAF2", QPalette.Button: "#1C2330",
            QPalette.ButtonText: "#E6EAF2", QPalette.Highlight: "#2563EB",
            QPalette.HighlightedText: "#FFFFFF", QPalette.ToolTipBase: "#1C2330",
            QPalette.ToolTipText: "#E6EAF2", QPalette.PlaceholderText: "#6B7585",
        }
    for role, value in colors.items():
        palette.setColor(role, QColor(value))
    app.setPalette(palette)

    try:
        qss = STYLES_PATH.read_text(encoding="utf-8")
        if theme == "light":
            qss = _light_qss(qss)
        app.setStyleSheet(qss)
    except OSError:
        logger.warning("样式文件缺失：%s", STYLES_PATH)
