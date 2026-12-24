"""测试替身 adb：模拟设备输出，仅用于验证本软件的 ADB 解析与流程编排。

它不会连接任何真实设备，也不能代表真实 Android 环境；测试报告会明确标注这一点。
状态保存在环境变量 FAKE_ADB_STATE 指向的 JSON 文件中。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

STATE = Path(os.environ.get("FAKE_ADB_STATE", Path(__file__).with_name("fake_adb_state.json")))


def load() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"packages": [], "connected": []}


def save(state: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state), encoding="utf-8")


def main(argv: list[str]) -> int:
    state = load()
    args = list(argv)
    # 支持 adb 的全局选项：-s <serial> / -H <host> / -P <port>
    while args and args[0] in ("-s", "-H", "-P") and len(args) >= 2:
        args = args[2:]
    if not args:
        print("fake adb: missing command", file=sys.stderr)
        return 1
    cmd = args[0]
    if cmd == "devices":
        print("List of devices attached")
        print("R58M12345\tdevice product:beyond1 model:SM_G9730 device:beyond1 transport_id:1")
        print("emulator-5554\tdevice product:sdk_gphone64_x86_64 model:sdk_gphone64_x86_64 device:emu64xa transport_id:2")
        print("ABCDEF\tunauthorized usb:1-1 transport_id:3")
        return 0
    if cmd == "shell":
        rest = args[1:]
        if rest[:1] == ["getprop"]:
            key = rest[1] if len(rest) > 1 else ""
            print({"ro.build.version.release": "13", "ro.product.model": "SM-G9730"}.get(key, ""))
            return 0
        if rest[:3] == ["pm", "list", "packages"]:
            for pkg in state["packages"]:
                print(f"package:{pkg}")
            return 0
        if rest[:1] == ["monkey"]:
            print("Events injected: 1")
            return 0
        if rest[:1] == ["pidof"]:
            pkg = rest[1] if len(rest) > 1 else ""
            if pkg in state["packages"]:
                print("4321")
            return 0
        if rest[:2] == ["pm", "path"]:
            pkg = rest[2] if len(rest) > 2 else ""
            if pkg in state["packages"]:
                print(f"package:/data/app/{pkg}-1/base.apk")
            return 0
        print("")
        return 0
    if cmd == "install":
        pkg = "com.example.demo"
        if pkg not in state["packages"]:
            state["packages"].append(pkg)
            save(state)
        print("Performing Streamed Install")
        print("Success")
        return 0
    if cmd == "uninstall":
        pkg = args[1] if len(args) > 1 else ""
        if pkg in state["packages"]:
            state["packages"].remove(pkg)
            save(state)
            print("Success")
            return 0
        print("Failure [DELETE_FAILED_INTERNAL_ERROR]")
        return 1
    if cmd == "connect":
        print(f"connected to {args[1] if len(args) > 1 else 'unknown'}")
        return 0
    if cmd == "disconnect":
        print("disconnected")
        return 0
    print(f"fake adb: unknown command {cmd}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
