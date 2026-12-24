"""中文 IP 归属地接口探测（含区县字段可用性验证）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/126.0"}

CANDIDATES = [
    ("ip.taobao.com(阿里)", "https://ip.taobao.com/outGetIpInfo?ip={ip}&accessKey=alibaba-inc"),
    ("ip.cn", "https://www.ip.cn/api/index?ip={ip}&type=0"),
    ("ip.sb", "https://api.ip.sb/geoip/{ip}"),
    ("ipwho.is", "https://ipwho.is/{ip}"),
]

TEST_IPS = ["112.32.207.116", "36.7.1.1", "114.104.1.1"]


def main() -> None:
    for name, tmpl in CANDIDATES:
        for ip in TEST_IPS[:1]:
            url = tmpl.format(ip=ip)
            try:
                with httpx.Client(timeout=8, trust_env=False, headers=UA, follow_redirects=True) as c:
                    r = c.get(url)
                text = r.text[:600]
                print(f"[{name}] {ip} HTTP {r.status_code}: {text}")
                print("-" * 60)
            except Exception as exc:
                print(f"[{name}] {ip} 失败：{exc}")


if __name__ == "__main__":
    main()
