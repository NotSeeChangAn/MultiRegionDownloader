"""网络与地理数据源连通性诊断（开发/排障用，不参与业务）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.geoip.echo import ECHO_ENDPOINTS, get_direct_public_ip, probe_exit_ip  # noqa: E402
from app.geoip.providers import IpApiCoProvider, IpApiComProvider, IpInfoProvider  # noqa: E402


def main() -> None:
    print("== 直连出口 IP 探测 ==")
    result = get_direct_public_ip()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    ip = result.get("ip")
    print("\n== 各探测端点单独测试 ==")
    for name, url, kind in ECHO_ENDPOINTS:
        print(name, probe_exit_ip(None, timeout=6, endpoints=[(name, url, kind)]))
    if ip:
        print("\n== 各地理数据源测试（IP:", ip, ") ==")
        for provider in (IpApiComProvider(), IpApiCoProvider(), IpInfoProvider()):
            geo = provider.lookup(ip)
            print(provider.name, "->", (geo.text(), geo.precision) if geo else None)


if __name__ == "__main__":
    main()
