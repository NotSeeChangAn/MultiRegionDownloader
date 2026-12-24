"""打印打包版数据库里的更新/手机相关设置，用于确认自动检查是否执行。

用法：python tests/inspect_update_state.py [数据库路径]
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "MultiRegionDownloader" / "data" / "app.db"

if not DB.exists():
    print(f"找不到数据库：{DB}")
    sys.exit(1)

with sqlite3.connect(DB) as conn:
    rows = conn.execute(
        "SELECT key, value FROM app_settings WHERE key LIKE 'update%' OR key LIKE 'phone%' ORDER BY key"
    ).fetchall()

print(f"数据库：{DB}")
for key, value in rows:
    print(f"  {key} = {value!r}")
if not rows:
    print("  （没有相关设置项）")
