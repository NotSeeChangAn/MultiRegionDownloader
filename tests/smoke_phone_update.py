"""v1.1 冒烟：主窗口 + 手机屏幕窗口 + 设置页更新分区。"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.services import Services  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "docs" / "screenshots"


def wait(app, ms: int = 600) -> None:
    end = time.time() + ms / 1000
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def main() -> int:
    tmp = Path(tempfile.mkdtemp())
    app = QApplication(sys.argv)
    apply_theme(app, "dark")
    services = Services(db_path=tmp / "smoke.db")
    window = MainWindow(services)
    window.resize(1360, 880)
    window.show()
    wait(app, 1500)  # 触发启动任务：手机窗口 + 更新检查

    OUT.mkdir(parents=True, exist_ok=True)
    print("phone window:", type(window._phone_window).__name__)
    if window._phone_window is not None:
        window._phone_window.resize(1080, 900)
        wait(app, 500)
        window._phone_window.grab().save(str(OUT / "v11_phone.png"))
        print("phone device:", window._phone_window.profile["name"])

    window.grab().save(str(OUT / "v11_home.png"))
    window.nav.setCurrentRow(11)
    wait(app, 800)
    window.grab().save(str(OUT / "v11_settings.png"))
    print("update state:", window.settings_page.lbl_update_state.text())

    window._allow_close = True
    try:
        services.shutdown()
    except Exception as exc:  # noqa: BLE001
        print("shutdown warn:", exc)
    app.quit()
    print("smoke ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
