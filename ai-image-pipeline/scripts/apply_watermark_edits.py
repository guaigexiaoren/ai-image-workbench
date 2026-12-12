#!/usr/bin/env python3
"""把去水印后的图替换回任务，并刷新 AI 图和对比图。

用法：
  .venv/bin/python scripts/apply_watermark_edits.py \
    --config run/trial_12.7_da264/config.json \
    --edit 3=run/trial_12.7_da264/watermark/task3_clean.jpg \
    --edit 4=run/trial_12.7_da264/watermark/task4_clean.jpg
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.config import load_config
from app.deliver import deliver_task
from app.util import atomic_write, now_iso


def main() -> int:
    parser = argparse.ArgumentParser(description="应用去水印图并刷新交付")
    parser.add_argument("--config", required=True)
    parser.add_argument("--edit", action="append", required=True,
                        help="task_id=去水印图路径，可重复")
    args = parser.parse_args()

    cfg = load_config(args.config)
    conn = db.connect(cfg)
    try:
        for item in args.edit:
            tid_text, src_text = item.split("=", 1)
            tid = int(tid_text)
            src = Path(src_text).expanduser().resolve()
            if not src.is_file():
                print(f"跳过 {tid}: 文件不存在 {src}")
                continue
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if not task:
                print(f"跳过 {tid}: 任务不存在")
                continue

            old = Path(task["final_path"]) if task["final_path"] else None
            if old and old.is_file():
                backup = old.parent / f"{old.stem}_before_watermark{old.suffix}"
                if not backup.exists():
                    shutil.copy2(old, backup)

            target = Path(cfg.artifacts_dir) / str(tid) / f"final_clean{src.suffix.lower()}"
            atomic_write(target, src.read_bytes())
            conn.execute(
                "UPDATE tasks SET final_path=?, updated_at=? WHERE id=?",
                (str(target), now_iso(), tid),
            )
            conn.commit()

            task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            result = deliver_task(cfg, conn, task, force=True)
            print(f"task {tid}: {result}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
