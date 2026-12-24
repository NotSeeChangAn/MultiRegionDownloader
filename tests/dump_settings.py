"""列出数据库表名与 settings 表内容（调试用）。"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "MultiRegionDownloader" / "data" / "app.db"

with sqlite3.connect(DB) as conn:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print("表：", ", ".join(tables))
    for name in tables:
        if "setting" in name.lower() or "config" in name.lower():
            cols = [r[1] for r in conn.execute(f"PRAGMA table_info({name})")]
            print(f"\n{name} 字段：{cols}")
            for row in conn.execute(f"SELECT * FROM {name} ORDER BY 1"):
                if any(str(cell).startswith(("update", "phone")) for cell in row[:1]):
                    print("  ", row)
