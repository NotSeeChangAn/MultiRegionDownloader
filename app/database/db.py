"""SQLite 连接管理：WAL、线程本地连接、事务封装。"""
from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from app.config import DB_PATH
from app.database.schema import SCHEMA_SQL

logger = logging.getLogger(__name__)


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
        conn.commit()
