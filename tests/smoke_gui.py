"""离屏 GUI 冒烟测试：构造主窗口、逐页切换、截图（v1.4 页面）。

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
    ("home", "home"),
    ("providers", "providers"),
    ("nodes", "nodes"),
    ("collector", "collector"),
    ("import", "import"),
    ("region", "region"),
    ("virtual_phones", "virtual_phones"),
    ("emulator_ops", "emulator_ops"),
    ("android_devices", "android_devices"),
    ("net_verify", "net_verify"),
    ("downloads", "downloads"),
    ("install", "install"),
    ("stats", "stats"),
    ("history", "history"),
    ("browser", "browser"),
    ("windows_devices", "windows_devices"),
    ("settings", "settings"),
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
    captured = 0
    for index, (attr, name) in enumerate(PAGES):
        page = getattr(window, f"{attr}_page", None) or getattr(window, attr, None)
        if page is None:
            print("skip missing page", name)
            continue
        window._goto_page(page)
        for _ in range(8):
            app.processEvents()
            time.sleep(0.05)
        path = out / f"v4_{index:02d}_{name}.png"
        window.grab().save(str(path))
        captured += 1
        print("captured", name, "->", path.name)

    window._allow_close = True
    services.shutdown()
    app.quit()
    print(f"smoke ok pages={captured}")


if __name__ == "__main__":
    main()
