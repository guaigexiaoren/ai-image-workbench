#!/usr/bin/env python3
"""从 DB 的 task.final_path 发布成品到真实货号目录。

比 publish_face_trial.py 更通用：
- 一个 run 支持多个货号
- 以 final_path 为准（水印替换后仍能发布最新图）
- 清理同 stem 的旧扩展名文件，避免 _AI.jpg/_AI.png 并存
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.config import load_config
from app.util import atomic_write

SUCCESS = "成功对比图"
REVIEW = "人工审核"


def category(task) -> str:
    overall = task["qc_overall"] or ""
    if task["status"] == "DONE" or overall in ("pass", "manual_pass", "DONE"):
        return SUCCESS
    return REVIEW


def main() -> int:
    parser = argparse.ArgumentParser(description="发布成品到真实货号目录")
    parser.add_argument("--config", required=True)
    parser.add_argument("--source", required=True, help="真实项目根目录")
    parser.add_argument("--skus", default="all", help="all 或逗号分隔的货号")
    parser.add_argument("--ids", default="", help="逗号分隔任务 ID；只发布这些任务")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true", help="同名同大小也覆盖")
    args = parser.parse_args()

    cfg = load_config(args.config)
    conn = db.connect(cfg)
    source = Path(args.source).expanduser().resolve()
    if not source.is_dir():
        raise SystemExit(f"源目录不存在: {source}")

    wanted = None
    if args.skus.strip().lower() != "all":
        wanted = {s.strip() for s in args.skus.split(",") if s.strip()}
    wanted_ids = None
    if args.ids.strip():
        wanted_ids = {int(s) for s in args.ids.split(",") if s.strip()}

    counts: dict[tuple[str, str], list[int]] = {}
    try:
        rows = conn.execute(
            "SELECT * FROM tasks WHERE final_path IS NOT NULL ORDER BY id"
        ).fetchall()
        for task in rows:
            if wanted is not None and task["sku"] not in wanted:
                continue
            if wanted_ids is not None and task["id"] not in wanted_ids:
                continue
            final = Path(task["final_path"])
            if not final.is_file():
                continue

            cat = category(task)
            stem = Path(task["model_path"]).stem
            ext = final.suffix
            sku_dir = source / task["sku"]
            out_dir = sku_dir / "AI成品" / cat
            ai_target = out_dir / f"{stem}_AI{ext}"

            model_dir = Path(task["model_path"]).parent.parent
            sheet_source = model_dir / "AI成品" / cat / f"{stem}_对比.jpg"

            key = (task["sku"], cat)
            counts.setdefault(key, [0, 0])
            counts[key][0] += 1
            if sheet_source.is_file():
                counts[key][1] += 1

            if args.dry_run:
                continue

            out_dir.mkdir(parents=True, exist_ok=True)
            if (
                args.force
                or not ai_target.exists()
                or ai_target.stat().st_size != final.stat().st_size
            ):
                atomic_write(ai_target, final.read_bytes())

            # 清掉同 stem 的旧扩展名，避免 _AI.jpg 和 _AI.png 并存
            for path in out_dir.iterdir():
                if (
                    path.is_file()
                    and path.name.startswith(f"{stem}_AI.")
                    and path.name != ai_target.name
                ):
                    path.unlink()

            if sheet_source.is_file():
                sheet_target = out_dir / f"{stem}_对比.jpg"
                if (
                    args.force
                    or not sheet_target.exists()
                    or sheet_target.stat().st_size != sheet_source.stat().st_size
                ):
                    atomic_write(sheet_target, sheet_source.read_bytes())
                for path in out_dir.iterdir():
                    if (
                        path.is_file()
                        and path.name.startswith(f"{stem}_对比")
                        and path.name != sheet_target.name
                    ):
                        path.unlink()

            # 任务在 成功对比图 / 人工审核 之间翻转时，清掉另一类里的同 stem 旧文件，
            # 避免真实目录同时存在一张“旧失败图”和一张“新通过图”。
            other_cat = REVIEW if cat == SUCCESS else SUCCESS
            other_dir = sku_dir / "AI成品" / other_cat
            if other_dir.is_dir():
                for path in other_dir.iterdir():
                    if path.is_file() and (
                        path.name.startswith(f"{stem}_AI.")
                        or path.name.startswith(f"{stem}_对比")
                    ):
                        path.unlink()

        for (sku, cat), (ai, sheet) in sorted(counts.items()):
            print(f"{sku}/{cat}: AI={ai} 对比={sheet}")
        print(
            ("dry-run" if args.dry_run else "published"),
            sum(v[0] for v in counts.values()),
            "tasks",
        )
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
