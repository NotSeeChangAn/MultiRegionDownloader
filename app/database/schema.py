"""SQLite 表结构定义（初始化程序在 Database.initialize 中执行）。"""
from __future__ import annotations

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

-- 代理来源配置
CREATE TABLE IF NOT EXISTS proxy_sources (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT    NOT NULL,
    url           TEXT    NOT NULL UNIQUE,
    protocol_hint TEXT    NOT NULL DEFAULT 'mixed',
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_fetch_at TEXT,
    last_count    INTEGER NOT NULL DEFAULT 0,
    last_status   TEXT,
    notes         TEXT,
    created_at    TEXT    NOT NULL
);

-- 代理节点
CREATE TABLE IF NOT EXISTS proxy_nodes (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    host            TEXT    NOT NULL,
    port            INTEGER NOT NULL,
    protocol        TEXT    NOT NULL CHECK (protocol IN ('http','https','socks5')),
    username_enc    TEXT,
    password_enc    TEXT,
    country         TEXT,
    province        TEXT,
    city            TEXT,
    district        TEXT,
    exit_ip         TEXT,
    geo_country     TEXT,
    geo_province    TEXT,
    geo_city        TEXT,
    geo_district    TEXT,
    geo_precision   TEXT    NOT NULL DEFAULT 'unknown',
    geo_source      TEXT,
    geo_checked_at  TEXT,
    latency_ms      INTEGER,
    status          TEXT    NOT NULL DEFAULT 'unknown' CHECK (status IN ('unknown','available','unavailable')),
    last_checked_at TEXT,
    last_error      TEXT,
    transparent     INTEGER NOT NULL DEFAULT 0,
    source_id       INTEGER REFERENCES proxy_sources(id) ON DELETE SET NULL,
    is_manual       INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL,
    updated_at      TEXT    NOT NULL,
    UNIQUE (host, port, protocol)
);
CREATE INDEX IF NOT EXISTS idx_nodes_geo ON proxy_nodes (geo_country, geo_province, geo_city, geo_district);
CREATE INDEX IF NOT EXISTS idx_nodes_status ON proxy_nodes (status);
CREATE INDEX IF NOT EXISTS idx_nodes_exit_ip ON proxy_nodes (exit_ip);

-- 下载任务
CREATE TABLE IF NOT EXISTS download_tasks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    url            TEXT    NOT NULL,
    filename       TEXT    NOT NULL,
    save_dir       TEXT    NOT NULL,
    proxy_node_id  INTEGER REFERENCES proxy_nodes(id) ON DELETE SET NULL,
    req_country    TEXT,
    req_province   TEXT,
    req_city       TEXT,
    req_district   TEXT,
    threads        INTEGER NOT NULL DEFAULT 4,
    max_retries    INTEGER NOT NULL DEFAULT 3,
    max_speed_kbps INTEGER NOT NULL DEFAULT 0,
    verify_mode    TEXT    NOT NULL DEFAULT 'size' CHECK (verify_mode IN ('none','size','sha256')),
    expected_sha256 TEXT,
    state          TEXT    NOT NULL DEFAULT 'pending',
    downloaded_bytes INTEGER NOT NULL DEFAULT 0,
    total_bytes    INTEGER NOT NULL DEFAULT 0,
    speed_bps      REAL    NOT NULL DEFAULT 0,
    exit_ip        TEXT,
    geo_summary    TEXT,
    error          TEXT,
    retry_count    INTEGER NOT NULL DEFAULT 0,
    etag           TEXT,
    last_modified  TEXT,
    supports_range INTEGER NOT NULL DEFAULT -1,
    part_path      TEXT,
    segments_json  TEXT,
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    started_at     TEXT,
    finished_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_state ON download_tasks (state);

-- 下载历史
CREATE TABLE IF NOT EXISTS download_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER,
    software_name  TEXT,
    url            TEXT    NOT NULL,
    filename       TEXT    NOT NULL,
    file_size      INTEGER NOT NULL DEFAULT 0,
    start_time     TEXT,
    end_time       TEXT,
    proxy_node_id  INTEGER,
    proxy_label    TEXT,
    exit_ip        TEXT,
    geo_summary    TEXT,
    avg_speed_bps  REAL    NOT NULL DEFAULT 0,
    result         TEXT    NOT NULL,
    verify_result  TEXT,
    sha256         TEXT,
    save_path      TEXT,
    req_region     TEXT,
    created_at     TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_history_end ON download_history (end_time);
CREATE INDEX IF NOT EXISTS idx_history_geo ON download_history (geo_summary);

-- IP 地理位置检测记录（缓存 + 审计）
CREATE TABLE IF NOT EXISTS ip_geo_records (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ip          TEXT    NOT NULL,
    country     TEXT,
    province    TEXT,
    city        TEXT,
    district    TEXT,
    isp         TEXT,
    precision   TEXT    NOT NULL DEFAULT 'unknown',
    source      TEXT    NOT NULL,
    raw_json    TEXT,
    checked_at  TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_geo_ip ON ip_geo_records (ip, checked_at DESC);

-- 软件设置
CREATE TABLE IF NOT EXISTS app_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT NOT NULL
);

-- 测试设备（Windows 本机/授权测试环境、Android 真机与模拟器）
CREATE TABLE IF NOT EXISTS test_devices (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    name         TEXT    NOT NULL,
    platform     TEXT    NOT NULL CHECK (platform IN ('Windows','Android')),
    kind         TEXT    NOT NULL DEFAULT 'physical',   -- physical / emulator / vm / local
    serial       TEXT,                                  -- ADB serial 或 Windows 本机标识
    model        TEXT,
    os_version   TEXT,
    connection   TEXT    NOT NULL DEFAULT 'manual',     -- local / usb / tcp / emulator / manual
    adb_host     TEXT,
    status       TEXT    NOT NULL DEFAULT 'unknown',    -- online / offline / unauthorized / unknown
    authorized   INTEGER NOT NULL DEFAULT 0,
    notes        TEXT,
    last_seen_at TEXT,
    created_at   TEXT    NOT NULL,
    updated_at   TEXT    NOT NULL,
    UNIQUE (platform, serial)
);
CREATE INDEX IF NOT EXISTS idx_devices_platform ON test_devices (platform, status);

-- 测试会话：一条下载任务 + 一个网络出口 + 一台测试设备的绑定记录
CREATE TABLE IF NOT EXISTS test_sessions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        INTEGER REFERENCES download_tasks(id) ON DELETE SET NULL,
    device_id      INTEGER REFERENCES test_devices(id) ON DELETE SET NULL,
    software_name  TEXT,
    url            TEXT,
    filename       TEXT,
    exit_ip        TEXT,
    geo_summary    TEXT,
    req_region     TEXT,
    os             TEXT,
    download_state TEXT,
    install_state  TEXT NOT NULL DEFAULT 'none',   -- none / pending / installing / installed / failed / uninstalled
    note           TEXT,
    created_at     TEXT    NOT NULL,
    updated_at     TEXT    NOT NULL,
    finished_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_sessions_task ON test_sessions (task_id);
CREATE INDEX IF NOT EXISTS idx_sessions_device ON test_sessions (device_id);

-- 安装测试记录（Windows EXE/MSI 与 Android APK）
CREATE TABLE IF NOT EXISTS install_records (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    INTEGER REFERENCES test_sessions(id) ON DELETE SET NULL,
    device_id     INTEGER REFERENCES test_devices(id) ON DELETE SET NULL,
    software_name TEXT,
    file_path     TEXT,
    file_type     TEXT    NOT NULL CHECK (file_type IN ('exe','msi','apk','other')),
    file_sha256   TEXT,
    package_name  TEXT,
    install_ok    INTEGER NOT NULL DEFAULT 0,
    install_message TEXT,
    install_started_at TEXT,
    install_finished_at TEXT,
    launch_ok     INTEGER,
    launch_message TEXT,
    launch_pid    INTEGER,
    uninstall_ok  INTEGER,
    uninstall_message TEXT,
    uninstalled_at TEXT,
    created_at    TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_installs_session ON install_records (session_id);
CREATE INDEX IF NOT EXISTS idx_installs_device ON install_records (device_id);

-- 操作日志（重要操作审计，与运行日志分离）
CREATE TABLE IF NOT EXISTS operation_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    level      TEXT    NOT NULL DEFAULT 'INFO',
    action     TEXT    NOT NULL,
    target     TEXT,
    detail     TEXT,
    created_at TEXT    NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_oplogs_time ON operation_logs (created_at DESC);
"""
