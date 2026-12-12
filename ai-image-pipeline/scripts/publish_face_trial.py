#!/usr/bin/env python3
"""把试跑 staging 里的 AI成品 复制回真实货号的 AI成品/ 目录。

DA244 用 trial_12.7 的结果；DA264 用 trial_12.7_da264（底图 6）的结果。
只复制，不删除源文件；同名同大小跳过。
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

# 货号 -> 试跑运行目录（run/ 下的子目录名）
RUN_BY_SKU = {
    "DA244q43273p": "trial_12.7",
    "DA264q040756p": "trial_12.7_da264",
}
CATEGORIES = ("成功对比图", "人工审核")


def main() -> int:
    parser = argparse.ArgumentParser(description="把试跑成品复制回真实货号目录")
    parser.add_argument("--source", type=Path,
                        default=Path("/Volumes/AI作图/内部项目/AI 项目/12.7/浪青"))
    parser.add_argument("--run-root", type=Path,
                        default=Path(__file__).resolve().parent.parent / "run")
    parser.add_argument("--sku", choices=sorted(RUN_BY_SKU), default=None,
                        help="只复制指定货号；默认两个都复制")
    parser.add_argument("--force", action="store_true", help="同名文件也覆盖")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    source = args.source.expanduser().resolve()
    run_root = args.run_root.expanduser().resolve()
    copied = 0
    skipped = 0
    skus = [args.sku] if args.sku else list(RUN_BY_SKU)

    for sku in skus:
        run_name = RUN_BY_SKU[sku]
        staging = run_root / run_name / "staging"
        if not staging.is_dir():
            print(f"跳过 {sku}: staging 不存在 {staging}")
            continue
        dst_root = source / sku / "AI成品"
        for category in CATEGORIES:
            files: list[Path] = []
            for project in staging.iterdir():
                folder = project / "套装" / sku / "AI成品" / category
                if folder.is_dir():
                    files.extend(p for p in folder.iterdir() if p.is_file())
            if not files:
                continue
            dst = dst_root / category
            if not args.dry_run:
                dst.mkdir(parents=True, exist_ok=True)
            for src in sorted(files):
                target = dst / src.name
                if not args.force and target.exists() and target.stat().st_size == src.stat().st_size:
                    skipped += 1
                    continue
                if not args.dry_run:
                    shutil.copy2(src, target)
                copied += 1
            print(f"{sku}/{category}: {len(files)} 个文件 -> {dst}")

    print(f"完成：复制 {copied}，跳过 {skipped}")
    if args.dry_run:
        print("（dry-run，未写入）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
