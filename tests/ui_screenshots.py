"""生成 12 个页面的界面截图（真实主窗口渲染，非拼接）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from app.services import Services
from app.ui.main_window import MainWindow
from app.ui.theme import apply_theme

OUT = ROOT / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)
NAMES = [
    "home", "downloads", "nodes", "collector", "importer", "region",
    "windows", "android", "install", "stats", "history", "settings",
]

app = QApplication(sys.argv)
app.setApplicationName("MRD Screenshot")
services = Services()
theme = services.repo.get_setting("ui_theme") or "dark"
apply_theme(app, theme)
window = MainWindow(services)
window.resize(1366, 880)
window.show()
QTest.qWait(1200)

print("theme:", theme)
for index, name in enumerate(NAMES):
    window.nav.setCurrentRow(index)
    QTest.qWait(700)
    pix = window.grab()
    path = OUT / f"v2_{index:02d}_{name}.png"
    pix.save(str(path))
    print(f"{index:02d} {name}: {pix.width()}x{pix.height()} {path.stat().st_size // 1024}KB")

print("== 浅色主题抽查 ==")
apply_theme(app, "light")
window.repaint()
for index, name in [(0, "home"), (2, "nodes"), (11, "settings")]:
    window.nav.setCurrentRow(index)
    QTest.qWait(600)
    pix = window.grab()
    path = OUT / f"v2_light_{name}.png"
    pix.save(str(path))
    print(f"light {name}: {path.stat().st_size // 1024}KB")

apply_theme(app, "dark")
window.close()
services.shutdown()
print("DONE")
