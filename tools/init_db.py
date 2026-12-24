"""数据库初始化程序：创建库文件、表结构、默认设置与默认代理来源。

用法：
    python tools/init_db.py [数据库路径]

不传参数时使用应用默认路径（程序目录 data/app.db，或回退到 %LOCALAPPDATA%）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import DB_PATH  # noqa: E402
from app.database.db import Database  # noqa: E402
from app.database.repository import Repository  # noqa: E402


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DB_PATH
    db = Database(path)
    repo = Repository(db)
    tables = [row["name"] for row in db.query_all(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )]
    print(f"数据库：{db.path}")
    print("表：" + "、".join(tables))
    print(f"设置项：{len(repo.all_settings())} 个；代理来源：{len(repo.list_sources())} 个；节点：{repo.count_nodes()} 个")
    db.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
