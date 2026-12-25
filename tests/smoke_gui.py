"""离屏 GUI 冒烟测试：构造主窗口、逐页切换、截图。

用法：
    .\\.venv\\Scripts\\python.exe tests\\smoke_gui.py             # 临时数据库
    .\\.venv\\Scripts\\python.exe tests\\smoke_gui.py --real-data # 用项目真实数据库（只读为主）
"""
from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "windows")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.services import Services  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

PAGES = [
    (0, "home"), (1, "downloads"), (2, "nodes"), (3, "collector"),
    (4, "providers"), (5, "browser"), (6, "import"), (7, "region"),
    (8, "windows_devices"), (9, "android_devices"), (10, "virtual_phones"),
    (11, "install"), (12, "stats"), (13, "history"), (14, "settings"),
]


def main() -> None:
    use_real_data = "--real-data" in sys.argv
    tmp = Path(tempfile.mkdtemp())
    app = QApplication([])
    apply_theme(app)
    services = Services() if use_real_data else Services(db_path=tmp / "smoke.db")
    window = MainWindow(services)
    window.resize(1440, 900)
    window.show()

    out = ROOT / "docs" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)
    for index, name in PAGES:
        if index >= window.stack.count():
            print("skip missing page", name)
            continue
        window.nav.setCurrentRow(index)
        for _ in range(8):
            app.processEvents()
            time.sleep(0.05)
        path = out / f"v3_{index:02d}_{name}.png"
        window.grab().save(str(path))
        print("captured", name, "->", path.name)

    window._allow_close = True
    services.shutdown()
    app.quit()
    print("smoke ok")


if __name__ == "__main__":
    main()
