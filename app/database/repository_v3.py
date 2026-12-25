"""v3 数据访问扩展：供应商、租约、浏览器会话/导航、虚拟设备、审计、资源快照。

以 Mixin 方式挂到 ``Repository`` 上，避免改动既有 649 行仓储代码的语义。
所有方法只操作 v3 新增表，v2 表仍由原 ``Repository`` 负责。
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Iterable, Sequence

from app.utils.helpers import now_iso


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def _drop_none(cols: list[str], values: list[Any]) -> tuple[list[str], list[Any]]:
    """去掉 None 字段，让数据库默认值（DEFAULT）生效，避免 NOT NULL 冲突。"""
    kept_cols: list[str] = []
    kept_values: list[Any] = []
    for col, value in zip(cols, values):
        if value is None:
            continue
        kept_cols.append(col)
        kept_values.append(value)
    return kept_cols, kept_values


class RepositoryV3Mixin:
    # ------------------------------------------------------------ 供应商
    def list_providers(self, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM proxy_providers"
        if enabled_only:
            sql += " WHERE enabled=1"
        sql += " ORDER BY id"
        return [dict(r) for r in self.db.query_all(sql)]

    def get_provider(self, provider_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM proxy_providers WHERE id=?", (provider_id,))
        return dict(row) if row else None

    def upsert_provider(self, data: dict[str, Any]) -> int:
        existing = self.db.query_one(
            "SELECT id FROM proxy_providers WHERE name=?", (data["name"],)
        )
        ts = now_iso()
        fields = {
            "name": data["name"],
            "kind": data.get("kind", "list"),
            "list_url": data.get("list_url"),
            "api_url_template": data.get("api_url_template"),
            "api_method": data.get("api_method", "GET"),
            "api_headers_json": data.get("api_headers_json"),
            "api_key_enc": data.get("api_key_enc"),
            "api_result_path": data.get("api_result_path"),
            "api_field_map_json": data.get("api_field_map_json"),
            "quota_per_day": int(data.get("quota_per_day") or 0),
            "enabled": int(data.get("enabled", 1)),
            "updated_at": ts,
        }
        if existing:
            sets = ", ".join(f"{k}=?" for k in fields)
            self.db.execute(
                f"UPDATE proxy_providers SET {sets} WHERE id=?",
                list(fields.values()) + [existing["id"]],
            )
            return int(existing["id"])
        fields["created_at"] = ts
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        return self.db.execute(
            f"INSERT INTO proxy_providers({cols}) VALUES({marks})", list(fields.values())
        )

    def delete_provider(self, provider_id: int) -> None:
        self.db.execute("DELETE FROM proxy_providers WHERE id=?", (provider_id,))

    def mark_provider_fetch(self, provider_id: int, count: int, error: str | None = None) -> None:
        self.db.execute(
            "UPDATE proxy_providers SET last_fetch_at=?, last_fetch_count=?, last_error=?,"
            " used_today=used_today+1, updated_at=? WHERE id=?",
            (now_iso(), int(count), error, now_iso(), provider_id),
        )

    # ------------------------------------------------------------ 租约
    def create_lease(self, lease: dict[str, Any]) -> str:
        lease_id = lease.get("id") or new_id("lease")
        self.db.execute(
            "INSERT INTO proxy_leases(id, owner_type, owner_id, bind_key, node_id, exit_ip,"
            " exit_ip_version, geo_json, state, exclusive, verified_via, created_at, fail_reason)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                lease_id, lease["owner_type"], str(lease["owner_id"]), lease.get("bind_key"),
                lease.get("node_id"), lease.get("exit_ip"), lease.get("exit_ip_version"),
                json.dumps(lease.get("geo") or {}, ensure_ascii=False),
                lease.get("state", "pending"), int(lease.get("exclusive", 1)),
                lease.get("verified_via"), lease.get("created_at") or now_iso(),
                lease.get("fail_reason"),
            ),
        )
        return lease_id

    def update_lease(self, lease_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "geo" in fields:
            fields["geo_json"] = json.dumps(fields.pop("geo") or {}, ensure_ascii=False)
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE proxy_leases SET {sets} WHERE id=?", list(fields.values()) + [lease_id])

    def get_lease(self, lease_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM proxy_leases WHERE id=?", (lease_id,))
        return dict(row) if row else None

    def list_leases(self, state: str | None = None, owner_type: str | None = None,
                    limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM proxy_leases WHERE 1=1"
        params: list[Any] = []
        if state:
            sql += " AND state=?"
            params.append(state)
        if owner_type:
            sql += " AND owner_type=?"
            params.append(owner_type)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    def count_active_exit_ip(self, exit_ip: str) -> int:
        if not exit_ip:
            return 0
        return int(self.db.query_scalar(
            "SELECT COUNT(*) FROM proxy_leases WHERE state='active' AND exit_ip=?", (exit_ip,), 0
        ))

    def active_leases_by_node(self) -> dict[int, int]:
        rows = self.db.query_all(
            "SELECT node_id, COUNT(*) AS n FROM proxy_leases WHERE state='active' GROUP BY node_id"
        )
        return {int(r["node_id"]): int(r["n"]) for r in rows if r["node_id"] is not None}

    def release_stale_leases(self, ttl_minutes: int = 120) -> int:
        """回收超期未释放的租约（进程崩溃/异常退出兜底）。"""
        import datetime as _dt

        cutoff = (_dt.datetime.now() - _dt.timedelta(minutes=max(1, ttl_minutes))).isoformat(timespec="seconds")
        cur = self.db.execute(
            "UPDATE proxy_leases SET state='expired', released_at=? WHERE state IN ('pending','active')"
            " AND created_at < ?",
            (now_iso(), cutoff),
        )
        return int(cur or 0)

    def lease_usage(self, lease_id: str, bytes_in: int, bytes_out: int, conns: int) -> None:
        self.db.execute(
            "UPDATE proxy_leases SET bytes_in=bytes_in+?, bytes_out=bytes_out+?,"
            " conn_count=conn_count+? WHERE id=?",
            (int(bytes_in), int(bytes_out), int(conns), lease_id),
        )

    # ------------------------------------------------------------ 浏览器会话
    def create_browser_session(self, data: dict[str, Any]) -> str:
        session_id = data.get("id") or new_id("sess")
        self.db.execute(
            "INSERT INTO browser_sessions(id, pid, hwnd, ctrl_port, gateway_port, user_data_dir,"
            " ua, locale, timezone, width, height, proxy_mode, state, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                session_id, data.get("pid"), data.get("hwnd"), data.get("ctrl_port"),
                data.get("gateway_port"), data.get("user_data_dir"), data.get("ua"),
                data.get("locale"), data.get("timezone"), data.get("width"), data.get("height"),
                data.get("proxy_mode", "lease"), data.get("state", "starting"),
                data.get("created_at") or now_iso(),
            ),
        )
        return session_id

    def update_browser_session(self, session_id: str, **fields: Any) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE browser_sessions SET {sets} WHERE id=?",
                        list(fields.values()) + [session_id])

    def get_browser_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM browser_sessions WHERE id=?", (session_id,))
        return dict(row) if row else None

    def list_browser_sessions(self, state: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM browser_sessions"
        params: list[Any] = []
        if state:
            sql += " WHERE state=?"
            params.append(state)
        sql += " ORDER BY created_at DESC"
        return [dict(r) for r in self.db.query_all(sql, params)]

    def create_tab(self, session_id: str, title: str = "", url: str = "") -> str:
        tab_id = new_id("tab")
        self.db.execute(
            "INSERT INTO browser_tabs(id, session_id, title, url, created_at) VALUES(?,?,?,?,?)",
            (tab_id, session_id, title, url, now_iso()),
        )
        return tab_id

    def update_tab(self, tab_id: str, **fields: Any) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE browser_tabs SET {sets} WHERE id=?", list(fields.values()) + [tab_id])

    # ------------------------------------------------------------ 导航
    def create_navigation(self, data: dict[str, Any]) -> str:
        nav_id = data.get("id") or new_id("nav")
        self.db.execute(
            "INSERT INTO navigation_tasks(id, session_id, tab_id, url, final_url, nav_type,"
            " is_main_frame, lease_id, parent_nav_id, started_at, state)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                nav_id, data["session_id"], data.get("tab_id"), data["url"], data.get("final_url"),
                data.get("nav_type"), int(data.get("is_main_frame", 1)), data.get("lease_id"),
                data.get("parent_nav_id"), data.get("started_at") or now_iso(),
                data.get("state", "pending"),
            ),
        )
        return nav_id

    def update_navigation(self, nav_id: str, **fields: Any) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE navigation_tasks SET {sets} WHERE id=?", list(fields.values()) + [nav_id])

    def list_navigations(self, session_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        sql = "SELECT * FROM navigation_tasks"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id=?"
            params.append(session_id)
        sql += " ORDER BY started_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    # ------------------------------------------------------------ 设备档案
    def list_device_profiles(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query_all("SELECT * FROM device_profiles ORDER BY id")]

    def get_device_profile(self, profile_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM device_profiles WHERE id=?", (profile_id,))
        return dict(row) if row else None

    def add_device_profile(self, data: dict[str, Any]) -> int:
        cols = ["name", "api_level", "image_ref", "device_def", "abi", "ram_mb", "cores",
                "disk_mb", "sdcard_mb", "width", "height", "dpi", "gpu_mode", "locale",
                "timezone", "language_props_json", "is_default", "created_at"]
        values = [data.get(c) if c not in ("created_at",) else now_iso() for c in cols]
        cols, values = _drop_none(cols, values)
        return self.db.execute(
            f"INSERT INTO device_profiles({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
            values,
        )

    def delete_device_profile(self, profile_id: int) -> None:
        self.db.execute("DELETE FROM device_profiles WHERE id=?", (profile_id,))

    # ------------------------------------------------------------ 虚拟设备
    def create_virtual_device(self, data: dict[str, Any]) -> int:
        cols = ["name", "backend", "avd_name", "profile_id", "serial", "port", "data_dir",
                "state", "test_device_id", "lease_id", "gateway_port", "http_proxy_url",
                "last_error", "keep_reason", "created_at", "last_started_at",
                "last_stopped_at", "deleted_at"]
        values = [data.get(c) if c != "created_at" else (data.get("created_at") or now_iso())
                  for c in cols]
        cols, values = _drop_none(cols, values)
        return self.db.execute(
            f"INSERT INTO virtual_devices({', '.join(cols)}) VALUES({', '.join('?' for _ in cols)})",
            values,
        )

    def update_virtual_device(self, device_id: int, **fields: Any) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE virtual_devices SET {sets} WHERE id=?",
                        list(fields.values()) + [device_id])

    def get_virtual_device(self, device_id: int) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM virtual_devices WHERE id=?", (device_id,))
        return dict(row) if row else None

    def find_virtual_device(self, name: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM virtual_devices WHERE name=?", (name,))
        return dict(row) if row else None

    def list_virtual_devices(self, include_deleted: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM virtual_devices"
        if not include_deleted:
            sql += " WHERE state != 'DELETED'"
        sql += " ORDER BY id"
        return [dict(r) for r in self.db.query_all(sql)]

    def count_virtual_devices(self, include_deleted: bool = False,
                              only_running: bool = False) -> int:
        sql = "SELECT COUNT(*) FROM virtual_devices WHERE 1=1"
        params: list[Any] = []
        if not include_deleted:
            sql += " AND state != 'DELETED'"
        if only_running:
            sql += " AND state IN ('STARTING','RUNNING')"
        return int(self.db.query_scalar(sql, params, 0))

    # ------------------------------------------------------------ 审计
    def add_audit_rows(self, rows: Sequence[dict[str, Any]]) -> None:
        if not rows:
            return
        self.db.executemany(
            "INSERT INTO net_audit(ts, owner_type, owner_id, bind_key, host, port, node_id,"
            " lease_id, generation, allowed, reason, bytes_up, bytes_down, duration_ms)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    r.get("ts") or now_iso(), r.get("owner_type"), r.get("owner_id"),
                    r.get("bind_key"), r.get("host"), r.get("port"), r.get("node_id"),
                    r.get("lease_id"), r.get("generation"), int(r.get("allowed", 1)),
                    r.get("reason"), int(r.get("bytes_up") or 0),
                    int(r.get("bytes_down") or 0), int(r.get("duration_ms") or 0),
                )
                for r in rows
            ],
        )

    # ------------------------------------------------------------ 设备网络事件
    def add_net_event(self, device_id: int, event: str, verdict: str = "",
                      detail: str = "", lease_id: str | None = None) -> None:
        try:
            self.db.execute(
                "INSERT INTO device_net_events(ts, device_id, lease_id, event, verdict, detail)"
                " VALUES(?,?,?,?,?,?)",
                (now_iso(), int(device_id), lease_id, str(event), verdict or "", detail or ""),
            )
        except Exception:  # noqa: BLE001
            # 事件日志失败不能影响设备控制流程
            pass

    def list_net_events(self, device_id: int | None = None, limit: int = 200) -> list[dict[str, Any]]:
        sql = "SELECT * FROM device_net_events WHERE 1=1"
        params: list[Any] = []
        if device_id is not None:
            sql += " AND device_id=?"
            params.append(int(device_id))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    def list_audit(self, owner_type: str | None = None, owner_id: str | None = None,
                   allowed: int | None = None, limit: int = 300) -> list[dict[str, Any]]:
        sql = "SELECT * FROM net_audit WHERE 1=1"
        params: list[Any] = []
        if owner_type:
            sql += " AND owner_type=?"
            params.append(owner_type)
        if owner_id:
            sql += " AND owner_id=?"
            params.append(owner_id)
        if allowed is not None:
            sql += " AND allowed=?"
            params.append(int(allowed))
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query_all(sql, params)]

    def purge_audit(self, keep_days: int = 30) -> int:
        import datetime as _dt

        cutoff = (_dt.datetime.now() - _dt.timedelta(days=max(1, keep_days))).isoformat(timespec="seconds")
        cur = self.db.execute("DELETE FROM net_audit WHERE ts < ?", (cutoff,))
        return int(cur or 0)

    # ------------------------------------------------------------ 资源快照
    def add_resource_snapshot(self, data: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT INTO resource_snapshots(ts, ram_total_mb, ram_avail_mb, cpu_logical,"
            " cpu_load_pct, disk_free_gb_json, running_devices, running_sessions,"
            " allowed_running, blocker) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                data.get("ts") or now_iso(), data.get("ram_total_mb"), data.get("ram_avail_mb"),
                data.get("cpu_logical"), data.get("cpu_load_pct"),
                data.get("disk_free_gb_json"), data.get("running_devices"),
                data.get("running_sessions"), data.get("allowed_running"), data.get("blocker"),
            ),
        )

    def list_resource_snapshots(self, limit: int = 120) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.query_all(
            "SELECT * FROM resource_snapshots ORDER BY id DESC LIMIT ?", (int(limit),)
        )]
