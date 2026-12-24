"""通用界面组件：卡片、统计卡、地区选择器、日志视图、可排序表格项。"""
from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QSizePolicy,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.region import RegionQuery
from app.utils.helpers import now_iso


class Card(QFrame):
    def __init__(self, parent: QWidget | None = None, padding: int = 16) -> None:
        super().__init__(parent)
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(padding, padding, padding, padding)
        self.body.setSpacing(6)


class StatCard(Card):
    def __init__(self, title: str, value: str = "-", hint: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent, padding=14)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("statLabel")
        self.value_label = QLabel(value)
        self.value_label.setObjectName("statValue")
        self.value_label.setWordWrap(True)
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName("statHint")
        self.hint_label.setWordWrap(True)
        self.body.addWidget(self.title_label)
        self.body.addWidget(self.value_label)
        self.body.addWidget(self.hint_label)
        self.setMinimumHeight(98)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)

    def set_value(self, value: str) -> None:
        self.value_label.setText(value or "-")

    def set_hint(self, hint: str) -> None:
        self.hint_label.setText(hint or "")


class NumericItem(QTableWidgetItem):
    """按数值排序的表格项。"""

    def __init__(self, text: str, value: Any = None) -> None:
        super().__init__(text)
        self._value = value
        self.setFlags(self.flags() & ~Qt.ItemIsEditable)

    def __lt__(self, other: QTableWidgetItem) -> bool:  # type: ignore[override]
        if isinstance(other, NumericItem):
            try:
                return float(self._value) < float(other._value)
            except (TypeError, ValueError):
                return super().__lt__(other)
        return super().__lt__(other)


def make_item(text: str | None, tooltip: str | None = None, color: str | None = None) -> QTableWidgetItem:
    item = QTableWidgetItem(text if text is not None else "-")
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    if tooltip:
        item.setToolTip(tooltip)
    if color:
        item.setForeground(QColor(color))
    return item


class RegionPicker(QWidget):
    """国家 / 省 / 市 / 区县 四级选择（可编辑，留空表示不限）。"""

    LEVELS = ("国家", "省份", "城市", "区县")

    def __init__(self, parent: QWidget | None = None, with_labels: bool = True) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.combos: list[QComboBox] = []
        for label in self.LEVELS:
            if with_labels:
                tag = QLabel(label)
                tag.setObjectName("muted")
                layout.addWidget(tag)
            combo = QComboBox()
            combo.setEditable(True)
            combo.setMinimumWidth(96)
            combo.addItem("")
            layout.addWidget(combo, 1)
            self.combos.append(combo)
        self.set_placeholder("不限")

    def set_placeholder(self, text: str) -> None:
        for combo in self.combos:
            combo.lineEdit().setPlaceholderText(text) if combo.lineEdit() else None

    def populate(self, countries: list[str], provinces: list[str],
                 cities: list[str], districts: list[str]) -> None:
        for combo, values in zip(self.combos, (countries, provinces, cities, districts)):
            current = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItem("")
            for value in values:
                if value:
                    combo.addItem(value)
            combo.setCurrentText(current)
            combo.blockSignals(False)

    def query(self) -> RegionQuery:
        texts = [combo.currentText().strip() for combo in self.combos]
        return RegionQuery(*(t or None for t in texts))

    def set_query(self, query: RegionQuery) -> None:
        for combo, value in zip(self.combos, (query.country, query.province, query.city, query.district)):
            combo.setCurrentText(value or "")

    def clear(self) -> None:
        for combo in self.combos:
            combo.setCurrentText("")


class LogView(QPlainTextEdit):
    COLORS = {
        "info": "#9FB0C6",
        "success": "#4ADE80",
        "warning": "#FBBF24",
        "error": "#F87171",
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("logView")
        self.setReadOnly(True)
        self.setMaximumBlockCount(2000)
        self.setPlaceholderText("运行日志会显示在这里…")

    def append_line(self, message: str, level: str = "info") -> None:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance()
        light = bool(app and app.property("theme") == "light")
        palette = {
            "info": "#475569", "success": "#15803D", "warning": "#B45309", "error": "#B91C1C",
        } if light else self.COLORS
        color = palette.get(level, palette["info"])
        stamp = now_iso().split(" ")[1]
        stamp_color = "#94A3B8" if light else "#5B6576"
        text = f'<span style="color:{stamp_color}">[{stamp}]</span> <span style="color:{color}">{message}</span>'
        self.appendHtml(text)
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        left = QVBoxLayout()
        left.setSpacing(2)
        self.title_label = QLabel(title)
        self.title_label.setObjectName("pageHeader")
        self.sub_label = QLabel(subtitle)
        self.sub_label.setObjectName("pageSub")
        self.sub_label.setWordWrap(True)
        left.addWidget(self.title_label)
        left.addWidget(self.sub_label)
        layout.addLayout(left, 1)


def bold(text: str) -> str:
    return f"<b>{text}</b>"


def small_font(widget: QWidget, size: int = 11) -> None:
    font = widget.font()
    font.setPointSize(size)
    widget.setFont(font)
