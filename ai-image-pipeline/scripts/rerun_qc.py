#!/usr/bin/env python3
"""用当前 QC 提示词重判指定任务，并重新交付 AI 图/对比图（不重新生成图片）。"""
from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.config import load_config
from app.deliver import deliver_task
from app.qc import run_qc
from app.util import now_iso


def process_one(cfg, tid: int) -> tuple[int, str, str]:
    conn = db.connect(cfg)
    try:
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task or not task["final_path"]:
            return tid, "skipped", "no final_path"
        old = task["qc_overall"]
        ok, qc = run_qc(conn, cfg, task)
        if not ok:
            return tid, "error", getattr(qc, "error", str(qc))
        overall = qc.get("overall", "uncertain")
        # 本脚本只重判，不发布；统一留在 NEEDS_REVIEW，避免 status=DONE 时
        # deliver._overall() 把非 pass 结果强制改成 manual_pass。
        conn.execute(
            "UPDATE tasks SET qc_json=?, qc_overall=?, status='NEEDS_REVIEW', "
            "published_path=NULL, updated_at=? WHERE id=?",
            (json.dumps(qc, ensure_ascii=False), overall, now_iso(), tid),
        )
        conn.commit()
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        result = deliver_task(cfg, conn, task, force=True)
        return tid, f"{old}->{overall}", result.get("ai") or result.get("skipped", "")
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="重判指定任务")
    parser.add_argument("--config", required=True)
    parser.add_argument("--ids", default="", help="逗号分隔任务 ID；为空则自动选仅姿势失败的任务")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if args.ids.strip():
        ids = [int(x) for x in args.ids.split(",") if x.strip()]
    else:
        conn = db.connect(cfg)
        try:
            ids = []
            for task in conn.execute(
                "SELECT id, qc_json FROM tasks WHERE qc_json IS NOT NULL ORDER BY id"
            ):
                qc = json.loads(task["qc_json"] or "{}")
                items = qc.get("items") or {}
                bad = [k for k, v in items.items() if v.get("verdict") == "fail"]
                if bad == ["person_identity_pose"]:
                    ids.append(task["id"])
        finally:
            conn.close()

    print(f"tasks={len(ids)} ids={ids}")
    if args.dry_run:
        return 0

    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {pool.submit(process_one, cfg, tid): tid for tid in ids}
        for future in as_completed(futures):
            tid = futures[future]
            try:
                tid, state, info = future.result()
            except Exception as exc:  # noqa: BLE001
                state, info = "error", str(exc)
            print(f"task {tid}: {state} {info}")
            results.append((tid, state))

    flipped = [tid for tid, state in results if "->pass" in state]
    print(f"done {len(results)}; flipped_to_pass={len(flipped)} ids={flipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
