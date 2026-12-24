"""数据库初始化程序：创建 data/app.db、全部数据表与默认设置。

用法：python init_db.py [数据库路径]
不带参数时使用软件默认数据目录（data/app.db）。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.database.db import Database
from app.database.repository import Repository


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    db = Database(path) if path else Database()
    repo = Repository(db)
    print(f"数据库：{db.path}")
    print("数据表：")
    for row in db.query_all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ):
        print("  -", row["name"])
    print("默认设置：")
    for row in db.query_all("SELECT key, value FROM app_settings ORDER BY key"):
        print(f"  {row['key']} = {row['value']}")
    print("user_version:", db.query_scalar("PRAGMA user_version", (), 0))
    print(f"节点 {repo.count_nodes()} 个，任务 {repo.count_tasks()} 个，历史 {repo.count_history()} 条")
    db.close()
    print("初始化完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
