"""测试用卸载器：删除 --target 指定的文件，模拟卸载动作。"""
import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    target = Path(args.target)
    if target.exists():
        target.unlink()
        print(f"removed {target}")
        return 0
    print("target missing", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
