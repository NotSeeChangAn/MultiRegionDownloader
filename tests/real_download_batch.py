import sys, time, os, hashlib, zipfile
sys.path.insert(0, r"D:\IP下载工具")
from app.services import Services
s=Services()
URL="http://nginx.org/download/nginx-1.24.0.zip"
SHA="69a36bfd2a61d7a736fafd392708bd0fb6cf15d741f8028fe6d8bb5ebd670eb9"
def create(name,node,region=None,verify="size",sha=None):
    d={"url":URL,"filename":name,"save_dir":r"D:\IP下载工具\data\downloads","proxy_node_id":node,"threads":4,"max_retries":2,"verify_mode":verify}
    if region: d.update(region)
    if sha: d["expected_sha256"]=sha
    return s.repo.create_task(d)
a=create("nginx_a.zip",40,{"req_country":"美国"})
b=create("nginx_b.zip",6,{"req_country":"美国"})
c=create("nginx_c.zip",29,{"req_country":"美国"})
for tid in (a,b,c): s.downloads.start_task(tid)
t0=time.time()
while time.time()-t0<180:
    states=[s.repo.get_task(t)["state"] for t in (a,b,c)]
    if all(x in ("completed","failed","paused","cancelled") for x in states): break
    time.sleep(2)
print("batch elapsed", round(time.time()-t0,1))
for tid in (a,b,c):
    t=s.repo.get_task(tid)
    print(tid, t["state"], t["exit_ip"], t["geo_summary"], t["error"])
print("distinct exits:", len({s.repo.get_task(t)["exit_ip"] for t in (a,b,c)}))

d=create("nginx_district.zip",40,{"req_country":"中国","req_province":"安徽省","req_city":"阜阳市","req_district":"颍上县"})
s.downloads.start_task(d); time.sleep(6)
t=s.repo.get_task(d); print("district task:", t["state"], "|", t["error"])

e=create("nginx_sha.zip",40,{"req_country":"美国"},"sha256",SHA)
s.downloads.start_task(e)
t0=time.time()
while time.time()-t0<60:
    t=s.repo.get_task(e)
    if t["state"] in ("completed","failed","paused","cancelled"): break
    time.sleep(2)
print("sha task:", t["state"], "|", t["error"])
h=s.repo.history_for_task(e)
print("sha history:", h[0]["verify_result"] if h else None, h[0]["result"] if h else None)
p=r"D:\IP下载工具\data\downloads\nginx_sha.zip"
if os.path.exists(p):
    print("sha equal:", hashlib.sha256(open(p,"rb").read()).hexdigest()==SHA)
