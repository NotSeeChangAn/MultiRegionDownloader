"""离屏渲染手机预览窗口，生成截图用于自检。

注意：不使用 offscreen 平台插件（该插件字体库不全，中文会渲染成方块），
这里创建真实窗口后直接 grab 保存，窗口会在桌面上短暂出现。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui import phone_view  # noqa: E402
from app.ui.theme import apply_theme  # noqa: E402

OUT = ROOT / "docs" / "screenshots"


def main() -> int:
    app = QApplication(sys.argv)
    apply_theme(app, "dark")
    OUT.mkdir(parents=True, exist_ok=True)
    window = phone_view.PhoneWindow()
    window.resize(1080, 900)
    window.show()
    QTest.qWait(600)
    path = OUT / "phone_home.png"
    window.grab().save(str(path))
    print(path, window.profile["name"], window.profile["serial"])

    # 桌面 → 设置页
    window.shell.screen._on_app("settings")
    QTest.qWait(400)
    path = OUT / "phone_settings.png"
    window.grab().save(str(path))
    print(path)

    # 换一台设备（同时验证重建逻辑）
    window.roll_device()
    window.shell.screen.go_home()
    QTest.qWait(400)
    path = OUT / "phone_roll.png"
    window.grab().save(str(path))
    print(path, window.profile["name"], window.profile["ram"], window.profile["storage"])

    window.close()
    app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
