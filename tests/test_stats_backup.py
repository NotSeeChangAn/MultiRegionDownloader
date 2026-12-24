"""数据统计、CSV 导出、数据库备份/恢复测试。"""
from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database.backup import BackupError, backup_database, restore_database, validate_backup
from app.database.db import Database
from app.database.repository import Repository
from app.utils.export import export_stats_csv

TMP = Path(tempfile.mkdtemp(prefix="mrd_stats_"))
db = Database(TMP / "test.db")
repo = Repository(db)

print("== 0. 空库统计（不得伪造独立用户） ==")
empty = repo.statistics_summary()
print("empty downloads:", empty["downloads"], "installs:", empty["installs"])
assert empty["downloads"]["total"] == 0 and empty["installs"]["total"] == 0
assert repo.get_setting("stats_api_independent_users") == ""

print("== 1. 构造任务/设备/安装数据 ==")
local = repo.add_device({
    "platform": "Windows", "kind": "local", "name": "测试本机", "serial": "test-host",
    "model": "PC", "os_version": "Windows 11", "connection": "local", "status": "online", "authorized": 1,
})
task_a = repo.create_task({"url": "https://example.com/a.zip", "filename": "a.zip", "save_dir": str(TMP),
                           "software_name": "A 软件", "state": "completed", "verify_mode": "none",
                           "device_id": local})
task_b = repo.create_task({"url": "https://example.com/a.zip", "filename": "a.zip", "save_dir": str(TMP),
                           "software_name": "A 软件", "state": "failed", "verify_mode": "none",
                           "device_id": local})
repo.add_history({
    "task_id": task_a, "software_name": "A 软件", "url": "https://example.com/a.zip",
    "filename": "a.zip", "file_size": 100, "start_time": "2026-12-12 10:00:00",
    "end_time": "2026-12-12 10:01:00", "proxy_node_id": 1, "proxy_label": "美国-西雅图",
    "exit_ip": "1.1.1.1", "geo_summary": "美国/华盛顿州/西雅图",
    "avg_speed_bps": 100.0, "result": "成功", "verify_result": "未校验",
    "save_path": str(TMP / "a.zip"), "device_id": local, "device_name": "测试本机",
})
repo.add_history({
    "task_id": task_b, "software_name": "A 软件", "url": "https://example.com/a.zip",
    "filename": "a.zip", "file_size": 100, "start_time": "2026-12-12 11:00:00",
    "end_time": "2026-12-12 11:00:10", "exit_ip": "2.2.2.2",
    "geo_summary": "美国/弗吉尼亚州/阿什本", "result": "failed", "verify_result": "未校验",
    "save_path": str(TMP / "a.zip"), "device_id": local, "device_name": "测试本机",
})
repo.add_install({"session_id": None, "device_id": local, "software_name": "A 软件",
                  "file_path": str(TMP / "a.zip"), "file_type": "exe", "file_sha256": "0" * 64,
                  "install_ok": 1, "launch_ok": 1, "uninstall_ok": 0})

stats = repo.statistics_summary()
print("downloads:", stats["downloads"])
print("installs:", stats["installs"])
print("devices:", stats["devices"])
print("by_region:", stats["by_region"])
assert stats["downloads"]["total"] == 2
assert stats["downloads"]["completed"] == 1 and stats["downloads"]["failed"] == 1
assert stats["installs"]["ok"] == 1 and stats["installs"]["launched"] == 1
assert stats["by_region"][0]["region"] == "美国/华盛顿州/西雅图"
assert stats["by_exit"][0]["exit_ip"] in ("1.1.1.1", "2.2.2.2")

print("== 2. CSV 导出（含指标口径、未接入声明） ==")
csv_path = TMP / "stats.csv"
export_stats_csv(repo, csv_path)
text = csv_path.read_text(encoding="utf-8-sig")
print(text[:160].replace("\n", " | "))
assert "指标口径" in text and "未接入/未验证" in text and "第三方独立用户" in text

print("== 3. 备份 → 改动 → 恢复 ==")
backup = TMP / "backup.db"
backup_database(db.path, backup)
validate_backup(backup)
print("backup ok:", backup.stat().st_size, "bytes")
repo.set_setting("ui_theme", "light")
assert repo.get_setting("ui_theme") == "light"
db.close()
restore_database(backup, db.path)
db2 = Database(db.path)
repo2 = Repository(db2)
print("restored theme:", repo2.get_setting("ui_theme"), "history:", repo2.count_history())
assert repo2.get_setting("ui_theme") == "dark"
assert repo2.count_history() == 2
db2.close()

print("== 4. 非法备份被拒绝 ==")
bad = TMP / "bad.db"
bad.write_bytes(b"not a sqlite database")
try:
    validate_backup(bad)
    raise AssertionError("非法备份不应通过校验")
except BackupError as exc:
    print("拒绝：", exc)

print("RESULT: PASS")
shutil.rmtree(TMP, ignore_errors=True)
