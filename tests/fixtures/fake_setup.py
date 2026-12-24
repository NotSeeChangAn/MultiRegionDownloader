"""测试用安装器：把 --payload 复制到 --dest，模拟一次真实安装动作。

仅用于验证本软件的“启动安装程序 → 等待进程 → 记录退出码”链路，
不是任何真实软件安装包。
"""
import argparse
import shutil
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", required=True)
    parser.add_argument("--dest", required=True)
    args = parser.parse_args()
    src = Path(args.payload)
    dst = Path(args.dest)
    if not src.exists():
        print("payload missing", file=sys.stderr)
        return 2
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    print(f"installed {dst}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
