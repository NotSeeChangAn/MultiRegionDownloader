"""数据访问层：节点、任务、历史、地理缓存、设置、代理来源。"""
from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any, Iterable, Sequence

from app.config import DEFAULT_SETTINGS, GEO_PRECISION_RANK, GEO_PRECISION_UNKNOWN
from app.database.db import Database
from app.database.repository_v3 import RepositoryV3Mixin
from app.proxy.model import ProxyNode, TestResult
from app.utils.helpers import now_iso

logger = logging.getLogger(__name__)


class DuplicateNodeError(Exception):
    pass


DEFAULT_SOURCES: list[dict[str, str]] = [
    {"name": "proxy-list.download · SOCKS5", "url": "https://www.proxy-list.download/api/v1/get?type=socks5", "protocol_hint": "socks5"},
    {"name": "proxy-list.download · HTTP", "url": "https://www.proxy-list.download/api/v1/get?type=http", "protocol_hint": "http"},
    {"name": "ProxySpace · SOCKS5", "url": "https://proxyspace.pro/socks5.txt", "protocol_hint": "socks5"},
    {"name": "ProxySpace · HTTP", "url": "https://proxyspace.pro/http.txt", "protocol_hint": "http"},
    {"name": "TheSpeedX · SOCKS5（镜像）", "url": "https://ghproxy.net/https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt", "protocol_hint": "socks5"},
    {"name": "TheSpeedX · HTTP（镜像）", "url": "https://ghproxy.net/https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt", "protocol_hint": "http"},
]

# 旧版默认来源中的 GitHub 直链在国内网络常被重置：启动时若发现还是旧地址则替换为可用镜像。
LEGACY_SOURCE_URLS: dict[str, str] = {
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt":
        "https://ghproxy.net/https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/socks5.txt",
    "https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt":
        "https://ghproxy.net/https://raw.githubusercontent.com/TheSpeedX/PROXY-List/master/http.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt":
        "https://ghproxy.net/https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/socks5.txt",
    "https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt":
        "https://ghproxy.net/https://raw.githubusercontent.com/monosans/proxy-list/main/proxies/http.txt",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/socks5/data.txt":
        "https://www.proxy-list.download/api/v1/get?type=socks5",
    "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt":
        "https://www.proxy-list.download/api/v1/get?type=http",
}


class Repository(RepositoryV3Mixin):
    def __init__(self, db: Database | None = None) -> None:
        self.db = db or Database()
        self._settings_cache: dict[str, str] = {}
        self._ensure_defaults()

    # =========================================================== 设置
    def _ensure_defaults(self) -> None:
        existing = {row["key"] for row in self.db.query_all("SELECT key FROM app_settings")}
        missing = {k: v for k, v in DEFAULT_SETTINGS.items() if k not in existing}
        if missing:
            ts = now_iso()
            self.db.executemany(
                "INSERT OR IGNORE INTO app_settings(key, value, updated_at) VALUES(?,?,?)",
                [(k, str(v), ts) for k, v in missing.items()],
            )
        if not self.db.query_one("SELECT id FROM proxy_sources LIMIT 1"):
            ts = now_iso()
            self.db.executemany(
                "INSERT OR IGNORE INTO proxy_sources(name, url, protocol_hint, enabled, created_at) VALUES(?,?,?,1,?)",
                [(s["name"], s["url"], s["protocol_hint"], ts) for s in DEFAULT_SOURCES],
            )
        for row in self.db.query_all("SELECT id, url FROM proxy_sources"):
            replacement = LEGACY_SOURCE_URLS.get(row["url"])
            if replacement:
                self.db.execute("UPDATE proxy_sources SET url=? WHERE id=?", (replacement, row["id"]))
        self._settings_cache = {}

    def all_settings(self) -> dict[str, str]:
        if not self._settings_cache:
            rows = self.db.query_all("SELECT key, value FROM app_settings")
            data = dict(DEFAULT_SETTINGS)
            data.update({r["key"]: r["value"] for r in rows})
            self._settings_cache = data
        return dict(self._settings_cache)

    def get_setting(self, key: str, default: str | None = None) -> str:
        return self.all_settings().get(key, default if default is not None else DEFAULT_SETTINGS.get(key, ""))

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get_setting(key, str(default)))
        except (TypeError, ValueError):
            return default

    def get_bool(self, key: str, default: bool = False) -> bool:
        return self.get_setting(key, "1" if default else "0").strip() in {"1", "true", "True", "yes", "on"}

    def set_setting(self, key: str, value: Any) -> None:
        text = value if isinstance(value, str) else ("1" if value is True else "0" if value is False else str(value))
        self.db.execute(
            "INSERT INTO app_settings(key, value, updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, text, now_iso()),
        )
        self._settings_cache[key] = text

    def set_settings(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            self.set_setting(key, value)

    # =========================================================== 节点
    def add_node(self, node: ProxyNode) -> int:
        ts = now_iso()
        node.created_at = node.created_at or ts
        node.updated_at = ts
        payload = node.to_db()
        payload["created_at"] = node.created_at
        columns = ", ".join(payload.keys())
        placeholders = ", ".join("?" for _ in payload)
        try:
            return self.db.execute(
                f"INSERT INTO proxy_nodes({columns}) VALUES({placeholders})",
                list(payload.values()),
            )
        except sqlite3.IntegrityError as exc:
            raise DuplicateNodeError(f"节点已存在：{node.host}:{node.port}") from exc

    def update_node(self, node: ProxyNode, reset_result: bool = False) -> None:
        node.updated_at = now_iso()
        payload = node.to_db()
        payload["id"] = node.id
        if reset_result:
            for key in ("exit_ip", "geo_country", "geo_province", "geo_city", "geo_district",
                        "geo_precision", "geo_source", "geo_checked_at", "latency_ms",
                        "status", "last_checked_at", "last_error", "transparent"):
                payload[key] = "unknown" if key == "status" else ("unknown" if key == "geo_precision" else (0 if key == "transparent" else None))
        columns = [k for k in payload if k not in {"id", "updated_at"}]
        assignments = ", ".join(f"{c}=?" for c in columns)
        self.db.execute(
            f"UPDATE proxy_nodes SET {assignments}, updated_at=? WHERE id=?",
            [payload[c] for c in columns] + [node.updated_at, node.id],
        )

    def delete_node(self, node_id: int) -> None:
        self.db.execute("DELETE FROM proxy_nodes WHERE id=?", (node_id,))

    def delete_nodes(self, node_ids: Sequence[int]) -> int:
        if not node_ids:
            return 0
        self.db.executemany("DELETE FROM proxy_nodes WHERE id=?", [(i,) for i in node_ids])
        return len(node_ids)

    def get_node(self, node_id: int) -> ProxyNode | None:
        row = self.db.query_one("SELECT * FROM proxy_nodes WHERE id=?", (node_id,))
        return ProxyNode.from_row(row) if row else None

    def find_node_by_endpoint(self, host: str, port: int, protocol: str) -> ProxyNode | None:
        row = self.db.query_one(
            "SELECT * FROM proxy_nodes WHERE host=? AND port=? AND protocol=?",
            (host, int(port), protocol),
        )
        return ProxyNode.from_row(row) if row else None

    def list_nodes(
        self,
        *,
        country: str | None = None,
        province: str | None = None,
        city: str | None = None,
        district: str | None = None,
        status: str | None = None,
        protocol: str | None = None,
        keyword: str | None = None,
        precision_min: str | None = None,
        available_only: bool = False,
        order_by: str = "latency",
    ) -> list[ProxyNode]:
        sql = "SELECT * FROM proxy_nodes WHERE 1=1"
        params: list[Any] = []
        if country:
            sql += " AND geo_country=?"
            params.append(country)
        if province:
            sql += " AND geo_province=?"
            params.append(province)
        if city:
            sql += " AND geo_city=?"
            params.append(city)
        if district:
            sql += " AND geo_district=?"
            params.append(district)
        if status:
            sql += " AND status=?"
            params.append(status)
        if protocol:
            sql += " AND protocol=?"
            params.append(protocol)
        if available_only:
            sql += " AND status='available' AND transparent=0"
        if keyword:
            sql += " AND (name LIKE ? OR host LIKE ? OR exit_ip LIKE ? OR geo_city LIKE ? OR geo_district LIKE ?)"
            like = f"%{keyword}%"
            params.extend([like] * 5)
        rows = self.db.query_all(sql, params)
        nodes = [ProxyNode.from_row(r) for r in rows]
        if precision_min:
            min_rank = GEO_PRECISION_RANK.get(precision_min, 0)
            nodes = [n for n in nodes if GEO_PRECISION_RANK.get(n.geo_precision, 0) >= min_rank]
        if order_by == "latency":
            nodes.sort(key=lambda n: (n.status != "available", n.latency_ms if n.latency_ms is not None else 99999))
        elif order_by == "name":
            nodes.sort(key=lambda n: n.name.lower())
        elif order_by == "checked":
            nodes.sort(key=lambda n: n.last_checked_at or "", reverse=True)
        return nodes

    def save_test_result(self, node_id: int, result: TestResult) -> None:
        geo = result.geo
        self.db.execute(
            """UPDATE proxy_nodes SET
               exit_ip=?, latency_ms=?, status=?, last_checked_at=?, last_error=?,
               transparent=?, geo_country=?, geo_province=?, geo_city=?, geo_district=?,
               geo_precision=?, geo_source=?, geo_checked_at=?, updated_at=?
               WHERE id=?""",
            (
                result.exit_ip,
                result.latency_ms,
                "available" if result.ok else "unavailable",
                result.checked_at or now_iso(),
                result.error,
                1 if result.transparent else 0,
                getattr(geo, "country", None) if geo else None,
                getattr(geo, "province", None) if geo else None,
                getattr(geo, "city", None) if geo else None,
                getattr(geo, "district", None) if geo else None,
                getattr(geo, "precision", GEO_PRECISION_UNKNOWN) if geo else GEO_PRECISION_UNKNOWN,
                getattr(geo, "source", None) if geo else None,
                getattr(geo, "checked_at", None) if geo else None,
                now_iso(),
                node_id,
            ),
        )

    def upsert_candidates(
        self,
        candidates: Iterable[tuple[str, int, str]],
        source_id: int | None = None,
        name_prefix: str = "自动",
    ) -> tuple[int, int]:
        """批量写入采集到的候选代理，自动去重。返回（新增数，跳过数）。"""
        added = skipped = 0
        ts = now_iso()
        for host, port, protocol in candidates:
            if self.find_node_by_endpoint(host, port, protocol):
                skipped += 1
                continue
            node = ProxyNode(
                name=f"{name_prefix} {host}:{port}",
                host=host, port=port, protocol=protocol,
                status="unknown", is_manual=0 if source_id else 1,
                source_id=source_id,
            )
            node.created_at = ts
            node.updated_at = ts
            try:
                self.add_node(node)
                added += 1
            except DuplicateNodeError:
                skipped += 1
        return added, skipped

    def count_nodes(self, status: str | None = None) -> int:
        if status:
            return int(self.db.query_scalar("SELECT COUNT(*) FROM proxy_nodes WHERE status=?", (status,), 0))
        return int(self.db.query_scalar("SELECT COUNT(*) FROM proxy_nodes", (), 0))

    def count_by_region(self, country: str, province: str | None = None,
                        city: str | None = None, district: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM proxy_nodes WHERE status='available' AND transparent=0 AND geo_country=?"
        params: list[Any] = [country]
        if province:
            sql += " AND geo_province=?"
            params.append(province)
        if city:
            sql += " AND geo_city=?"
            params.append(city)
        if district:
            sql += " AND geo_district=?"
            params.append(district)
        return int(self.db.query_scalar(sql, params, 0))

    # =========================================================== 任务
    def create_task(self, data: dict[str, Any]) -> int:
        ts = now_iso()
        payload = {
            "url": data["url"],
            "filename": data["filename"],
            "save_dir": data["save_dir"],
            "proxy_node_id": data.get("proxy_node_id"),
            "req_country": data.get("req_country"),
            "req_province": data.get("req_province"),
            "req_city": data.get("req_city"),
            "req_district": data.get("req_district"),
            "threads": int(data.get("threads", 4)),
            "max_retries": int(data.get("max_retries", 3)),
            "max_speed_kbps": int(data.get("max_speed_kbps", 0)),
            "verify_mode": data.get("verify_mode", "size"),
            "expected_sha256": data.get("expected_sha256"),
            "device_id": data.get("device_id"),
            "session_id": data.get("session_id"),
            "software_name": data.get("software_name"),
            "file_type": data.get("file_type"),
            "state": data.get("state", "pending"),
            "created_at": ts,
            "updated_at": ts,
        }
        columns = ", ".join(payload.keys())
        placeholders = ", ".join("?" for _ in payload)
        return self.db.execute(f"INSERT INTO download_tasks({columns}) VALUES({placeholders})", list(payload.values()))

    def update_task(self, task_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE download_tasks SET {assignments} WHERE id=?", list(fields.values()) + [task_id])

    def get_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM download_tasks WHERE id=?", (task_id,))
        return dict(row) if row else None

    def list_tasks(self, include_finished: bool = True) -> list[dict[str, Any]]:
        sql = "SELECT * FROM download_tasks"
        if not include_finished:
            sql += " WHERE state NOT IN ('completed','failed','cancelled')"
        sql += " ORDER BY CASE state WHEN 'running' THEN 0 WHEN 'verifying' THEN 1 WHEN 'pending' THEN 2 " \
               "WHEN 'paused' THEN 3 ELSE 4 END, id DESC"
        return [dict(r) for r in self.db.query_all(sql)]

    def delete_task(self, task_id: int) -> None:
        self.db.execute("DELETE FROM download_tasks WHERE id=?", (task_id,))

    def reset_interrupted_tasks(self) -> int:
        """软件重启后，把上次处于运行态的任务标记为暂停，等待用户继续。"""
        rows = self.db.query_all(
            "SELECT id FROM download_tasks WHERE state IN ('running','verifying','pending')"
        )
        if not rows:
            return 0
        for row in rows:
            self.db.execute(
                "UPDATE download_tasks SET state='paused', speed_bps=0, error=?, updated_at=? WHERE id=?",
                ("软件上次退出时任务未完成，已暂停，可点击继续", now_iso(), row["id"]),
            )
        return len(rows)

    # =========================================================== 历史
    def add_history(self, data: dict[str, Any]) -> int:
        data = dict(data)
        data.setdefault("created_at", now_iso())
        columns = ", ".join(data.keys())
        placeholders = ", ".join("?" for _ in data)
        return self.db.execute(f"INSERT INTO download_history({columns}) VALUES({placeholders})", list(data.values()))

    def list_history(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
        geo: str | None = None,
        exit_ip: str | None = None,
        result: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM download_history WHERE 1=1"
        params: list[Any] = []
        if start:
            sql += " AND end_time >= ?"
            params.append(start)
        if end:
            sql += " AND end_time <= ?"
            params.append(end + " 23:59:59" if len(end) == 10 else end)
        if geo:
            sql += " AND geo_summary LIKE ?"
            params.append(f"%{geo}%")
        if exit_ip:
            sql += " AND exit_ip LIKE ?"
            params.append(f"%{exit_ip}%")
        if result:
            sql += " AND result=?"
            params.append(result)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    def delete_history(self, ids: Sequence[int]) -> int:
        if not ids:
            return 0
        self.db.executemany("DELETE FROM download_history WHERE id=?", [(i,) for i in ids])
        return len(ids)

    def count_history(self) -> int:
        return int(self.db.query_scalar("SELECT COUNT(*) FROM download_history", (), 0))

    def count_tasks(self) -> int:
        return int(self.db.query_scalar("SELECT COUNT(*) FROM download_tasks", (), 0))

    def history_for_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM download_history WHERE task_id=? ORDER BY id DESC LIMIT 1", (task_id,)
        )
        return dict(row) if row else None

    # =========================================================== 地理缓存
    def save_geo(self, geo: Any) -> None:
        self.db.execute(
            """INSERT INTO ip_geo_records(ip, country, province, city, district, isp, precision, source, raw_json, checked_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)""",
            (
                geo.ip, geo.country, geo.province, geo.city, geo.district, getattr(geo, "isp", None),
                geo.precision, geo.source, json.dumps(getattr(geo, "raw", None), ensure_ascii=False)[:4000],
                geo.checked_at or now_iso(),
            ),
        )

    def get_cached_geo(self, ip: str, max_age_hours: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM ip_geo_records WHERE ip=? ORDER BY id DESC LIMIT 1", (ip,)
        )
        if not row:
            return None
        from app.utils.helpers import parse_iso
        from datetime import datetime, timedelta

        checked = parse_iso(row["checked_at"])
        if checked and datetime.now() - checked > timedelta(hours=max_age_hours):
            return None
        return dict(row)

    # =========================================================== 代理来源
    def list_sources(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query_all("SELECT * FROM proxy_sources ORDER BY id")]

    def add_source(self, name: str, url: str, protocol_hint: str = "mixed", enabled: bool = True) -> int:
        return self.db.execute(
            "INSERT INTO proxy_sources(name, url, protocol_hint, enabled, created_at) VALUES(?,?,?,?,?)",
            (name, url, protocol_hint, 1 if enabled else 0, now_iso()),
        )

    def update_source(self, source_id: int, **fields: Any) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE proxy_sources SET {assignments} WHERE id=?", list(fields.values()) + [source_id])

    def delete_source(self, source_id: int) -> None:
        self.db.execute("DELETE FROM proxy_sources WHERE id=?", (source_id,))

    def mark_source_fetch(self, source_id: int, count: int, status: str) -> None:
        self.db.execute(
            "UPDATE proxy_sources SET last_fetch_at=?, last_count=?, last_status=? WHERE id=?",
            (now_iso(), int(count), status, source_id),
        )

    # =========================================================== 测试设备
    def add_device(self, data: dict[str, Any]) -> int:
        ts = now_iso()
        row = {
            "name": data["name"],
            "platform": data["platform"],
            "kind": data.get("kind", "physical"),
            "serial": data.get("serial"),
            "model": data.get("model"),
            "os_version": data.get("os_version"),
            "connection": data.get("connection", "manual"),
            "adb_host": data.get("adb_host"),
            "status": data.get("status", "unknown"),
            "authorized": 1 if data.get("authorized") else 0,
            "notes": data.get("notes"),
            "last_seen_at": data.get("last_seen_at"),
            "created_at": ts,
            "updated_at": ts,
        }
        columns = ", ".join(row.keys())
        return self.db.execute(
            f"INSERT INTO test_devices({columns}) VALUES({', '.join('?' for _ in row)})",
            list(row.values()),
        )

    def update_device(self, device_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE test_devices SET {assignments} WHERE id=?", list(fields.values()) + [device_id])

    def delete_device(self, device_id: int) -> None:
        self.db.execute("DELETE FROM test_devices WHERE id=?", (device_id,))

    def get_device(self, device_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM test_devices WHERE id=?", (device_id,))
        return dict(row) if row else None

    def find_device(self, platform: str, serial: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM test_devices WHERE platform=? AND serial=?", (platform, serial)
        )
        return dict(row) if row else None

    def list_devices(self, platform: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM test_devices"
        params: list[Any] = []
        if platform:
            sql += " WHERE platform=?"
            params.append(platform)
        sql += " ORDER BY platform, id"
        return [dict(r) for r in self.db.query_all(sql, params)]

    def count_devices(self, platform: str | None = None, online_only: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM test_devices WHERE 1=1"
        params: list[Any] = []
        if platform:
            sql += " AND platform=?"
            params.append(platform)
        if online_only:
            sql += " AND status='online'"
        return int(self.db.query_scalar(sql, params, 0))

    # =========================================================== 测试会话
    def create_session(self, data: dict[str, Any]) -> int:
        ts = now_iso()
        row = {
            "task_id": data.get("task_id"),
            "device_id": data.get("device_id"),
            "software_name": data.get("software_name"),
            "url": data.get("url"),
            "filename": data.get("filename"),
            "exit_ip": data.get("exit_ip"),
            "geo_summary": data.get("geo_summary"),
            "req_region": data.get("req_region"),
            "os": data.get("os"),
            "download_state": data.get("download_state"),
            "install_state": data.get("install_state", "none"),
            "note": data.get("note"),
            "created_at": ts,
            "updated_at": ts,
        }
        columns = ", ".join(row.keys())
        return self.db.execute(
            f"INSERT INTO test_sessions({columns}) VALUES({', '.join('?' for _ in row)})",
            list(row.values()),
        )

    def update_session(self, session_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE test_sessions SET {assignments} WHERE id=?", list(fields.values()) + [session_id])

    def get_session(self, session_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM test_sessions WHERE id=?", (session_id,))
        return dict(row) if row else None

    def list_sessions(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT s.*, d.name AS device_name, d.platform AS device_platform "
            "FROM test_sessions s LEFT JOIN test_devices d ON d.id=s.device_id "
            "ORDER BY s.id DESC LIMIT ?", (int(limit),)
        )
        return [dict(r) for r in rows]

    def session_for_task(self, task_id: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM test_sessions WHERE task_id=? ORDER BY id DESC LIMIT 1", (task_id,)
        )
        return dict(row) if row else None

    # =========================================================== 安装记录
    def add_install(self, data: dict[str, Any]) -> int:
        data = dict(data)
        data.setdefault("created_at", now_iso())
        columns = ", ".join(data.keys())
        return self.db.execute(
            f"INSERT INTO install_records({columns}) VALUES({', '.join('?' for _ in data)})",
            list(data.values()),
        )

    def update_install(self, install_id: int, **fields: Any) -> None:
        if not fields:
            return
        assignments = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE install_records SET {assignments} WHERE id=?", list(fields.values()) + [install_id])

    def list_installs(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT i.*, d.name AS device_name, d.platform AS device_platform "
            "FROM install_records i LEFT JOIN test_devices d ON d.id=i.device_id "
            "ORDER BY i.id DESC LIMIT ?", (int(limit),)
        )
        return [dict(r) for r in rows]

    def installs_for_session(self, session_id: int) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            "SELECT * FROM install_records WHERE session_id=? ORDER BY id DESC", (session_id,)
        )
        return [dict(r) for r in rows]

    def latest_install(self, session_id: int) -> dict[str, Any] | None:
        row = self.db.query_one(
            "SELECT * FROM install_records WHERE session_id=? ORDER BY id DESC LIMIT 1", (session_id,)
        )
        return dict(row) if row else None

    def update_history_install(self, task_id: int, state: str, device_name: str | None = None) -> None:
        self.db.execute(
            "UPDATE download_history SET install_state=?, device_name=COALESCE(?, device_name) "
            "WHERE task_id=?",
            (state, device_name, task_id),
        )

    # =========================================================== 操作日志
    def log_operation(self, action: str, target: str | None = None,
                      detail: str | None = None, level: str = "INFO") -> int:
        return self.db.execute(
            "INSERT INTO operation_logs(level, action, target, detail, created_at) VALUES(?,?,?,?,?)",
            (level, action, target, detail, now_iso()),
        )

    def list_operations(self, limit: int = 300, action: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM operation_logs"
        params: list[Any] = []
        if action:
            sql += " WHERE action LIKE ?"
            params.append(f"%{action}%")
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    # =========================================================== 统计
    def region_summary(self, available_only: bool = True) -> list[dict[str, Any]]:
        sql = ("SELECT geo_country, geo_province, geo_city, geo_district, geo_precision, "
               "COUNT(*) AS node_count, MAX(geo_checked_at) AS last_checked "
               "FROM proxy_nodes WHERE geo_country IS NOT NULL AND geo_country<>''")
        if available_only:
            sql += " AND status='available' AND transparent=0"
        sql += " GROUP BY geo_country, geo_province, geo_city, geo_district, geo_precision"
        return [dict(r) for r in self.db.query_all(sql)]

    def statistics_summary(self) -> dict[str, Any]:
        downloads = {
            "total": int(self.db.query_scalar("SELECT COUNT(*) FROM download_history", (), 0)),
            "completed": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM download_history WHERE result IN ('completed','success','成功')", (), 0)),
            "failed": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM download_history WHERE result IN ('failed','失败')", (), 0)),
            "avg_speed": float(self.db.query_scalar(
                "SELECT AVG(avg_speed_bps) FROM download_history WHERE avg_speed_bps>0", (), 0) or 0),
        }
        installs = {
            "total": int(self.db.query_scalar("SELECT COUNT(*) FROM install_records", (), 0)),
            "ok": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE install_ok=1", (), 0)),
            "failed": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE install_ok=0", (), 0)),
            "launched": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE launch_ok=1", (), 0)),
            "launch_failed": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE launch_ok=0", (), 0)),
            "uninstalled": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE uninstall_ok=1", (), 0)),
        }
        devices = {
            "windows": self.count_devices("Windows"),
            "android": self.count_devices("Android"),
            "online": self.count_devices(online_only=True),
        }
        sessions = {
            "total": int(self.db.query_scalar("SELECT COUNT(*) FROM test_sessions", (), 0)),
            "installed": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM test_sessions WHERE install_state='installed'", (), 0)),
        }
        by_region = [dict(r) for r in self.db.query_all(
            "SELECT geo_summary AS region, COUNT(*) AS cnt FROM download_history "
            "WHERE geo_summary IS NOT NULL AND geo_summary<>'' GROUP BY geo_summary ORDER BY cnt DESC LIMIT 20"
        )]
        by_device = [dict(r) for r in self.db.query_all(
            "SELECT COALESCE(d.name,'未绑定设备') AS device, COUNT(*) AS cnt "
            "FROM install_records i LEFT JOIN test_devices d ON d.id=i.device_id "
            "GROUP BY d.name ORDER BY cnt DESC"
        )]
        by_exit = [dict(r) for r in self.db.query_all(
            "SELECT exit_ip, COUNT(*) AS cnt FROM download_history "
            "WHERE exit_ip IS NOT NULL GROUP BY exit_ip ORDER BY cnt DESC LIMIT 20"
        )]
        return {
            "downloads": downloads, "installs": installs, "devices": devices,
            "sessions": sessions, "by_region": by_region, "by_device": by_device, "by_exit": by_exit,
            "operations": int(self.db.query_scalar("SELECT COUNT(*) FROM operation_logs", (), 0)),
        }

    # =========================================================== 统计（旧接口）
    def dashboard_stats(self) -> dict[str, Any]:
        total_nodes = self.count_nodes()
        available = int(self.db.query_scalar(
            "SELECT COUNT(*) FROM proxy_nodes WHERE status='available' AND transparent=0", (), 0))
        task_rows = self.db.query_all("SELECT state FROM download_tasks")
        counts: dict[str, int] = {}
        for row in task_rows:
            counts[row["state"]] = counts.get(row["state"], 0) + 1
        return {
            "total_nodes": total_nodes,
            "available_nodes": available,
            "total_tasks": len(task_rows),
            "running_tasks": counts.get("running", 0) + counts.get("verifying", 0),
            "completed_tasks": counts.get("completed", 0),
            "history_count": self.count_history(),
            "windows_devices": self.count_devices("Windows"),
            "android_devices": self.count_devices("Android"),
            "online_devices": self.count_devices(online_only=True),
            "install_ok": int(self.db.query_scalar(
                "SELECT COUNT(*) FROM install_records WHERE install_ok=1", (), 0)),
        }
