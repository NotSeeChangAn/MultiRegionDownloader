"""Windows 安装 / 启动 / 卸载链路测试。

安装器与被测程序是 tests/fixtures 下自建的小 EXE，仅用于验证编排与记录，
不是真实商业软件安装包；报告会如实标注。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.database.db import Database
from app.database.repository import Repository
from app.devices.manager import DeviceManager
from app.testing.service import InstallTestService

TMP = Path(tempfile.mkdtemp(prefix="mrd_wininstall_"))
BIN = ROOT / "tests" / "fixtures" / "bin"
SETUP = BIN / "fake_setup.exe"
APP = BIN / "fake_app.exe"
UNINST = BIN / "fake_uninstall.exe"

db = Database(TMP / "test.db")
repo = Repository(db)
devices = DeviceManager(repo)
service = InstallTestService(repo, devices)
local = devices.ensure_local_device()

downloads = TMP / "downloads"
downloads.mkdir()
shutil.copy2(SETUP, downloads / "FakeSetup.exe")
task_id = repo.create_task({
    "url": "https://example.com/FakeSetup.exe", "filename": "FakeSetup.exe",
    "save_dir": str(downloads), "device_id": local["id"],
    "software_name": "Fake Setup", "state": "completed", "verify_mode": "none",
})
service.ensure_session(task_id, local["id"])
installed_dir = TMP / "installed"
installed_dir.mkdir()
installed_app = installed_dir / "FakeApp.exe"

print("== 1. 安装（启动安装器并等待退出） ==")
result = service.install_windows(
    task_id, local["id"], str(downloads / "FakeSetup.exe"),
    f"--payload {APP} --dest {installed_app}",
)
outcome = result["outcome"]
print("install:", outcome.ok, outcome.exit_code, outcome.message)
assert outcome.ok and outcome.exit_code == 0
assert installed_app.exists(), "安装动作没有落地文件"
record_id = result["record_id"]

print("== 2. 启动检测 ==")
launch = service.launch_windows(record_id, str(installed_app))
print("launch:", launch["outcome"].ok, launch["outcome"].pid, launch["outcome"].message)
assert launch["outcome"].ok
time_pid = launch["outcome"].pid
# PyInstaller 单文件程序会派生实际运行进程，必须连同子进程一起结束，否则文件被占用
subprocess.run(["taskkill", "/PID", str(time_pid), "/T", "/F"], capture_output=True)
time.sleep(1.0)

print("== 3. 卸载测试 ==")
uninstall = service.uninstall_windows(record_id, str(UNINST), f"--target {installed_app}")
print("uninstall:", uninstall["outcome"].ok, uninstall["outcome"].message)
assert uninstall["outcome"].ok and not installed_app.exists()

print("== 4. 记录与统计 ==")
row = db.query_one("SELECT * FROM install_records WHERE id=?", (record_id,))
print("record:", row["install_ok"], row["launch_ok"], row["uninstall_ok"],
      row["file_type"], row["file_sha256"][:12], row["install_started_at"], row["install_finished_at"])
assert row["install_ok"] == 1 and row["launch_ok"] == 1 and row["uninstall_ok"] == 1
assert row["file_type"] == "exe" and len(row["file_sha256"]) == 64
session = repo.session_for_task(task_id)
print("session:", session["install_state"])
assert session["install_state"] == "uninstalled"
summary = repo.statistics_summary()
print("stats:", summary["installs"], summary["devices"])
assert summary["installs"]["ok"] == 1 and summary["installs"]["launched"] == 1

print("== 5. 拒绝不存在的文件 / 非 Windows 设备 ==")
for bad in (
    lambda: service.install_windows(task_id, local["id"], str(TMP / "missing.exe")),
    lambda: service.install_windows(task_id, local["id"], str(TMP / "test.db")),
):
    try:
        bad()
        raise AssertionError("非法安装请求应被拒绝")
    except ValueError as exc:
        print("拒绝：", exc)

print("RESULT: PASS")
db.close()
shutil.rmtree(TMP, ignore_errors=True)
