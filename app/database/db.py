"""SQLite 连接管理：WAL、线程本地连接、事务封装。"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from app.config import DB_PATH
from app.database.schema import SCHEMA_SQL

logger = logging.getLogger(__name__)


def _split_sql(script: str) -> list[str]:
    """把建表脚本切成单条语句（脚本里没有需要保留分号的字符串）。"""
    statements = []
    for chunk in script.split(";"):
        chunk = chunk.strip()
        if not chunk or chunk.startswith("--"):
            # 处理“整段都是注释”的情况，逐行过滤注释后再判断
            lines = [ln for ln in chunk.splitlines() if ln.strip() and not ln.strip().startswith("--")]
            chunk = "\n".join(lines).strip()
        if chunk:
            statements.append(chunk)
    return statements


class Database:
    def __init__(self, path: Path | str = DB_PATH) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        self.initialize()

    # ------------------------------------------------------------ 连接
    def connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=8000")
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            self._local.conn = None

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connection()
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        else:
            conn.commit()

    # ------------------------------------------------------------ 基础操作
    def execute(self, sql: str, params: Sequence[Any] | dict = ()) -> int:
        conn = self.connection()
        cur = conn.execute(sql, params)
        conn.commit()
        return cur.lastrowid or 0

    def executemany(self, sql: str, seq: Iterable[Sequence[Any]]) -> None:
        conn = self.connection()
        conn.executemany(sql, seq)
        conn.commit()

    def query_all(self, sql: str, params: Sequence[Any] | dict = ()) -> list[sqlite3.Row]:
        return list(self.connection().execute(sql, params).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] | dict = ()) -> sqlite3.Row | None:
        return self.connection().execute(sql, params).fetchone()

    def query_scalar(self, sql: str, params: Sequence[Any] | dict = (), default: Any = None) -> Any:
        row = self.query_one(sql, params)
        if row is None:
            return default
        value = row[0]
        return default if value is None else value

    # ------------------------------------------------------------ 初始化
    def initialize(self) -> None:
        with self._init_lock:
            conn = self.connection()
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            self._migrate(conn)
            logger.info("数据库已就绪：%s", self.path)

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """向前兼容旧库：补列、补表、更新 user_version。"""
        def columns(table: str) -> set[str]:
            return {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}

        version = conn.execute("PRAGMA user_version").fetchone()[0]
        task_columns = columns("download_tasks")
        additions = {
            "device_id": "INTEGER",
            "session_id": "INTEGER",
            "software_name": "TEXT",
            "file_type": "TEXT",
            "install_state": "TEXT NOT NULL DEFAULT 'none'",
        }
        for name, ddl in additions.items():
            if name not in task_columns:
                conn.execute(f"ALTER TABLE download_tasks ADD COLUMN {name} {ddl}")

        history_columns = columns("download_history")
        for name, ddl in {
            "device_id": "INTEGER",
            "device_name": "TEXT",
            "install_state": "TEXT",
            "session_id": "INTEGER",
        }.items():
            if name not in history_columns:
                conn.execute(f"ALTER TABLE download_history ADD COLUMN {name} {ddl}")

        install_columns = columns("install_records")
        if "package_name" not in install_columns:
            conn.execute("ALTER TABLE install_records ADD COLUMN package_name TEXT")

        if version < 2:
            conn.execute("PRAGMA user_version=2")

        if version < 3:
            self._migrate_v3(conn)
        else:
            # 已经是 v3：仍然幂等补齐后加的列（不依赖 user_version）
            self._apply_column_additions(conn)
        if version < 4:
            self._migrate_v4(conn)
        conn.commit()

    def _apply_column_additions(self, conn: sqlite3.Connection) -> None:
        """幂等补列：只加缺的，不动已有数据。"""
        from app.database.schema_v3 import COLUMN_ADDITIONS

        for table, additions in COLUMN_ADDITIONS.items():
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if not existing:
                continue
            for name, ddl in additions.items():
                if name not in existing:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    # ------------------------------------------------------------ v3 迁移
    def _migrate_v3(self, conn: sqlite3.Connection) -> None:
        """v2 → v3：新增表/列。迁移前备份，失败回滚并还原。

        整个过程在单个事务里完成；SQLite 的 DDL 也在事务内，因此可整体回滚。
        """
        from app.database.schema_v3 import COLUMN_ADDITIONS, SCHEMA_V3_SQL, seed_profiles

        backup_path = self._backup_before_v3()
        try:
            conn.execute("SAVEPOINT migrate_v3")
            try:
                # executescript 会隐式提交，破坏事务回滚，因此逐条执行
                for statement in _split_sql(SCHEMA_V3_SQL):
                    conn.execute(statement)
                self._apply_column_additions(conn)
                seed_profiles(conn)
                conn.execute("PRAGMA user_version=3")
            except Exception:
                conn.execute("ROLLBACK TO migrate_v3")
                conn.execute("RELEASE migrate_v3")
                raise
            else:
                conn.execute("RELEASE migrate_v3")
                conn.commit()
        except Exception:
            logger.exception("v3 迁移失败，尝试还原迁移前备份：%s", backup_path)
            conn.rollback()
            if backup_path is not None:
                try:
                    from app.database.backup import restore_database

                    self.close()
                    restore_database(backup_path, self.path)
                except Exception:
                    logger.exception("还原备份失败，请手动从 %s 恢复", backup_path)
            raise
        else:
            logger.info("数据库已迁移到 v3（迁移前备份：%s）", backup_path)

    # ------------------------------------------------------------ v4 迁移
    def _migrate_v4(self, conn: sqlite3.Connection) -> None:
        """v3 → v4：设备网络锁定字段与设备网络事件表（只增不改）。"""
        from app.database.schema_v3 import SCHEMA_V4_SQL

        try:
            conn.execute("SAVEPOINT migrate_v4")
            for statement in _split_sql(SCHEMA_V4_SQL):
                conn.execute(statement)
            self._apply_column_additions(conn)
            conn.execute("PRAGMA user_version=4")
        except Exception:
            conn.execute("ROLLBACK TO migrate_v4")
            conn.execute("RELEASE migrate_v4")
            logger.exception("v4 迁移失败，已回滚（仅新增结构，不影响旧数据）")
            raise
        else:
            conn.execute("RELEASE migrate_v4")
            conn.commit()
            logger.info("数据库已迁移到 v4（设备网络事件）")

    def _backup_before_v3(self) -> Path | None:
        """迁移前备份；空库（无业务数据）不备份，避免制造无意义文件。"""
        try:
            from app.database.backup import backup_database

            conn = self.connection()
            rows = conn.execute("SELECT COUNT(*) FROM proxy_nodes").fetchone()[0]
            tables = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            has_history = "download_history" in tables and conn.execute(
                "SELECT COUNT(*) FROM download_history").fetchone()[0]
            if not rows and not has_history:
                return None
            stamp = time.strftime("%Y%m%d-%H%M%S")
            target = self.path.parent / "backups" / f"app-before-v3-{stamp}.db"
            return backup_database(self.path, target)
        except Exception:
            logger.exception("迁移前备份失败")
            return None

