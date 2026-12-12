#!/usr/bin/env python3
"""用更新后的排版重新生成已交付任务的 _对比.jpg（不产生 API 费用）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.config import load_config
from app.review_sheet import build_sheet


def refresh(config_path: str) -> int:
    cfg = load_config(config_path)
    conn = db.connect(cfg)
    count = 0
    try:
        for task in conn.execute(
            "SELECT * FROM tasks WHERE final_path IS NOT NULL ORDER BY id"
        ):
            if not Path(task["final_path"]).exists():
                continue
            sku_dir = Path(task["model_path"]).parent.parent
            stem = Path(task["model_path"]).stem
            for category in ("成功对比图", "人工审核"):
                out = sku_dir / "AI成品" / category / f"{stem}_对比.jpg"
                if out.exists():
                    build_sheet(task, out)
                    print(out)
                    count += 1
                    break
    finally:
        conn.close()
    print(f"refreshed: {count}")
    return count


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("用法: refresh_sheets.py <config.json> [<config2.json> ...]")
    total = 0
    for path in sys.argv[1:]:
        total += refresh(path)
    print(f"total: {total}")
