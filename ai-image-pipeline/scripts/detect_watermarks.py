#!/usr/bin/env python3
"""用视觉模型批量检测成品图里是否还有 CESTM 水印。"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import api88, db
from app.config import load_config
from app.prompts import build_chat_body

PROMPT = """你是图片检查员。下面按顺序给你 {n} 张电商成品图。
请逐张判断：图中是否含有明显的品牌/活动文字水印（例如白色或浅色的 "CESTM"、"LUGINGYI" 等横跨人物身体或背景的文字）。
只输出 JSON 数组，不要解释，不要 Markdown 代码围栏。格式：
[{{"index": 1, "has_watermark": true}}, {{"index": 2, "has_watermark": false}}]
每张图必须有一项。"""


def parse_list(text: str):
    stripped = text.strip()
    stripped = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", stripped)
    stripped = re.sub(r"\s*```$", "", stripped)
    try:
        obj = json.loads(stripped)
    except Exception:
        match = re.search(r"\[.*\]", stripped, re.S)
        if not match:
            return None
        try:
            obj = json.loads(match.group(0))
        except Exception:
            return None
    if isinstance(obj, dict):
        for value in obj.values():
            if isinstance(value, list):
                return value
        return None
    return obj if isinstance(obj, list) else None


def main() -> int:
    parser = argparse.ArgumentParser(description="批量检测 CESTM 水印")
    parser.add_argument("--config", required=True)
    parser.add_argument("--batch", type=int, default=6)
    parser.add_argument("--only-pass", action="store_true",
                        help="只检测 QC 通过/人工通过的成品")
    parser.add_argument("--ids", default="", help="逗号分隔任务 ID；只检测这些任务")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    cfg = load_config(args.config)
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        rows = conn.execute(
            "SELECT id, project, final_path, model_path, qc_overall FROM tasks "
            "WHERE final_path IS NOT NULL ORDER BY id"
        ).fetchall()
        if args.only_pass:
            rows = [r for r in rows if r["qc_overall"] in ("pass", "manual_pass")]
        if args.ids.strip():
            wanted = {int(x) for x in args.ids.split(",") if x.strip()}
            rows = [r for r in rows if r["id"] in wanted]
        items = [r for r in rows if Path(r["final_path"]).is_file()]
        results: dict[int, bool | None] = {}
        for start in range(0, len(items), args.batch):
            batch = items[start:start + args.batch]
            body = build_chat_body(
                cfg, cfg.llm_model, PROMPT.format(n=len(batch)),
                [r["final_path"] for r in batch],
            )
            result = api88.paid_chat(
                conn, cfg,
                task_id=None, stage="watermark_detect", attempt=0,
                model=cfg.llm_model, body=body, expect="text",
            )
            if result.state != "succeeded":
                print(f"batch {start} 失败: {result.state} {result.error}")
                continue
            parsed = parse_list(result.text)
            if not parsed:
                print(f"batch {start} 解析失败: {result.text[:200]}")
                continue
            by_index = {
                int(x.get("index", 0)): bool(x.get("has_watermark"))
                for x in parsed if isinstance(x, dict)
            }
            for index, row in enumerate(batch, start=1):
                results[row["id"]] = by_index.get(index)

        flagged = [tid for tid, value in sorted(results.items()) if value]
        payload = {
            "checked": len(results),
            "flagged": flagged,
            "results": [
                {"id": tid, "has_watermark": value}
                for tid, value in sorted(results.items())
            ],
        }
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"checked={len(results)} flagged={len(flagged)}")
        print("flagged ids:", flagged)
        unknown = [tid for tid, value in results.items() if value is None]
        if unknown:
            print("无法判断 ids:", sorted(unknown))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
