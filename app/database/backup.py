"""SQLite 备份与恢复（使用 sqlite3 backup API，保证 WAL 下的一致性）。"""
from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path


class BackupError(RuntimeError):
    pass


REQUIRED_TABLES = {
    "proxy_nodes", "download_tasks", "download_history", "ip_geo_records",
    "app_settings", "proxy_sources", "test_devices", "install_records",
    "test_sessions", "operation_logs",
}


def backup_database(db_path: str | Path, target: str | Path) -> Path:
    source = Path(db_path)
    target_path = Path(target)
    if not source.exists():
        raise BackupError(f"数据库不存在：{source}")
    target_path.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(str(source))
    try:
        dst = sqlite3.connect(str(target_path))
        try:
            src.backup(dst)
            dst.commit()
        finally:
            dst.close()
    finally:
        src.close()
    return target_path


def validate_backup(path: str | Path) -> None:
    backup = Path(path)
    if not backup.exists():
        raise BackupError(f"备份文件不存在：{backup}")
    try:
        conn = sqlite3.connect(f"file:{backup}?mode=ro", uri=True)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()}
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise BackupError(f"不是有效的 SQLite 备份：{exc}") from exc
    missing = REQUIRED_TABLES - tables
    if missing:
        raise BackupError("备份缺少数据表：" + "、".join(sorted(missing)))


def restore_database(backup_path: str | Path, db_path: str | Path) -> None:
    """用备份覆盖当前数据库；调用方必须先关闭所有数据库连接（软件重启后生效）。"""
    validate_backup(backup_path)
    target = Path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(target) + suffix)
        if sidecar.exists():
            sidecar.unlink()
    shutil.copy2(str(backup_path), str(target))
