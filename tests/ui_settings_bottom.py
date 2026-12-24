"""截取「软件设置」页下半部分（手机屏幕开关 + 软件更新分组）。

用法：python tests/ui_settings_bottom.py [滚动比例 0-1]
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QScrollArea  # noqa: E402

from app.services import Services  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "docs" / "screenshots" / "v2_12_settings_update.png"
FRACTION = float(sys.argv[1]) if len(sys.argv) > 1 else 0.62


def main() -> int:
    app = QApplication(sys.argv)
    services = Services()
    theme = services.repo.get_setting("ui_theme") or "dark"
    apply_theme(app, theme)
    window = MainWindow(services)
    window.resize(1366, 880)
    window.show()
    QTest.qWait(1200)
    window.nav.setCurrentRow(11)
    QTest.qWait(600)

    page = window.stack.currentWidget() if hasattr(window, "stack") else None
    areas = page.findChildren(QScrollArea) if page is not None else []
    for area in areas:
        bar = area.verticalScrollBar()
        bar.setValue(int(bar.maximum() * FRACTION))
    QTest.qWait(500)
    window.grab().save(str(OUT))
    print(f"已保存 {OUT}（滚动 {FRACTION:.2f}）")
    window.close()
    services.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
