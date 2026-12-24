import sys, time, os, zipfile
sys.path.insert(0, r"D:\IP下载工具")
from app.services import Services
s=Services()
s.repo.set_setting("ip_check_interval_sec", 10)
tid=s.repo.create_task({"url":"http://nginx.org/download/nginx-1.24.0.zip","filename":"nginx_resume.zip",
 "save_dir":r"D:\IP下载工具\data\downloads","proxy_node_id":40,"req_country":"美国",
 "threads":4,"max_retries":3,"max_speed_kbps":80,"verify_mode":"size"})
print("task", tid)
s.downloads.start_task(tid)
t0=time.time()
while time.time()-t0<40:
    t=s.repo.get_task(tid)
    if t["state"]=="running" and t["downloaded_bytes"]>=300000: break
    time.sleep(1)
print("before pause:", t["state"], t["downloaded_bytes"], t["total_bytes"])
s.downloads.pause_task(tid)
time.sleep(4)
t=s.repo.get_task(tid)
print("after pause:", t["state"], t["downloaded_bytes"], "err:", t["error"], "part:", os.path.exists(t.get("part_path") or ""))
first=t["downloaded_bytes"]
print("segments_json saved:", bool(t.get("segments_json")))
s.shutdown(timeout=8)
print("--- restart ---")
s2=Services()
s2.repo.set_setting("ip_check_interval_sec", 10)
t=s2.repo.get_task(tid)
print("after reopen:", t["state"], t["downloaded_bytes"], "nodes:", s2.repo.count_nodes(), "history:", len(s2.repo.list_history()))
n=s2.downloads.auto_resume(); print("auto_resume picked:", n)
t0=time.time()
while time.time()-t0<240:
    t=s2.repo.get_task(tid)
    if t["state"] in ("completed","failed","paused","cancelled"): break
    time.sleep(2)
print("final:", t["state"], t["downloaded_bytes"], t["total_bytes"], "err:", t["error"], round(time.time()-t0,1),"s")
p=r"D:\IP下载工具\data\downloads\nginx_resume.zip"
print("file:", os.path.exists(p), os.path.getsize(p) if os.path.exists(p) else 0)
if os.path.exists(p):
    with zipfile.ZipFile(p) as z: print("zip bad:", z.testzip(), "entries:", len(z.namelist()))
h=s2.repo.history_for_task(tid)
print("history:", h["result"] if h else None, h["verify_result"] if h else None)
s2.shutdown()
