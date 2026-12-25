"""全局配置、路径与默认设置。

所有用户数据默认保存在本地：优先使用程序目录下的 data/，不可写时回退到
%LOCALAPPDATA%\\MultiRegionDownloader\\data。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "多地区下载与安装测试平台"
APP_NAME_EN = "MultiRegionDownloader"
VERSION = "1.4.0"
ORG = "MultiRegionDownloader"

PROTOCOLS = ("http", "https", "socks5")
PROTOCOL_LABELS = {"http": "HTTP", "https": "HTTPS", "socks5": "SOCKS5"}

# 任务状态
TASK_PENDING = "pending"
TASK_VERIFYING = "verifying"
TASK_RUNNING = "running"
TASK_PAUSED = "paused"
TASK_COMPLETED = "completed"
TASK_FAILED = "failed"
TASK_CANCELLED = "cancelled"
TASK_STATES = (
    TASK_PENDING, TASK_VERIFYING, TASK_RUNNING, TASK_PAUSED,
    TASK_COMPLETED, TASK_FAILED, TASK_CANCELLED,
)
STATE_LABELS = {
    TASK_PENDING: "等待中",
    TASK_VERIFYING: "验证出口 IP",
    TASK_RUNNING: "下载中",
    TASK_PAUSED: "已暂停",
    TASK_COMPLETED: "已完成",
    TASK_FAILED: "失败",
    TASK_CANCELLED: "已取消",
}

# 节点状态
NODE_UNKNOWN = "unknown"
NODE_AVAILABLE = "available"
NODE_UNAVAILABLE = "unavailable"
NODE_STATES = (NODE_UNKNOWN, NODE_AVAILABLE, NODE_UNAVAILABLE)
NODE_STATE_LABELS = {NODE_UNKNOWN: "未检测", NODE_AVAILABLE: "可用", NODE_UNAVAILABLE: "不可用"}

# 地理定位精度（可信程度）
GEO_PRECISION_DISTRICT = "district"   # 已验证到区县
GEO_PRECISION_CITY = "city"           # 仅能确认到城市
GEO_PRECISION_PROVINCE = "province"   # 仅能确认到省份
GEO_PRECISION_COUNTRY = "country"     # 仅能确认到国家
GEO_PRECISION_UNKNOWN = "unknown"     # 无法确认
GEO_PRECISION_LABELS = {
    GEO_PRECISION_DISTRICT: "区县级",
    GEO_PRECISION_CITY: "市级",
    GEO_PRECISION_PROVINCE: "省级",
    GEO_PRECISION_COUNTRY: "国家级",
    GEO_PRECISION_UNKNOWN: "未知",
}
GEO_PRECISION_RANK = {
    GEO_PRECISION_UNKNOWN: 0,
    GEO_PRECISION_COUNTRY: 1,
    GEO_PRECISION_PROVINCE: 2,
    GEO_PRECISION_CITY: 3,
    GEO_PRECISION_DISTRICT: 4,
}


def _program_dir() -> Path:
    """程序所在目录（PyInstaller 打包后为 exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _program_dir()
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))

def _pick_data_dir() -> Path:
    for candidate in (BASE_DIR / "data", Path(os.environ.get("LOCALAPPDATA", str(BASE_DIR))) / APP_NAME_EN / "data"):
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return candidate
        except OSError:
            continue
    return Path.cwd()


DATA_DIR = _pick_data_dir()
LOG_DIR = DATA_DIR.parent / "logs"
EXPORT_DIR = DATA_DIR / "exports"
DOWNLOAD_DIR_DEFAULT = Path.home() / "Downloads" / APP_NAME_EN

DB_PATH = DATA_DIR / "app.db"
LOG_PATH = LOG_DIR / "app.log"
STYLES_PATH = RESOURCE_DIR / "resources" / "styles" / "app.qss"
ICON_PATH = RESOURCE_DIR / "resources" / "icons" / "app.ico"
CUSTOM_GEO_CSV = DATA_DIR / "custom_geo.csv"
QQWRY_DAT = DATA_DIR / "qqwry.dat"
# 打包进 EXE 的离线地理库（用户数据目录没有 qqwry.dat 时回退使用）
QQWRY_BUNDLED = RESOURCE_DIR / "resources" / "geo" / "qqwry.dat"

# 运行期数据（SDK / AVD / 浏览器配置 / 录像），一律放在可写目录，不进安装包
RUNTIME_DIR = DATA_DIR.parent / "runtime"
ANDROID_DIR = RUNTIME_DIR / "android"
AVD_HOME = ANDROID_DIR / "avd"
BROWSER_DIR = RUNTIME_DIR / "browser"
COOKIE_DIR = RUNTIME_DIR / "cookies"
RECORD_DIR = RUNTIME_DIR / "recordings"

for _d in (DATA_DIR, LOG_DIR, EXPORT_DIR, RUNTIME_DIR, ANDROID_DIR, AVD_HOME,
           BROWSER_DIR, COOKIE_DIR, RECORD_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------- 默认设置
DEFAULT_SETTINGS: dict[str, str] = {
    "download_dir": str(DOWNLOAD_DIR_DEFAULT),
    "max_concurrent_tasks": "3",
    "default_threads": "4",
    "default_max_retries": "3",
    "max_speed_kbps": "0",                 # 每个任务限速，0 = 不限
    "ip_check_interval_sec": "30",          # 下载过程中代理健康检查间隔
    "proxy_auto_update_minutes": "60",      # 自动采集间隔
    "auto_collect_enabled": "0",            # 是否启用定时采集
    "geo_cache_ttl_hours": "168",           # 地理缓存有效期
    "geo_verify_before_task": "1",
    "auto_resume_on_start": "1",            # 重启后把未完成任务恢复为可继续
    "auto_start": "0",                      # 开机启动
    "minimize_to_tray": "1",
    "log_level": "INFO",
    "allow_private_targets": "0",           # 仅测试用：允许下载内网地址
    "check_transparent_proxy": "1",
    "proxy_test_timeout_sec": "10",
    "proxy_test_concurrency": "16",
    "collector_max_candidates": "80",       # 每次采集最多保留候选数量
    "collector_test_after_fetch": "1",
    "ui_theme": "dark",
    # 手机屏幕预览窗口：每一次启动都随机一台设备
    "phone_on_start": "1",
    # 远程更新（GitHub Releases）
    "auto_check_update": "1",
    "update_owner": "NotSeeChangAn",
    "update_repo": "MultiRegionDownloader",
    "update_proxy": "",
    "update_threads": "6",          # 分段并发数（单连接被限速，多段能显著提速）
    "update_mirror": "1",           # 直连时是否尝试国内镜像
    "update_last_check": "",
    "update_skipped_version": "",
    "update_token": "",
    # ADB（Android 调试桥）可执行文件路径，留空则自动搜索 PATH 与常见位置
    "adb_path": "",
    "adb_timeout_sec": "30",
    # 开发者后台（第三方统计）授权接口：留空表示未接入，统计页不会给出“独立用户”数字
    "stats_api_url": "",
    "stats_api_token": "",
    "stats_api_last_sync": "",
    "stats_api_last_result": "",
    "stats_api_independent_users": "",
    "stats_api_note": "",
    # ---------------- v1.3：出口探测与泄漏取证（T-02/T-03/T-04） ----------------
    "echo_endpoints": "",                 # 逗号分隔自定义回显端点，空=内置列表（含 IPv6）
    "leak_check_endpoints": "",           # 逗号分隔请求头取证端点，空=内置列表
    "verify_require_baseline": "0",       # 1=拿不到直连基线时拒绝使用节点（严格模式）
    "collector_trust_env": "0",           # 采集列表时是否沿用系统代理
    # ---------------- v1.3：代理租约与网关（T-08~T-15） ----------------
    "lease_exclusive": "1",               # 同一出口 IP 同一时刻只服务一个租约
    "lease_dedupe_exit_ip": "1",          # 按“实际出口 IP”去重，而不只是节点 ID
    "lease_warm_pool": "2",               # 预热池目标数量
    "lease_fail_cooldown_min": "10",      # 节点失败冷却（分钟）
    "lease_ttl_min": "120",               # 租约最长存活（分钟），到期回收防泄漏
    "gateway_deny_ports": "25,465,587",   # 网关禁止的远端端口（防被当邮件出口）
    "gateway_max_conns": "512",           # 单网关并发连接上限
    # ---------------- v1.3：内置浏览器（T-16~T-25） ----------------
    "browser_tabs_per_session": "1",      # 1=一标签一进程（隔离最强）
    "browser_reassign_on_reload": "1",
    "browser_reassign_on_history": "1",
    "browser_spa_route_as_nav": "0",
    "browser_kill_tunnels_on_switch": "1",
    "browser_lease_timeout_ms": "1500",
    "browser_home_page": "about:blank",
    "browser_max_sessions": "6",
    "browser_user_agent": "",
    # ---------------- v1.3：Android 虚拟设备（T-26~T-41） ----------------
    "android_sdk_root": "",
    "android_java_home": "",
    "avd_home": str(AVD_HOME),
    "scrcpy_path": "",
    "device_manage_limit": "10",          # 台账上限
    "max_running_devices": "0",           # 0=按资源公式自动
    "device_ram_mb_default": "2048",
    "device_cores_default": "2",
    "device_start_stagger_ms": "3000",
    "device_boot_timeout_sec": "180",
    "device_gateway_enabled": "1",
    "device_proxy_mode": "http_proxy",    # http_proxy / guest_vpn / off（历史值，保留兼容）
    "device_net_mode": "netlock",         # netlock（设备内 OUTPUT 白名单）/ http_proxy_only
    "device_watchdog_sec": "20",          # 租约/网关看护周期
    "device_probe_interval_min": "10",    # 设备出口复检间隔
    "screen_max_size": "1024",
    "screen_max_fps": "30",
    # ---------------- v1.3：网络与资源（T-42~T-46） ----------------
    "egress_force_ipv4": "1",
    "net_audit_retention_days": "30",
    "resource_sample_sec": "3",
    "resource_reserve_mb": "0",           # 0=按 max(4096, 25% 总内存) 计算
    "nav_audit_retention_days": "30",
}

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36 MultiRegionDownloader/1.0"
APP_TITLE_SUFFIX = "· 真实出口 IP"
