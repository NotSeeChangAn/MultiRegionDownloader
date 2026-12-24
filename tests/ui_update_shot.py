"""渲染更新对话框：用真实 Release 信息（把当前版本当作旧版本）截图。

用法：python tests/ui_update_shot.py
输出：docs/screenshots/update_dialog.png
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import DEFAULT_SETTINGS  # noqa: E402
from app.services import Services  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402
from app.ui.update_dialog import UpdateDialog  # noqa: E402
from app.update import check_update  # noqa: E402

OUT = ROOT / "docs" / "screenshots" / "update_dialog.png"


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    apply_theme(app, "dark")
    if "--current" in sys.argv:
        # 截图用：把“当前版本”改成指定值，方便演示升级过程（也会影响是否选增量补丁）
        current = sys.argv[sys.argv.index("--current") + 1]
        import app.ui.update_dialog as dialog_module
        from app.update import updater as updater_module

        dialog_module.VERSION = current
        updater_module.VERSION = current
    services = Services()
    settings = dict(DEFAULT_SETTINGS)
    info = check_update(settings)
    print(f"Release：v{info.version}  {info.asset_name}  {info.asset_size / 1048576:.1f} MB")
    dialog = UpdateDialog(services, info)
    dialog.show()
    QTest.qWait(700)
    dialog.grab().save(str(OUT))
    print(f"已保存 {OUT}")
    dialog.close()
    services.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
