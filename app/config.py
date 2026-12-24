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
VERSION = "1.2.0"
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

for _d in (DATA_DIR, LOG_DIR, EXPORT_DIR):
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
}

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36 MultiRegionDownloader/1.0"
APP_TITLE_SUFFIX = "· 真实出口 IP"
