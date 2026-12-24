"""离屏 GUI 冒烟测试：构造主窗口、切换页面、截图。"""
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


def main() -> None:
    use_real_data = "--real-data" in sys.argv
    tmp = Path(tempfile.mkdtemp())
    app = QApplication([])
    apply_theme(app)
    services = Services() if use_real_data else Services(db_path=tmp / "smoke.db")
    window = MainWindow(services)
    window.show()

    out = ROOT / "docs" / "screenshots"
    out.mkdir(parents=True, exist_ok=True)
    pages = ["home", "downloads", "nodes", "collector", "import", "history", "settings"]
    for index, name in enumerate(pages):
        window.nav.setCurrentRow(index)
        for _ in range(6):
            app.processEvents()
            time.sleep(0.05)
        window.grab().save(str(out / f"{index}_{name}.png"))
        print("captured", name)

    window._allow_close = True
    services.shutdown()
    app.quit()
    print("smoke ok")


if __name__ == "__main__":
    main()
