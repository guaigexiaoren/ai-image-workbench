#!/usr/bin/env python3
"""对单张成品做一次「只去水印」的图像模型二次编辑。

用法：
  .venv/bin/python scripts/remove_watermark.py \
    --config run/trial_12.7_da264/config.json \
    --task 3 --out run/trial_12.7_da264/watermark/task3_clean.jpg

结果不明（unknown）时不会自动重试；脚本只报告状态。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 直接运行 scripts/xxx.py 时，把项目根加进 sys.path。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import api88, db
from app.config import load_config
from app.prompts import build_chat_body
from app.util import atomic_write, best_aspect_ratio, detect_mime

DEFAULT_PROMPT = """只做一件事：去除图片中央的白色 "CESTM" 水印文字，其他内容完全不变。
必须保持：人物五官、发型、表情、姿势、衣服款式/颜色/纹理、背景、构图、裁切、光线、画幅与原图一致。
水印覆盖的位置按周围衣服和背景自然补全；不要新增任何文字、字母、logo、水印、边框；不要改变人物身份或姿势。
只输出一张修改后的写实图片。"""


def main() -> int:
    parser = argparse.ArgumentParser(description="单张成品去水印")
    parser.add_argument("--config", required=True, help="试用配置路径")
    parser.add_argument("--task", type=int, required=True, help="任务 ID")
    parser.add_argument("--source", type=Path, default=None, help="输入图；默认用任务的 final_path")
    parser.add_argument("--out", type=Path, required=True, help="输出图路径")
    parser.add_argument("--model", default=None, help="图像模型；默认用配置的 image_model")
    parser.add_argument("--prompt", default=DEFAULT_PROMPT)
    args = parser.parse_args()

    cfg = load_config(args.config)
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (args.task,)).fetchone()
        if not task:
            print(f"任务不存在: {args.task}")
            return 1
        source = args.source or Path(task["final_path"] or "")
        if not source.is_file():
            print(f"输入图不存在: {source}")
            return 1

        model = args.model or cfg.watermark_model
        body = build_chat_body(
            cfg, model, args.prompt, [str(source)],
            image_resolution=cfg.image_resolution,
            aspect_ratio=best_aspect_ratio(source),
        )
        result = api88.paid_chat(
            conn, cfg,
            task_id=None, stage="watermark_remove", attempt=0,
            model=model, body=body, expect="image",
        )
        print(json.dumps({
            "state": result.state, "http_status": result.http_status,
            "error": result.error, "ext": result.ext,
        }, ensure_ascii=False))
        if result.state != "succeeded" or not result.image:
            return 1

        ext = result.ext or "png"
        out = args.out if args.out.suffix else args.out.with_suffix(f".{ext}")
        out.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(out, result.image)
        mime, _ = detect_mime(result.image)
        print(f"saved: {out} ({len(result.image)} bytes, {mime})")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
