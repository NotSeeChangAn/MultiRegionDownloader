import os, sys, tempfile, csv
os.environ["QT_QPA_PLATFORM"]="offscreen"
sys.path.insert(0, r"D:\IP下载工具")
from PySide6.QtWidgets import QApplication
from app.services import Services
from app.ui.events_bridge import EventBridge
import app.ui.pages.history as hist
class FakeDialog:
    @staticmethod
    def getSaveFileName(*a, **k): return (OUT, "CSV")
app=QApplication([]); s=Services()
page=hist.HistoryPage(s, EventBridge()); page.refresh_table()
OUT=os.path.join(tempfile.mkdtemp(),"history.csv")
hist.QFileDialog=FakeDialog
page._export()
print("exists", os.path.exists(OUT), os.path.getsize(OUT), flush=True)
rows=list(csv.reader(open(OUT, encoding="utf-8-sig")))
print("header", rows[0], flush=True)
print("row1", rows[1][:8], flush=True)
print("rows", len(rows)-1, flush=True)
print("颍上县节点:", s.repo.count_by_region("中国","安徽省","阜阳市","颍上县"), flush=True)
print("美国节点:", s.repo.count_by_region("美国"), flush=True)
os._exit(0)
