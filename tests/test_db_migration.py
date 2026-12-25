"""数据库 v2 → v3 迁移测试：只操作副本，验证数据保留、幂等与备份。

用法：.venv\\Scripts\\python.exe tests\\test_db_migration.py [源库路径]
默认源库：data\\app.db（只读复制，不改原库）
"""
from __future__ import annotations

import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database.db import Database  # noqa: E402

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("  [PASS] " if cond else "  [FAIL] ") + name + (f" — {detail}" if detail else ""))
    if not cond:
        FAILS.append(name)


def _user_version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("pragma user_version").fetchone()[0]
    finally:
        conn.close()


def table_count(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return len([r for r in conn.execute("select name from sqlite_master where type='table'")])
    finally:
        conn.close()


def counts(path: Path) -> dict[str, int]:
    conn = sqlite3.connect(path)
    out = {}
    for table in ("proxy_nodes", "proxy_sources", "download_tasks", "download_history",
                  "test_devices", "ip_geo_records"):
        try:
            out[table] = conn.execute(f"select count(*) from {table}").fetchone()[0]
        except sqlite3.Error:
            out[table] = -1
    conn.close()
    return out


def main() -> int:
    source = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "app.db"
    if not source.exists():
        print(f"源库不存在：{source}")
        return 1
    # 真实库已经是 v3 时，用迁移时留下的 v2 备份作为迁移源（等价于旧版本用户升级）
    if _user_version(source) >= 3:
        candidates = sorted((ROOT / "data" / "backups").glob("app-before-v3-*.db"),
                            key=lambda p: p.stat().st_mtime, reverse=True)
        v2 = [p for p in candidates if _user_version(p) == 2]
        if not v2:
            print(f"源库已是 v3 且找不到 v2 备份，跳过迁移测试：{source}")
            return 1
        print(f"源库已是 v3，改用 v2 备份：{v2[0].name}")
        source = v2[0]
    tmp = Path(tempfile.mkdtemp(prefix="db-mig-"))
    copy = tmp / "app.db"
    shutil.copy2(source, copy)
    before_counts = counts(copy)
    before_tables = table_count(copy)
    before_version = sqlite3.connect(copy).execute("pragma user_version").fetchone()[0]
    print(f"源库：{source}  user_version={before_version}  tables={before_tables}  {before_counts}")

    print("== 1. 首次迁移 ==")
    db = Database(copy)
    conn = db.connection()
    version = conn.execute("pragma user_version").fetchone()[0]
    tables = table_count(copy)
    check("升级到 user_version=4", version == 4, str(version))
    check("新增 v3/v4 表", tables >= before_tables + 10, f"{before_tables} → {tables}")
    for table in ("proxy_providers", "proxy_leases", "browser_sessions", "browser_tabs",
                  "navigation_tasks", "device_profiles", "virtual_devices", "net_audit",
                  "resource_snapshots", "device_net_events"):
        exists = conn.execute(
            "select name from sqlite_master where type='table' and name=?", (table,)
        ).fetchone()
        check(f"新表存在 {table}", bool(exists))
    after_counts = counts(copy)
    check("旧数据行数全部保留", after_counts == before_counts, f"{after_counts}")
    profiles = conn.execute("select count(*) from device_profiles").fetchone()[0]
    check("默认设备模板已写入", profiles >= 3, str(profiles))
    backups = list((copy.parent / "backups").glob("app-before-v3-*.db"))
    check("迁移前自动备份", bool(backups), backups[0].name if backups else "无")
    if backups:
        check("备份仍是 v2", sqlite3.connect(backups[0]).execute("pragma user_version").fetchone()[0] == 2)
    db.close()

    print("== 2. 重复迁移（幂等） ==")
    db2 = Database(copy)
    conn2 = db2.connection()
    version2 = conn2.execute("pragma user_version").fetchone()[0]
    tables2 = table_count(copy)
    counts2 = counts(copy)
    check("版本仍为 4", version2 == 4)
    check("表数不变", tables2 == tables, f"{tables} → {tables2}")
    check("数据不变", counts2 == after_counts)
    cols = [r[1] for r in conn2.execute("pragma table_info(virtual_devices)")]
    check("v3/v4 增量列存在", {"profile_snapshot_json", "last_probe_json", "net_mode", "net_locked"} <= set(cols))
    db2.close()

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：{FAILS}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
