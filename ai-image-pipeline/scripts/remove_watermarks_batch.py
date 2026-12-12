#!/usr/bin/env python3
"""按 watermark_detect.json 的 flagged 列表批量去水印（多线程，每线程独立连接）。"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import api88, db
from app.config import load_config
from app.prompts import build_chat_body
from app.util import atomic_write, best_aspect_ratio

PROMPT = """只做一件事：去除图片中的品牌/活动文字水印（例如白色或浅色的 "CESTM"、"LUGINGYI" 等），其他内容完全不变。
必须保持：人物五官、发型、表情、姿势、衣服款式/颜色/纹理、背景、构图、裁切、光线、画幅与原图一致。
水印覆盖的位置按周围衣服和背景自然补全；不要新增任何文字、字母、logo、水印、边框；不要改变人物身份或姿势。
只输出一张修改后的写实图片。"""


def process_one(cfg, tid: int, out_dir: Path, model: str | None) -> tuple[int, str, str]:
    conn = db.connect(cfg)
    try:
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task or not task["final_path"]:
            return tid, "skipped", "no final_path"
        source = Path(task["final_path"])
        if not source.is_file():
            return tid, "skipped", f"missing {source}"
        use_model = model or cfg.watermark_model
        body = build_chat_body(
            cfg, use_model, PROMPT, [str(source)],
            image_resolution=cfg.image_resolution,
            aspect_ratio=best_aspect_ratio(source),
        )
        result = api88.paid_chat(
            conn, cfg,
            task_id=None, stage="watermark_remove", attempt=0,
            model=use_model, body=body, expect="image",
        )
        if result.state != "succeeded" or not result.image:
            return tid, result.state, result.error
        ext = result.ext or "png"
        target = out_dir / f"task{tid}_clean.{ext}"
        atomic_write(target, result.image)
        return tid, "ok", str(target)
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="批量去水印")
    parser.add_argument("--config", required=True)
    parser.add_argument("--detect", required=True, help="watermark_detect.json")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--model", default=None, help="图像模型；默认用配置的 image_model")
    parser.add_argument("--summary", required=True)
    args = parser.parse_args()

    cfg = load_config(args.config)
    payload = json.loads(Path(args.detect).read_text(encoding="utf-8"))
    flagged = [int(x) for x in payload.get("flagged", [])]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {
            pool.submit(process_one, cfg, tid, out_dir, args.model): tid
            for tid in flagged
        }
        for future in as_completed(futures):
            tid = futures[future]
            try:
                tid, state, info = future.result()
            except Exception as exc:  # noqa: BLE001
                state, info = "error", str(exc)
            print(f"task {tid}: {state} {info}")
            results.append({"id": tid, "state": state, "info": info})

    results.sort(key=lambda x: x["id"])
    Path(args.summary).write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    ok = sum(1 for r in results if r["state"] == "ok")
    print(f"done: {ok}/{len(results)} ok -> {args.summary}")
    return 0 if ok == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
