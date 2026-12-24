"""Android 设备与 APK 安装链路测试（使用测试替身 adb，不代表真实设备验收）。"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TMP = Path(tempfile.mkdtemp(prefix="mrd_devices_"))
os.environ["FAKE_ADB_STATE"] = str(TMP / "fake_adb_state.json")
os.environ["PYTHONPATH"] = str(ROOT)

from app.database.db import Database
from app.database.repository import Repository
from app.devices.manager import DeviceManager
from app.testing.service import InstallTestService
from app.utils.helpers import now_iso

DB = TMP / "test.db"
db = Database(DB)
repo = Repository(db)
devices = DeviceManager(repo)
installs = InstallTestService(repo, devices)

FAKE_ADB = str((ROOT / "tests" / "fake_adb.bat"))

print("== 1. Windows 本机自动登记 ==")
local = devices.ensure_local_device()
print("local:", local["id"], local["name"], local["status"], local["authorized"])
assert local["status"] == "online" and local["authorized"] == 1

print("== 2. ADB 扫描（替身设备） ==")
repo.set_setting("adb_path", FAKE_ADB)
res = devices.scan_android()
print("error:", res.error, "adb:", res.adb_path)
rows = repo.list_devices("Android")
for row in rows:
    print(f"  {row['serial']:16} {row['kind']:9} {row['status']:12} model={row['model']} os={row['os_version']}")
assert res.error is None
assert len(rows) == 3, rows
serial = "R58M12345"
phone = repo.find_device("Android", serial)
assert phone and phone["status"] == "online" and phone["model"] == "SM G9730"
assert repo.find_device("Android", "ABCDEF")["status"] == "unauthorized"
assert repo.find_device("Android", "emulator-5554")["kind"] == "emulator"

print("== 3. APK 安装 → 启动 → 卸载 ==")
apk = TMP / "demo.apk"
apk.write_bytes(b"PK\x03\x04fake apk for pipeline test")
db_path = TMP / "downloads"
db_path.mkdir()
(db_path / "demo.apk").write_bytes(apk.read_bytes())
task_id = repo.create_task({
    "url": "https://example.com/demo.apk", "filename": "demo.apk",
    "save_dir": str(db_path), "device_id": phone["id"],
    "software_name": "Demo App", "state": "completed", "verify_mode": "none",
})
installs.ensure_session(task_id, phone["id"])

outcome = installs.install_apk(task_id, phone["id"], str(apk))
rec = outcome["record_id"]
print("install:", outcome["outcome"].ok, outcome["outcome"].package, outcome["outcome"].message.replace("\n", " | "))
assert outcome["outcome"].ok and outcome["outcome"].package == "com.example.demo"
launch = installs.launch_apk(rec, "com.example.demo")
print("launch:", launch["outcome"].ok, launch["outcome"].pid)
assert launch["outcome"].ok
uninstall = installs.uninstall_apk(rec, "com.example.demo")
print("uninstall:", uninstall["outcome"].ok, uninstall["outcome"].message)
assert uninstall["outcome"].ok

row = db.query_one("SELECT * FROM install_records WHERE id=?", (rec,))
print("record:", row["install_ok"], row["launch_ok"], row["uninstall_ok"], row["package_name"], row["file_sha256"][:12])
assert row["install_ok"] == 1 and row["launch_ok"] == 1 and row["uninstall_ok"] == 1
session = repo.session_for_task(task_id)
print("session:", session["install_state"], session["device_id"])
assert session["install_state"] == "uninstalled"

print("== 4. 无设备/未在线时拒绝安装 ==")
offline = repo.find_device("Android", "ABCDEF")
try:
    installs.install_apk(task_id, offline["id"], str(apk))
    raise AssertionError("未授权设备不应允许安装")
except ValueError as exc:
    print("拒绝：", exc)

print("== 5. 操作日志 ==")
ops = repo.list_operations(limit=20)
for op in ops[:4]:
    print(" ", op["action"], op["target"], op["detail"])
assert any(o["action"] == "apk_install" for o in ops)

print("RESULT: PASS")
db.close()
shutil.rmtree(TMP, ignore_errors=True)
