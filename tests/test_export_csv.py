import sys, os, tempfile, csv
sys.path.insert(0, r"D:\IP下载工具")
from app.services import Services
from app.utils.export import export_history_csv
s=Services()
records=s.repo.list_history()
out=os.path.join(tempfile.mkdtemp(),"history.csv")
n=export_history_csv(records,out)
print("exported", n, "size", os.path.getsize(out))
rows=list(csv.reader(open(out,encoding="utf-8-sig")))
print("header:", rows[0])
print("first:", rows[1][:8])
print("count:", len(rows)-1)
print("颍上县节点:", s.repo.count_by_region("中国","安徽省","阜阳市","颍上县"))
print("美国节点:", s.repo.count_by_region("美国"))
s.shutdown()
