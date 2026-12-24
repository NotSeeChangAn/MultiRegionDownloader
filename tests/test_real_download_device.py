"""真实下载 + 设备/测试会话联动验证（使用临时数据库副本，不污染正式数据）。"""
import shutil
import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, r"D:\IP下载工具")
from app.database.backup import backup_database
from app.services import Services

TMP = Path(tempfile.mkdtemp(prefix="mrd_real_"))
backup_database(r"D:\IP下载工具\data\app.db", TMP / "app.db")
s = Services(TMP / "app.db")
node = s.repo.get_node(40)
print("node:", node.id, node.display_url(), node.exit_ip, node.geo_text())
local = s.devices.ensure_local_device()
task_id = s.repo.create_task({
    "url": "http://nginx.org/download/nginx-1.24.0.zip",
    "filename": "nginx-1.24.0.zip",
    "save_dir": str(TMP / "downloads"),
    "proxy_node_id": node.id,
    "req_country": "美国", "req_province": node.geo_province or "",
    "threads": 4, "max_retries": 3, "verify_mode": "size",
    "device_id": local["id"], "software_name": "nginx 测试包",
})
s.installs.ensure_session(task_id, local["id"])
print("task:", task_id)
s.downloads.start_task(task_id)
t0 = time.time()
last = None
while time.time() - t0 < 300:
    t = s.repo.get_task(task_id)
    line = f"{t['state']} {t['downloaded_bytes']}/{t['total_bytes']} {t['error']}"
    if line != last:
        print(round(time.time() - t0, 1), line, flush=True)
        last = line
    if t["state"] in ("completed", "failed", "cancelled", "paused"):
        break
    time.sleep(2)
t = s.repo.get_task(task_id)
print("final:", {k: t.get(k) for k in ("state", "exit_ip", "geo_summary", "sha256", "verify_result", "error")})
h = s.repo.history_for_task(task_id)
print("history:", {k: h.get(k) for k in ("software_name", "device_name", "session_id", "install_state", "result", "exit_ip", "geo_summary")})
sess = s.repo.session_for_task(task_id)
print("session:", {k: sess.get(k) for k in ("id", "device_id", "exit_ip", "geo_summary", "download_state", "install_state")})
if t["state"] == "completed":
    p = Path(t["save_dir"]) / t["filename"]
    print("file:", p.exists(), p.stat().st_size if p.exists() else 0)
    with zipfile.ZipFile(p) as z:
        print("zip:", "ok" if z.testzip() is None else "bad")
    assert h["software_name"] == "nginx 测试包"
    assert h["device_name"] and h["session_id"] and sess["download_state"] in ("completed", "成功")
else:
    print("下载未完成，不能据此判定联动成功")
s.shutdown()
shutil.rmtree(TMP, ignore_errors=True)
