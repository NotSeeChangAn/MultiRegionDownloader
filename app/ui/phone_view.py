"""手机屏幕视图：在本机窗口里画出一部安卓手机的样子。

这里画的是界面预览：机身、状态栏、桌面、设置页都由程序自绘，
机型与硬件参数每次打开随机生成，只用于本机展示，不参与代理下载、
安装测试，也不会上报给任何服务器。
"""
from __future__ import annotations

import random
from datetime import datetime

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (QBrush, QColor, QFont, QLinearGradient, QPainter,
                           QPainterPath, QPen, QRegion)
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QStackedWidget,
                               QVBoxLayout, QWidget)

SHELL_W = 380
SHELL_H = 792
SCREEN_INSET = 11
SCREEN_RADIUS = 26

TEXT = "#FFFFFF"
MUTED = "#8C96A8"
DIM = "#5C6675"

# ---------------------------------------------------------------- 设备库
DEVICES = (
    {"brand": "Xiaomi", "brand_cn": "小米", "model": "23127PN0CC", "name": "小米 14",
     "android": "14", "sdk": 34, "os": "HyperOS 1.0.3", "w": 1200, "h": 2670, "dpi": 460,
     "soc": "高通 骁龙 8 Gen 3", "cores": 8, "ram": 12, "storage": 512,
     "battery": 4610, "wall": ("#1F3B73", "#0B1020")},
    {"brand": "Xiaomi", "brand_cn": "小米", "model": "23113RKC6C", "name": "Redmi K70",
     "android": "14", "sdk": 34, "os": "HyperOS 1.0.2", "w": 1440, "h": 3200, "dpi": 526,
     "soc": "高通 骁龙 8 Gen 2", "cores": 8, "ram": 16, "storage": 1024,
     "battery": 5000, "wall": ("#4A2E6B", "#120A1F")},
    {"brand": "HUAWEI", "brand_cn": "华为", "model": "ALN-AL00", "name": "华为 Mate 60 Pro",
     "android": "12", "sdk": 32, "os": "HarmonyOS 4.2.0", "w": 1260, "h": 2720, "dpi": 455,
     "soc": "海思 麒麟 9000s", "cores": 12, "ram": 12, "storage": 512,
     "battery": 5000, "wall": ("#26404F", "#0A1418")},
    {"brand": "HONOR", "brand_cn": "荣耀", "model": "BVL-AN00", "name": "荣耀 Magic6",
     "android": "14", "sdk": 34, "os": "MagicOS 8.0", "w": 1264, "h": 2800, "dpi": 453,
     "soc": "高通 骁龙 8 Gen 3", "cores": 8, "ram": 12, "storage": 256,
     "battery": 5450, "wall": ("#123D3A", "#06100F")},
    {"brand": "OPPO", "brand_cn": "OPPO", "model": "PJD110", "name": "OPPO Find X7",
     "android": "14", "sdk": 34, "os": "ColorOS 14.0", "w": 1264, "h": 2780, "dpi": 450,
     "soc": "联发科 天玑 9300", "cores": 8, "ram": 16, "storage": 512,
     "battery": 5000, "wall": ("#3A2A18", "#120C06")},
    {"brand": "vivo", "brand_cn": "vivo", "model": "V2309A", "name": "vivo X100",
     "android": "14", "sdk": 34, "os": "OriginOS 4", "w": 1260, "h": 2800, "dpi": 453,
     "soc": "联发科 天玑 9300", "cores": 8, "ram": 12, "storage": 256,
     "battery": 5000, "wall": ("#2B1C4F", "#0A0714")},
    {"brand": "OnePlus", "brand_cn": "一加", "model": "PJD110", "name": "一加 12",
     "android": "14", "sdk": 34, "os": "ColorOS 14.0", "w": 1440, "h": 3168, "dpi": 510,
     "soc": "高通 骁龙 8 Gen 3", "cores": 8, "ram": 16, "storage": 1024,
     "battery": 5400, "wall": ("#17323F", "#070F13")},
    {"brand": "samsung", "brand_cn": "三星", "model": "SM-S9210", "name": "Galaxy S24",
     "android": "14", "sdk": 34, "os": "One UI 6.1", "w": 1080, "h": 2340, "dpi": 416,
     "soc": "高通 骁龙 8 Gen 3", "cores": 8, "ram": 8, "storage": 256,
     "battery": 4000, "wall": ("#1E2A44", "#080B12")},
    {"brand": "realme", "brand_cn": "真我", "model": "RMX3820", "name": "真我 GT5",
     "android": "14", "sdk": 34, "os": "realme UI 5.0", "w": 1240, "h": 2772, "dpi": 450,
     "soc": "高通 骁龙 8 Gen 2", "cores": 8, "ram": 16, "storage": 512,
     "battery": 4600, "wall": ("#3B1B24", "#12070A")},
    {"brand": "iQOO", "brand_cn": "iQOO", "model": "V2307A", "name": "iQOO 12",
     "android": "14", "sdk": 34, "os": "OriginOS 4", "w": 1260, "h": 2800, "dpi": 453,
     "soc": "高通 骁龙 8 Gen 3", "cores": 8, "ram": 12, "storage": 256,
     "battery": 5000, "wall": ("#212B52", "#080B18")},
)

CARRIERS = ("中国移动", "中国联通", "中国电信")

# ---------------------------------------------------------------- 桌面图标
APPS = (
    ("phone", "电话", "#22C55E", "#15803D"),
    ("message", "信息", "#3B82F6", "#1D4ED8"),
    ("camera", "相机", "#64748B", "#334155"),
    ("gallery", "图库", "#F472B6", "#BE185D"),
    ("browser", "浏览器", "#38BDF8", "#0369A1"),
    ("store", "应用商店", "#FBBF24", "#B45309"),
    ("file", "文件管理", "#A78BFA", "#6D28D9"),
    ("calc", "计算器", "#F97316", "#C2410C"),
    ("clock", "时钟", "#0EA5E9", "#0C4A6E"),
    ("map", "地图", "#34D399", "#047857"),
    ("music", "音乐", "#FB7185", "#9F1239"),
    ("settings", "设置", "#94A3B8", "#475569"),
)
DOCK_APPS = (
    ("message", "信息", "#3B82F6", "#1D4ED8"),
    ("browser", "浏览器", "#38BDF8", "#0369A1"),
    ("camera", "相机", "#64748B", "#334155"),
    ("phone", "电话", "#22C55E", "#15803D"),
)


def _hex_id(length: int) -> str:
    return "".join(random.choice("0123456789abcdef") for _ in range(length))


def _serial() -> str:
    head = random.choice(("R58M", "4C7N", "X9K2", "8A3D", "M7QF"))
    body = "".join(random.choice("0123456789ABCDEF") for _ in range(7))
    return head + body


def storage_text(gb: int) -> str:
    return f"{gb // 1024} TB" if gb >= 1024 else f"{gb} GB"


def make_profile(previous: dict | None = None) -> dict:
    """生成一台“设备”：机型来自设备库，硬件细节每次重新随机。"""
    for _ in range(8):
        device = dict(random.choice(DEVICES))
        if not previous or device["name"] != previous.get("name"):
            break
    ram_options = [device["ram"]] + [v for v in (8, 12, 16) if v != device["ram"]]
    device["ram"] = random.choice(ram_options) if random.random() < 0.35 else device["ram"]
    device["storage"] = random.choice([device["storage"], 128, 256, 512, 1024])
    device["serial"] = _serial()
    device["android_id"] = _hex_id(16)
    device["build"] = (f"{device['brand'].upper()[:4]}.{random.randint(240000, 249999)}."
                       f"{random.randint(10, 99)}")
    device["patch"] = f"2024-0{random.randint(1, 9)}-05"
    device["battery_level"] = random.randint(38, 96)
    device["carrier"] = random.choice(CARRIERS)
    device["nickname"] = f"{device['brand_cn']} {device['name'].replace(device['brand_cn'], '').strip() or '设备'}"
    device["device_name"] = f"{device['brand_cn']}-{device['model'][-4:]}"
    return device


# ---------------------------------------------------------------- 绘制辅助
def _paint_glyph(p: QPainter, kind: str, rect: QRectF, color: QColor) -> None:
    """在图标底板上画一个简单的白色图形。"""
    p.save()
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    cx, cy = rect.center().x(), rect.center().y()
    s = rect.width()
    if kind == "phone":
        p.drawRoundedRect(QRectF(cx - s * 0.16, cy - s * 0.28, s * 0.32, s * 0.56), s * 0.09, s * 0.09)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawRoundedRect(QRectF(cx - s * 0.09, cy - s * 0.2, s * 0.18, s * 0.34), s * 0.04, s * 0.04)
    elif kind == "message":
        p.drawRoundedRect(QRectF(cx - s * 0.3, cy - s * 0.24, s * 0.6, s * 0.4), s * 0.1, s * 0.1)
        path = QPainterPath()
        path.moveTo(cx - s * 0.12, cy + s * 0.14)
        path.lineTo(cx - s * 0.16, cy + s * 0.3)
        path.lineTo(cx + s * 0.02, cy + s * 0.14)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "camera":
        p.drawRoundedRect(QRectF(cx - s * 0.3, cy - s * 0.2, s * 0.6, s * 0.44), s * 0.09, s * 0.09)
        p.drawRoundedRect(QRectF(cx - s * 0.12, cy - s * 0.28, s * 0.24, s * 0.1), s * 0.03, s * 0.03)
        p.setBrush(QColor(0, 0, 0, 80))
        p.drawEllipse(QPointF(cx, cy + s * 0.02), s * 0.11, s * 0.11)
    elif kind == "gallery":
        p.drawRoundedRect(QRectF(cx - s * 0.3, cy - s * 0.24, s * 0.6, s * 0.48), s * 0.08, s * 0.08)
        p.setBrush(QColor(0, 0, 0, 70))
        path = QPainterPath()
        path.moveTo(cx - s * 0.22, cy + s * 0.18)
        path.lineTo(cx - s * 0.05, cy - s * 0.02)
        path.lineTo(cx + s * 0.06, cy + s * 0.1)
        path.lineTo(cx + s * 0.16, cy - s * 0.06)
        path.lineTo(cx + s * 0.24, cy + s * 0.18)
        path.closeSubpath()
        p.drawPath(path)
        p.drawEllipse(QPointF(cx + s * 0.16, cy - s * 0.13), s * 0.05, s * 0.05)
    elif kind == "browser":
        p.setBrush(Qt.NoBrush)
        pen = QPen(color)
        pen.setWidthF(s * 0.07)
        p.setPen(pen)
        p.drawEllipse(QPointF(cx, cy), s * 0.28, s * 0.28)
        p.drawEllipse(QPointF(cx, cy), s * 0.12, s * 0.28)
        p.drawLine(QPointF(cx - s * 0.28, cy), QPointF(cx + s * 0.28, cy))
    elif kind == "store":
        p.drawRoundedRect(QRectF(cx - s * 0.26, cy - s * 0.14, s * 0.52, s * 0.42), s * 0.07, s * 0.07)
        p.setBrush(Qt.NoBrush)
        pen = QPen(color)
        pen.setWidthF(s * 0.06)
        p.setPen(pen)
        p.drawArc(QRectF(cx - s * 0.12, cy - s * 0.3, s * 0.24, s * 0.24), 0, 180 * 16)
    elif kind == "file":
        path = QPainterPath()
        path.moveTo(cx - s * 0.3, cy - s * 0.16)
        path.lineTo(cx - s * 0.12, cy - s * 0.16)
        path.lineTo(cx - s * 0.05, cy - s * 0.26)
        path.lineTo(cx + s * 0.3, cy - s * 0.26)
        path.lineTo(cx + s * 0.3, cy + s * 0.24)
        path.lineTo(cx - s * 0.3, cy + s * 0.24)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "calc":
        p.drawRoundedRect(QRectF(cx - s * 0.24, cy - s * 0.3, s * 0.48, s * 0.6), s * 0.07, s * 0.07)
        p.setBrush(QColor(0, 0, 0, 80))
        for row in range(3):
            for col in range(3):
                p.drawEllipse(QPointF(cx - s * 0.12 + col * s * 0.12,
                                      cy - s * 0.06 + row * s * 0.13), s * 0.03, s * 0.03)
    elif kind == "clock":
        p.setBrush(Qt.NoBrush)
        pen = QPen(color)
        pen.setWidthF(s * 0.07)
        p.setPen(pen)
        p.drawEllipse(QPointF(cx, cy), s * 0.28, s * 0.28)
        p.drawLine(QPointF(cx, cy), QPointF(cx, cy - s * 0.16))
        p.drawLine(QPointF(cx, cy), QPointF(cx + s * 0.13, cy + s * 0.06))
    elif kind == "map":
        path = QPainterPath()
        path.moveTo(cx, cy + s * 0.3)
        path.cubicTo(cx - s * 0.3, cy - s * 0.02, cx - s * 0.2, cy - s * 0.3, cx, cy - s * 0.3)
        path.cubicTo(cx + s * 0.2, cy - s * 0.3, cx + s * 0.3, cy - s * 0.02, cx, cy + s * 0.3)
        p.drawPath(path)
        p.setBrush(QColor(0, 0, 0, 80))
        p.drawEllipse(QPointF(cx, cy - s * 0.08), s * 0.07, s * 0.07)
    elif kind == "music":
        p.setBrush(Qt.NoBrush)
        pen = QPen(color)
        pen.setWidthF(s * 0.06)
        p.setPen(pen)
        p.drawLine(QPointF(cx - s * 0.02, cy - s * 0.24), QPointF(cx - s * 0.02, cy + s * 0.12))
        p.drawLine(QPointF(cx + s * 0.2, cy - s * 0.3), QPointF(cx + s * 0.2, cy + s * 0.06))
        p.drawLine(QPointF(cx - s * 0.02, cy - s * 0.24), QPointF(cx + s * 0.2, cy - s * 0.3))
        p.setBrush(color)
        p.setPen(Qt.NoPen)
        p.drawEllipse(QPointF(cx - s * 0.06, cy + s * 0.16), s * 0.08, s * 0.06)
        p.drawEllipse(QPointF(cx + s * 0.16, cy + s * 0.1), s * 0.08, s * 0.06)
    else:  # settings
        p.setBrush(Qt.NoBrush)
        pen = QPen(color)
        pen.setWidthF(s * 0.07)
        p.setPen(pen)
        p.drawEllipse(QPointF(cx, cy), s * 0.13, s * 0.13)
        for k in range(8):
            import math
            ang = math.radians(k * 45)
            x1, y1 = cx + math.cos(ang) * s * 0.19, cy + math.sin(ang) * s * 0.19
            x2, y2 = cx + math.cos(ang) * s * 0.29, cy + math.sin(ang) * s * 0.29
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    p.restore()


class AppIcon(QWidget):
    """桌面图标：圆角底板 + 图形 + 名称。"""

    clicked = Signal(str)

    def __init__(self, key: str, label: str, color1: str, color2: str,
                 size: int = 76, icon: int = 52, parent=None) -> None:
        super().__init__(parent)
        self.key = key
        self.label = label
        self.c1 = QColor(color1)
        self.c2 = QColor(color2)
        self.icon_size = icon
        self.setFixedSize(size, size + 20)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.key)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        side = self.icon_size
        x = (self.width() - side) / 2
        rect = QRectF(x, 2, side, side)
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0, self.c1)
        grad.setColorAt(1, self.c2)
        shadow = QRectF(rect)
        shadow.translate(0, 2)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 70))
        p.drawRoundedRect(shadow, side * 0.28, side * 0.28)
        p.setBrush(QBrush(grad))
        p.drawRoundedRect(rect, side * 0.28, side * 0.28)
        _paint_glyph(p, self.key, rect.adjusted(side * 0.16, side * 0.16,
                                                -side * 0.16, -side * 0.16),
                     QColor(255, 255, 255, 235))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(11)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255, 225))
        p.drawText(QRectF(0, side + 2, self.width(), 18), Qt.AlignHCenter | Qt.AlignTop,
                   self.label)


class PhoneStatusBar(QWidget):
    def __init__(self, profile: dict, parent=None) -> None:
        super().__init__(parent)
        self.profile = profile
        self.setFixedHeight(34)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self._timer = QTimer(self)
        self._timer.setInterval(15000)
        self._timer.timeout.connect(self.update)
        self._timer.start()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(22, 0, 70, h), Qt.AlignVCenter | Qt.AlignLeft,
                   datetime.now().strftime("%H:%M"))

        bars = random.Random(self.profile["serial"]).randint(3, 4)
        base = w - 98
        p.setPen(Qt.NoPen)
        for i in range(4):
            bh = 3 + i * 2.6
            p.setBrush(QColor(TEXT) if i < bars else QColor(255, 255, 255, 90))
            p.drawRoundedRect(QRectF(base + i * 5, h / 2 + 5 - bh, 3, bh), 1, 1)

        wx = w - 66
        pen = QPen(QColor(TEXT))
        pen.setWidthF(1.6)
        pen.setCapStyle(Qt.RoundCap)
        p.setBrush(Qt.NoBrush)
        p.setPen(pen)
        for r in (10, 6.5):
            p.drawArc(QRectF(wx - r, h / 2 - 2 - r / 2, r * 2, r * 2), 45 * 16, 90 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(TEXT))
        p.drawEllipse(QPointF(wx, h / 2 + 5), 1.6, 1.6)

        bx, by = w - 40, h / 2 - 5
        p.setBrush(Qt.NoBrush)
        pen = QPen(QColor(255, 255, 255, 210))
        pen.setWidthF(1.2)
        p.setPen(pen)
        p.drawRoundedRect(QRectF(bx, by, 22, 11), 3, 3)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 210))
        p.drawRoundedRect(QRectF(bx + 22.5, by + 3.5, 2, 4), 1, 1)
        level = max(0.12, min(1.0, self.profile["battery_level"] / 100.0))
        p.setBrush(QColor("#4ADE80") if level > 0.3 else QColor("#FBBF24"))
        p.drawRoundedRect(QRectF(bx + 2, by + 2, 15 * level, 7), 2, 2)


class NavBar(QWidget):
    """安卓底部导航：返回 / 主页 / 最近任务。"""

    home_requested = Signal()
    back_requested = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(50)
        self.setCursor(Qt.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() != Qt.LeftButton:
            return
        third = self.width() / 3
        x = event.position().x()
        if x < third:
            self.back_requested.emit()
        elif x < third * 2:
            self.home_requested.emit()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height()
        color = QColor(255, 255, 255, 165)
        pen = QPen(color)
        pen.setWidthF(1.8)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        cx = w / 6
        p.drawLine(QPointF(cx + 5, h / 2 - 7), QPointF(cx - 3, h / 2))
        p.drawLine(QPointF(cx - 3, h / 2), QPointF(cx + 5, h / 2 + 7))
        p.drawEllipse(QPointF(w / 2, h / 2), 8, 8)
        p.drawRoundedRect(QRectF(w * 5 / 6 - 7, h / 2 - 7, 14, 14), 3, 3)


class HomeScreen(QWidget):
    """桌面：壁纸、时钟、图标网格、Dock。"""

    app_opened = Signal(str)

    def __init__(self, profile: dict, parent=None) -> None:
        super().__init__(parent)
        self.profile = profile
        self.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 46, 14, 0)
        lay.setSpacing(0)

        self.clock_box = QWidget()
        self.clock_box.setFixedHeight(112)
        self.clock_box.setStyleSheet("background: transparent;")
        lay.addWidget(self.clock_box)

        grid_host = QWidget()
        grid_host.setStyleSheet("background: transparent;")
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(0)
        grid.setVerticalSpacing(6)
        for index, (key, label, c1, c2) in enumerate(APPS):
            icon = AppIcon(key, label, c1, c2)
            icon.clicked.connect(self.app_opened.emit)
            grid.addWidget(icon, index // 4, index % 4, Qt.AlignHCenter | Qt.AlignTop)
        lay.addWidget(grid_host)
        lay.addStretch(1)

        dock = QWidget()
        dock.setFixedHeight(88)
        dock.setStyleSheet("background: transparent;")
        dock_layout = QHBoxLayout(dock)
        dock_layout.setContentsMargins(10, 4, 10, 4)
        dock_layout.setSpacing(6)
        for key, label, c1, c2 in DOCK_APPS:
            icon = AppIcon(key, "", c1, c2, size=64, icon=52)
            icon.clicked.connect(self.app_opened.emit)
            dock_layout.addWidget(icon, 0, Qt.AlignCenter)
        self.dock = dock
        lay.addWidget(dock)

    def set_clock_text(self) -> None:
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(self.rect())
        grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
        grad.setColorAt(0, QColor(self.profile["wall"][0]))
        grad.setColorAt(1, QColor(self.profile["wall"][1]))
        p.fillRect(rect, QBrush(grad))

        # 壁纸上的光斑
        glow = QLinearGradient(rect.width() * 0.1, 0, rect.width() * 0.9, rect.height() * 0.6)
        glow.setColorAt(0, QColor(255, 255, 255, 26))
        glow.setColorAt(1, QColor(255, 255, 255, 0))
        path = QPainterPath()
        path.addEllipse(QPointF(rect.width() * 0.22, rect.height() * 0.18), 210, 210)
        p.fillPath(path, QBrush(glow))
        path2 = QPainterPath()
        path2.addEllipse(QPointF(rect.width() * 0.85, rect.height() * 0.45), 180, 180)
        p.fillPath(path2, QBrush(QColor(255, 255, 255, 12)))

        # 时钟
        now = datetime.now()
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(58)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255, 235))
        p.drawText(QRectF(0, 52, rect.width(), 70), Qt.AlignHCenter | Qt.AlignVCenter,
                   now.strftime("%H:%M"))
        font2 = QFont("Microsoft YaHei UI")
        font2.setPixelSize(13)
        p.setFont(font2)
        p.setPen(QColor(255, 255, 255, 190))
        weekday = "一二三四五六日"[now.weekday()]
        p.drawText(QRectF(0, 118, rect.width(), 24), Qt.AlignHCenter | Qt.AlignVCenter,
                   f"{now.month} 月 {now.day} 日  星期{weekday}")

        # Dock 底
        dock_rect = self.dock.geometry().adjusted(4, 6, -4, -6)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255, 32))
        p.drawRoundedRect(QRectF(dock_rect), 26, 26)


class DeviceInfoScreen(QWidget):
    """设置 → 关于手机：列出当前这台设备的硬件参数。"""

    def __init__(self, profile: dict, parent=None) -> None:
        super().__init__(parent)
        self.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        header = QWidget()
        header.setFixedHeight(52)
        header.setStyleSheet("background: transparent;")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 0, 14, 0)
        back = QPushButton("‹")
        back.setFixedSize(34, 34)
        back.setCursor(Qt.PointingHandCursor)
        back.setStyleSheet(
            "QPushButton{background:transparent;border:none;color:#FFFFFF;"
            "font-size:26px;padding:0;}")
        self.btn_back = back
        hl.addWidget(back)
        title = QLabel("关于手机")
        title.setStyleSheet("color:#FFFFFF;font-size:16px;font-weight:600;background:transparent;")
        hl.addWidget(title)
        hl.addStretch(1)
        lay.addWidget(header)

        body = QWidget()
        body.setStyleSheet("background: #0C1116;")
        rows = QVBoxLayout(body)
        rows.setContentsMargins(0, 6, 0, 10)
        rows.setSpacing(0)
        self._fill(rows, profile)
        rows.addStretch(1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea{background:#0C1116;border:none;}"
            "QScrollBar:vertical{width:2px;background:transparent;}"
            "QScrollBar::handle:vertical{background:rgba(255,255,255,60);border-radius:1px;}"
            "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}")
        scroll.setWidget(body)
        lay.addWidget(scroll, 1)

    @staticmethod
    def _fill(rows: QVBoxLayout, p: dict) -> None:
        sections = (
            ("设备名称", p["device_name"]),
            ("型号", p["model"]),
            ("品牌", f"{p['brand_cn']}（{p['brand']}）"),
            ("系统版本", p["os"]),
            ("Android 版本", f"{p['android']}（API {p['sdk']}）"),
            ("安全补丁", p["patch"]),
            ("版本号", p["build"]),
            ("屏幕分辨率", f"{p['w']} × {p['h']}"),
            ("屏幕密度", f"{p['dpi']} dpi"),
            ("处理器", p["soc"]),
            ("CPU 核心数", f"{p['cores']} 核"),
            ("运行内存", f"{p['ram']} GB"),
            ("存储空间", storage_text(p["storage"])),
            ("电池容量", f"{p['battery']} mAh"),
            ("序列号", p["serial"]),
            ("Android ID", p["android_id"]),
            ("运营商", p["carrier"]),
        )
        for name, value in sections:
            row = QWidget()
            row.setFixedHeight(36)
            row.setStyleSheet("background: transparent;")
            rl = QHBoxLayout(row)
            rl.setContentsMargins(18, 0, 18, 0)
            left = QLabel(name)
            left.setStyleSheet(f"color:{MUTED};font-size:12px;background:transparent;")
            right = QLabel(str(value))
            right.setStyleSheet(f"color:{TEXT};font-size:12px;background:transparent;")
            right.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            right.setTextInteractionFlags(Qt.TextSelectableByMouse)
            rl.addWidget(left)
            rl.addStretch(1)
            rl.addWidget(right)
            rows.addWidget(row)
            line = QWidget()
            line.setFixedHeight(1)
            line.setStyleSheet("background: rgba(255,255,255,18);")
            wrap = QWidget()
            wrap.setStyleSheet("background: transparent;")
            wl = QVBoxLayout(wrap)
            wl.setContentsMargins(18, 0, 18, 0)
            wl.addWidget(line)
            rows.addWidget(wrap)


class Toast(QLabel):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setWordWrap(True)
        self.setStyleSheet(
            "background: rgba(0,0,0,170);color:#FFFFFF;border-radius:14px;"
            "font-size:12px;padding:8px 14px;")
        self.hide()
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

    def show_text(self, text: str) -> None:
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        if parent:
            self.move((parent.width() - self.width()) // 2,
                      parent.height() - self.height() - 80)
        self.show()
        self.raise_()
        self._timer.start(1800)


class PhoneScreen(QWidget):
    """屏幕内容：状态栏 + 桌面 / 设置页 + 导航栏。"""

    def __init__(self, profile: dict, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("phoneScreen")
        self.setStyleSheet("QWidget#phoneScreen{background:#07090C;}")
        self.profile = profile
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        self.status = PhoneStatusBar(profile)
        lay.addWidget(self.status)

        self.stack = QStackedWidget()
        self.home = HomeScreen(profile)
        self.info = DeviceInfoScreen(profile)
        self.stack.addWidget(self.home)
        self.stack.addWidget(self.info)
        lay.addWidget(self.stack, 1)

        self.nav = NavBar()
        lay.addWidget(self.nav)

        self.toast = Toast(self)
        self.home.app_opened.connect(self._on_app)
        self.info.btn_back.clicked.connect(self.go_home)
        self.nav.home_requested.connect(self.go_home)
        self.nav.back_requested.connect(self.go_back)

    def _on_app(self, key: str) -> None:
        if key == "settings":
            self.stack.setCurrentWidget(self.info)
            return
        self.toast.show_text("这是手机界面预览，未安装该应用")

    def go_home(self) -> None:
        self.stack.setCurrentWidget(self.home)

    def go_back(self) -> None:
        if self.stack.currentWidget() is self.info:
            self.go_home()
        else:
            self.toast.show_text("已经在桌面")


class PhoneShell(QWidget):
    """手机外壳：金属边框、刘海、侧键，内部装屏幕。"""

    def __init__(self, profile: dict, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(SHELL_W, SHELL_H)
        self.screen = PhoneScreen(profile, self)
        self._layout_screen()

    def _layout_screen(self) -> None:
        inset = SCREEN_INSET
        self.screen.setGeometry(inset, inset, self.width() - inset * 2,
                                self.height() - inset * 2)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.screen.geometry()), SCREEN_RADIUS, SCREEN_RADIUS)
        self.screen.setMask(QRegion(path.toFillPolygon().toPolygon()))

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        body = QRectF(1, 1, self.width() - 2, self.height() - 2)
        grad = QLinearGradient(0, 0, self.width(), self.height())
        grad.setColorAt(0, QColor("#5A6573"))
        grad.setColorAt(0.28, QColor("#262C35"))
        grad.setColorAt(0.62, QColor("#15191F"))
        grad.setColorAt(1, QColor("#3E4652"))
        path = QPainterPath()
        path.addRoundedRect(body, 42, 42)
        p.setPen(Qt.NoPen)
        p.setBrush(QBrush(grad))
        p.drawPath(path)
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(QColor("#0A0D11"), 1.5))
        p.drawPath(path)

        # 侧键
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#2C343E"))
        p.drawRoundedRect(QRectF(self.width() - 2, 168, 3.5, 52), 1.5, 1.5)
        p.drawRoundedRect(QRectF(self.width() - 2, 236, 3.5, 86), 1.5, 1.5)
        p.drawRoundedRect(QRectF(-1.5, 214, 3.5, 60), 1.5, 1.5)

        # 刘海与摄像头
        notch = QRectF(self.width() / 2 - 52, SCREEN_INSET, 104, 24)
        p.setBrush(QColor("#04060A"))
        p.drawRoundedRect(notch, 12, 12)
        p.setBrush(QColor("#0E1A26"))
        p.drawEllipse(QPointF(self.width() / 2 + 33, SCREEN_INSET + 12), 3.8, 3.8)


class PhoneWindow(QDialog):
    """独立的手机预览窗口：左侧设备信息，右侧手机屏幕。"""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("手机屏幕 · 模拟设备")
        self.setModal(False)
        screen = QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None
        width = min(1080, int(avail.width() * 0.94)) if avail else 1080
        height = min(900, int(avail.height() * 0.92)) if avail else 900
        self.resize(max(width, 820), max(height, 660))
        self.setMinimumSize(780, 620)
        self.profile = make_profile()
        self._build()
        self._apply_profile()

    # ------------------------------------------------------------ 界面
    def _build(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(18)

        left = QVBoxLayout()
        left.setSpacing(12)

        title = QLabel("手机屏幕")
        title.setObjectName("pageHeader")
        left.addWidget(title)
        sub = QLabel("每次打开都是一台随机的安卓手机，点「换一台设备」可以重新抽一台。")
        sub.setObjectName("pageSub")
        sub.setWordWrap(True)
        left.addWidget(sub)

        card = QFrame()
        card.setObjectName("card")
        card.setFixedWidth(340)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 16)
        cl.setSpacing(8)
        self.lbl_name = QLabel("-")
        self.lbl_name.setStyleSheet("font-size:20px;font-weight:700;")
        cl.addWidget(self.lbl_name)
        self.lbl_model = QLabel("-")
        self.lbl_model.setObjectName("muted")
        cl.addWidget(self.lbl_model)

        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(10)
        self.grid.setVerticalSpacing(7)
        self.grid.setColumnStretch(1, 1)
        cl.addLayout(self.grid)
        self._value_labels: dict[str, QLabel] = {}
        fields = ("系统", "Android", "屏幕", "DPI", "处理器", "运行内存", "存储", "序列号", "Android ID")
        for row, name in enumerate(fields):
            key = QLabel(name)
            key.setObjectName("muted")
            value = QLabel("-")
            value.setStyleSheet("font-weight:600;font-size:12px;")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setWordWrap(True)
            self.grid.addWidget(key, row, 0, Qt.AlignTop)
            self.grid.addWidget(value, row, 1, Qt.AlignTop)
            self._value_labels[name] = value
        cl.addStretch(1)

        self.btn_roll = QPushButton("换一台设备")
        self.btn_roll.setObjectName("primary")
        self.btn_reroll = QPushButton("重新生成硬件信息")
        self.btn_copy = QPushButton("复制设备信息")
        cl.addWidget(self.btn_roll)
        row = QHBoxLayout()
        row.addWidget(self.btn_reroll)
        row.addWidget(self.btn_copy)
        cl.addLayout(row)
        left.addWidget(card)

        note = QLabel(
            "说明：这里的机型与硬件参数只用于界面预览，不参与代理下载与安装测试，"
            "也不会写入任何服务器；真实设备信息请在「Android 测试设备」用 ADB 读取。"
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        note.setFixedWidth(340)
        left.addWidget(note)
        left.addStretch(1)

        panel = QWidget()
        panel.setLayout(left)
        panel.setFixedWidth(376)
        scroller = QScrollArea()
        scroller.setWidget(panel)
        scroller.setWidgetResizable(True)
        scroller.setFrameShape(QFrame.NoFrame)
        scroller.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroller.setFixedWidth(392)
        root.addWidget(scroller)

        holder = QHBoxLayout()
        self.shell = PhoneShell(self.profile)
        holder.addStretch(1)
        holder.addWidget(self.shell)
        holder.addStretch(1)
        root.addLayout(holder, 1)

        self.btn_roll.clicked.connect(self.roll_device)
        self.btn_reroll.clicked.connect(self.reroll_hardware)
        self.btn_copy.clicked.connect(self.copy_info)

    # ------------------------------------------------------------ 数据
    def _apply_profile(self) -> None:
        p = self.profile
        self.lbl_name.setText(p["name"])
        self.lbl_model.setText(f"{p['brand']} · {p['model']} · {p['os']}")
        values = {
            "系统": p["os"],
            "Android": f"{p['android']}（API {p['sdk']}）",
            "屏幕": f"{p['w']} × {p['h']}",
            "DPI": f"{p['dpi']} dpi",
            "处理器": p["soc"],
            "运行内存": f"{p['ram']} GB · {p['cores']} 核",
            "存储": storage_text(p["storage"]),
            "序列号": p["serial"],
            "Android ID": p["android_id"],
        }
        for name, value in values.items():
            label = self._value_labels.get(name)
            if label is not None:
                label.setText(str(value))

    def _rebuild_screen(self) -> None:
        self.shell.screen.setParent(None)
        self.shell.screen.deleteLater()
        self.shell.screen = PhoneScreen(self.profile, self.shell)
        self.shell._layout_screen()
        self.shell.screen.show()

    def roll_device(self) -> None:
        self.profile = make_profile(self.profile)
        self._apply_profile()
        self._rebuild_screen()

    def reroll_hardware(self) -> None:
        p = dict(self.profile)
        p["ram"] = random.choice([8, 12, 16])
        p["storage"] = random.choice([128, 256, 512, 1024])
        p["serial"] = _serial()
        p["android_id"] = _hex_id(16)
        p["build"] = (f"{p['brand'].upper()[:4]}.{random.randint(240000, 249999)}."
                      f"{random.randint(10, 99)}")
        p["battery_level"] = random.randint(38, 96)
        self.profile = p
        self._apply_profile()
        self._rebuild_screen()

    def copy_info(self) -> None:
        from PySide6.QtWidgets import QApplication

        p = self.profile
        text = (f"{p['name']}（{p['brand']} {p['model']}）\n"
                f"系统：{p['os']} / Android {p['android']}（API {p['sdk']}）\n"
                f"屏幕：{p['w']}×{p['h']} {p['dpi']}dpi\n"
                f"处理器：{p['soc']} {p['cores']} 核\n"
                f"内存：{p['ram']} GB　存储：{p['storage']} GB\n"
                f"序列号：{p['serial']}\nAndroid ID：{p['android_id']}")
        QApplication.clipboard().setText(text)
        self.btn_copy.setText("已复制")
        QTimer.singleShot(1500, lambda: self.btn_copy.setText("复制设备信息"))

    def closeEvent(self, event) -> None:  # noqa: N802
        event.ignore()
        self.hide()


def show_phone_window(parent) -> PhoneWindow:
    """打开（或前置）手机预览窗口，同一个主窗口只保留一个实例。"""
    window = getattr(parent, "_phone_window", None)
    if window is None:
        window = PhoneWindow(parent)
        if parent is not None:
            parent._phone_window = window
    window.show()
    window.raise_()
    window.activateWindow()
    return window
