"""快速启动检查：构造主窗口、切换全部页面、打印页面数量与异常。"""
import os
import sys
import traceback

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.services import Services
from app.ui.main_window import MainWindow
from app.ui.theme import apply_theme

app = QApplication(sys.argv)
apply_theme(app, "dark")
services = Services()
errors = []

try:
    window = MainWindow(services)
    window.resize(1360, 900)
    window.show()
    app.processEvents()
    print("pages:", window.stack.count(), [w.__class__.__name__ for w in window.pages])
    for index in range(window.stack.count()):
        window.nav.setCurrentRow(index)
        app.processEvents()
        print("page", index, window.stack.currentWidget().__class__.__name__, "ok")
except Exception:
    traceback.print_exc()
    errors.append("main")

QTimer.singleShot(1500, app.quit)
app.exec()
print("errors:", errors)
