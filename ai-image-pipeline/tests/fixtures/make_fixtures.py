#!/usr/bin/env python3.11
"""生成一套本地测试素材（纯色 PNG），用于 mock API 端到端测试。

用法：
  python3.11 tests/fixtures/make_fixtures.py --root ~/Desktop/AI换图测试
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from helpers import build_demo_tree  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True)
    args = parser.parse_args()
    root = Path(args.root).expanduser()
    build_demo_tree(root)
    print(f"已生成测试素材: {root}")
    print("目录：项目A/人脸图/项目A.png, 货号1/衣服图/{01,02}.png, 货号1/模特图/{01,02}.png")


if __name__ == "__main__":
    main()
