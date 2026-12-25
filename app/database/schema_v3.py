"""数据库 v3：代理租约、浏览器会话、虚拟设备、网络审计、资源快照。

设计原则
- 只新增表/列，不改 v2 既有表结构，旧版本数据保持可读；
- 所有语句都要可重复执行（IF NOT EXISTS / 迁移前检查列）；
- 迁移前自动备份，失败回滚并还原备份。
"""
from __future__ import annotations

SCHEMA_V3_SQL = """
-- ---------------------------------------------------------------- 代理供应商
CREATE TABLE IF NOT EXISTS proxy_providers (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT NOT NULL UNIQUE,
    kind              TEXT NOT NULL DEFAULT 'list',      -- list / api / manual
    list_url          TEXT,
    api_url_template  TEXT,
    api_method        TEXT DEFAULT 'GET',
    api_headers_json  TEXT,
    api_key_enc       TEXT,
    api_result_path   TEXT,
    api_field_map_json TEXT,
    quota_per_day     INTEGER DEFAULT 0,
    used_today        INTEGER DEFAULT 0,
    enabled           INTEGER NOT NULL DEFAULT 1,
    last_fetch_at     TEXT,
    last_fetch_count  INTEGER DEFAULT 0,
    last_error        TEXT,
    created_at        TEXT,
    updated_at        TEXT
);

-- ---------------------------------------------------------------- 代理租约
CREATE TABLE IF NOT EXISTS proxy_leases (
    id            TEXT PRIMARY KEY,
    owner_type    TEXT NOT NULL,               -- task / browser / device / probe
    owner_id      TEXT NOT NULL,
    bind_key      TEXT,
    node_id       INTEGER,
    exit_ip       TEXT,
    exit_ip_version INTEGER,
    geo_json      TEXT,
    state         TEXT NOT NULL DEFAULT 'pending',  -- pending/active/released/failed/expired
    exclusive     INTEGER NOT NULL DEFAULT 1,
    verified_via  TEXT,
    created_at    TEXT,
    activated_at  TEXT,
    released_at   TEXT,
    bytes_in      INTEGER DEFAULT 0,
    bytes_out     INTEGER DEFAULT 0,
    conn_count    INTEGER DEFAULT 0,
    fail_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_lease_state ON proxy_leases (state, owner_type);
CREATE INDEX IF NOT EXISTS idx_lease_exitip ON proxy_leases (exit_ip, state);
CREATE INDEX IF NOT EXISTS idx_lease_node ON proxy_leases (node_id, state);

-- ---------------------------------------------------------------- 浏览器会话
CREATE TABLE IF NOT EXISTS browser_sessions (
    id              TEXT PRIMARY KEY,
    pid             INTEGER,
    hwnd            INTEGER,
    ctrl_port       INTEGER,
    gateway_port    INTEGER,
    user_data_dir   TEXT,
    ua              TEXT,
    locale          TEXT,
    timezone        TEXT,
    width           INTEGER,
    height          INTEGER,
    proxy_mode      TEXT DEFAULT 'lease',      -- lease / direct(禁止)
    current_lease_id TEXT,
    generation      INTEGER DEFAULT 0,
    state           TEXT DEFAULT 'starting',   -- starting/running/blocked/closed/crashed
    last_error      TEXT,
    created_at      TEXT,
    closed_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_session_state ON browser_sessions (state);

CREATE TABLE IF NOT EXISTS browser_tabs (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    title       TEXT,
    url         TEXT,
    nav_seq     INTEGER DEFAULT 0,
    created_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tab_session ON browser_tabs (session_id);

CREATE TABLE IF NOT EXISTS navigation_tasks (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL,
    tab_id        TEXT,
    url           TEXT NOT NULL,
    final_url     TEXT,
    nav_type      TEXT,
    is_main_frame INTEGER NOT NULL DEFAULT 1,
    lease_id      TEXT,
    parent_nav_id TEXT,
    started_at    TEXT,
    finished_at   TEXT,
    http_status   INTEGER,
    resource_count INTEGER DEFAULT 0,
    failed_count  INTEGER DEFAULT 0,
    exit_ip_seen  TEXT,
    state         TEXT DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_nav_session ON navigation_tasks (session_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_nav_state ON navigation_tasks (state);

-- ---------------------------------------------------------------- 虚拟设备
CREATE TABLE IF NOT EXISTS device_profiles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE,
    api_level     INTEGER NOT NULL DEFAULT 34,
    image_ref     TEXT NOT NULL,
    device_def    TEXT DEFAULT 'pixel_6',
    abi           TEXT DEFAULT 'x86_64',
    ram_mb        INTEGER DEFAULT 2048,
    cores         INTEGER DEFAULT 2,
    disk_mb       INTEGER DEFAULT 2048,
    sdcard_mb     INTEGER DEFAULT 0,
    width         INTEGER DEFAULT 1080,
    height        INTEGER DEFAULT 2400,
    dpi           INTEGER DEFAULT 420,
    gpu_mode      TEXT DEFAULT 'host',
    locale        TEXT DEFAULT 'zh-CN',
    timezone      TEXT DEFAULT 'Asia/Shanghai',
    language_props_json TEXT,
    is_default    INTEGER DEFAULT 0,
    created_at    TEXT
);

CREATE TABLE IF NOT EXISTS virtual_devices (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    name           TEXT NOT NULL UNIQUE,
    backend        TEXT NOT NULL DEFAULT 'avd',
    avd_name       TEXT,
    profile_id     INTEGER,
    serial         TEXT,
    port           INTEGER,
    data_dir       TEXT,
    state          TEXT NOT NULL DEFAULT 'CREATED',
    test_device_id INTEGER,
    lease_id       TEXT,
    gateway_port   INTEGER,
    http_proxy_url TEXT,
    last_error     TEXT,
    keep_reason    TEXT,
    created_at     TEXT,
    last_started_at TEXT,
    last_stopped_at TEXT,
    deleted_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_vdev_state ON virtual_devices (state);

-- ---------------------------------------------------------------- 审计与资源
CREATE TABLE IF NOT EXISTS net_audit (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    owner_type TEXT,
    owner_id   TEXT,
    bind_key   TEXT,
    host       TEXT,
    port       INTEGER,
    node_id    INTEGER,
    lease_id   TEXT,
    generation INTEGER,
    allowed    INTEGER NOT NULL DEFAULT 1,
    reason     TEXT,
    bytes_up   INTEGER DEFAULT 0,
    bytes_down INTEGER DEFAULT 0,
    duration_ms INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON net_audit (ts DESC);
CREATE INDEX IF NOT EXISTS idx_audit_owner ON net_audit (owner_type, owner_id, ts DESC);

CREATE TABLE IF NOT EXISTS resource_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              TEXT NOT NULL,
    ram_total_mb    INTEGER,
    ram_avail_mb    INTEGER,
    cpu_logical     INTEGER,
    cpu_load_pct    REAL,
    disk_free_gb_json TEXT,
    running_devices INTEGER,
    running_sessions INTEGER,
    allowed_running INTEGER,
    blocker         TEXT
);
CREATE INDEX IF NOT EXISTS idx_res_ts ON resource_snapshots (ts DESC);
"""

# v3 里对既有表的列追加（可重复执行）
COLUMN_ADDITIONS: dict[str, dict[str, str]] = {
    "proxy_nodes": {
        "provider_id": "INTEGER",
        "exit_ip_version": "INTEGER",
    },
    "download_tasks": {
        "proxy_lease_id": "TEXT",
    },
    "download_history": {
        "proxy_lease_id": "TEXT",
    },
    "navigation_tasks": {
        "generation": "INTEGER",
        "detail": "TEXT",
    },
    "virtual_devices": {
        "profile_snapshot_json": "TEXT",
        "last_probe_json": "TEXT",
        # v4：设备网络与出口锁定状态
        "net_mode": "TEXT",
        "net_locked": "INTEGER",
        "net_status_json": "TEXT",
        "net_checked_at": "TEXT",
        "lease_bound_at": "TEXT",
    },
}

# v4：设备网络事件（启动锁定、租约变更、阻断、恢复、验证结论）
SCHEMA_V4_SQL = """
CREATE TABLE IF NOT EXISTS device_net_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    device_id  INTEGER NOT NULL,
    lease_id   TEXT,
    event      TEXT NOT NULL,          -- start/lock/lease/block/resume/verify/stop/error
    verdict    TEXT,                   -- ok/leak/mismatch/blocked/unknown
    detail     TEXT
);
CREATE INDEX IF NOT EXISTS idx_dnevent_device ON device_net_events (device_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_dnevent_ts ON device_net_events (ts DESC);
"""

DEFAULT_PROFILES = [
    ("Pixel 6 · 1080p", 34, "system-images;android-34;google_apis;x86_64", "pixel_6",
     "x86_64", 2048, 2, 2048, 0, 1080, 2400, 420, "host", "zh-CN", "Asia/Shanghai", 1),
    ("低配省内存 · 720p", 34, "system-images;android-34;google_apis;x86_64", "pixel_4",
     "x86_64", 1536, 1, 2048, 0, 720, 1280, 320, "swiftshader_indirect", "zh-CN", "Asia/Shanghai", 0),
    ("高配 · 1440p", 34, "system-images;android-34;google_apis;x86_64", "pixel_7",
     "x86_64", 3072, 4, 4096, 0, 1440, 3200, 560, "host", "zh-CN", "Asia/Shanghai", 0),
]


def seed_profiles(conn) -> None:
    """写入默认设备模板（已存在则跳过）。"""
    from app.utils.helpers import now_iso

    count = conn.execute("SELECT COUNT(*) FROM device_profiles").fetchone()[0]
    if count:
        return
    ts = now_iso()
    conn.executemany(
        "INSERT INTO device_profiles(name, api_level, image_ref, device_def, abi, ram_mb,"
        " cores, disk_mb, sdcard_mb, width, height, dpi, gpu_mode, locale, timezone,"
        " is_default, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [row + (ts,) for row in DEFAULT_PROFILES],
    )
