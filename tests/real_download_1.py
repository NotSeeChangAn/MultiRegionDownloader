import sys, time, zipfile, os
sys.path.insert(0, r"D:\IP下载工具")
from app.services import Services
s=Services()
node=s.repo.get_node(40)
print("node:", node.name, node.exit_ip, node.geo_text())
task_id=s.repo.create_task({
 "url":"http://nginx.org/download/nginx-1.24.0.zip",
 "filename":"nginx-1.24.0.zip",
 "save_dir":r"D:\IP下载工具\data\downloads",
 "proxy_node_id":40,
 "req_country":"美国",
 "threads":4,"max_retries":3,"verify_mode":"size",
})
print("task", task_id)
s.downloads.start_task(task_id)
t0=time.time()
last=None
while time.time()-t0<240:
    t=s.repo.get_task(task_id)
    line=f"{t['state']} {t['downloaded_bytes']}/{t['total_bytes']} speed={t['speed_bps']} err={t['error']}"
    if line!=last: print(round(time.time()-t0,1), line); last=line
    if t['state'] in ('completed','failed','cancelled','paused'): break
    time.sleep(2)
t=s.repo.get_task(task_id)
print("final:", {k:t[k] for k in ('state','downloaded_bytes','total_bytes','exit_ip','geo_summary','error','file_sha256','verify_result','final_path')})
p=t.get('final_path')
if p and os.path.exists(p):
    print("exists", p, os.path.getsize(p))
    try:
        with zipfile.ZipFile(p) as z:
            bad=z.testzip(); print("zip ok" if bad is None else f"zip bad: {bad}")
    except Exception as e: print("zip check error", e)
print("history:", s.repo.history_for_task(task_id) if hasattr(s.repo,'history_for_task') else None)

