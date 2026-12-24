import sys
sys.path.insert(0, r"D:\IP下载工具")
from app.security.url_guard import check_target_url, SecurityError
for u in ["http://127.0.0.1/x","file:///etc/passwd","http://example.com/a","https://user:pass@example.com/a"]:
    try:
        print(u, "->", check_target_url(u))
    except SecurityError as e: print(u, "-> BLOCKED:", e)
