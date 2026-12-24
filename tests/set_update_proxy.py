"""给指定安装目录的数据库写入更新代理（便于在内网/慢速网络下测更新）。

用法：python tests/set_update_proxy.py <app.db> <proxy|"">
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

db = Path(sys.argv[1])
proxy = sys.argv[2] if len(sys.argv) > 2 else ""
with sqlite3.connect(db) as conn:
    conn.execute(
        "INSERT INTO app_settings(key, value, updated_at) VALUES('update_proxy', ?, datetime('now')) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (proxy,),
    )
    conn.commit()
    rows = conn.execute(
        "SELECT key, value FROM app_settings WHERE key LIKE 'update%' ORDER BY key"
    ).fetchall()
print(f"{db} -> {rows}")
