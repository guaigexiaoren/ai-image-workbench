#!/usr/bin/env python3
"""人脸前置生成试点：生成角度/表情匹配的脸，对比 A（当参考）和 B（先换脸）。

- 生产 DB 只读；所有账单/缓存写到独立 pilot.db。
- 不修改任务、不交付、不发布。
- 产物：run/project_12.8/pilot_face_gen/{artifacts,summary.json,summary.csv,calls.jsonl}
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db
from app.config import Config, load_config
from app.face_gen import (
    REGRESSION_ITEMS, build_variant_plan, clean_pass, describe_face,
    face_passed, failed_items, generate_synthetic_face, pick_face_inputs,
    qc_swapped_base, qc_synthetic_face, run_pilot_qc, run_variant_generate,
    swap_face_onto_model, synth_face_ok,
)
from app.oneshot import build_one_shot_prompt
from app.util import atomic_write, now_iso

DEFAULT_IDS = [6, 13, 33, 70, 123, 7, 9, 58, 84, 140]


def _json(text, default):
    try:
        return json.loads(text or "")
    except (TypeError, ValueError):
        return default


def _prod_conn(cfg: Config) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{cfg.db_path}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _pilot_conn(pilot_cfg: Config) -> sqlite3.Connection:
    conn = db.connect(pilot_cfg)
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def _prod_stats(conn: sqlite3.Connection) -> tuple[int, str]:
    row = conn.execute("SELECT COUNT(*) c, MAX(updated_at) u FROM tasks").fetchone()
    return int(row["c"]), str(row["u"] or "")


def _validate(task) -> tuple[bool, str, dict]:
    qc = _json(task["qc_json"], {})
    bad = [k for k, v in (qc.get("items") or {}).items() if v.get("verdict") == "fail"]
    if bad != ["face_identity"]:
        return False, f"不是仅人脸失败: {bad}", {}
    prompts = _json(task["prompt_json"], {})
    if prompts.get("skip_face"):
        return False, "skip_face=true", {}
    plan = prompts.get("reference_plan") or []
    if len(plan) < 2 or plan[0].get("kind") != "model" or plan[1].get("kind") != "face":
        return False, "reference_plan 不是 model→face", {}
    paths = [str(x.get("path") or "") for x in plan]
    if any(not p for p in paths):
        return False, "reference_plan 含空路径", {}
    missing = [p for p in paths + [str(task["final_path"] or "")] if not Path(p).is_file()]
    if missing:
        return False, f"文件缺失: {missing[0]}", {}
    return True, "", prompts


def _analysis(prompts: dict) -> dict:
    return {
        "garment_keywords": prompts.get("garment_keywords") or {},
        "length_hint": prompts.get("length_hint") or {},
    }


def _save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8"))


def _load_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _calls(pilot_cfg: Config) -> int:
    conn = _pilot_conn(pilot_cfg)
    try:
        return int(conn.execute("SELECT COUNT(*) c FROM api_calls").fetchone()["c"])
    finally:
        conn.close()


def _blocked_unknown(pilot_cfg: Config, tid: int, stage: str) -> bool:
    """该任务该阶段有 unknown 账单时，不自动重发，避免重复扣费。"""
    conn = _pilot_conn(pilot_cfg)
    try:
        row = conn.execute(
            "SELECT 1 FROM api_calls WHERE task_id=? AND stage=? AND state='unknown' LIMIT 1",
            (tid, stage),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def _recover_pilot_inflight(pilot_cfg: Config) -> int:
    conn = _pilot_conn(pilot_cfg)
    try:
        cur = conn.execute(
            "UPDATE api_calls SET state='unknown', error=? "
            "WHERE state='sent' AND finished_at IS NULL",
            ("pilot restarted while request in flight",),
        )
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def process_task(cfg: Config, pilot_cfg: Config, tid: int, args) -> dict:
    result = {"id": tid, "status": "error", "error": ""}
    prod = _prod_conn(cfg)
    conn = _pilot_conn(pilot_cfg)
    try:
        task = prod.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
        if not task:
            result["error"] = "任务不存在"
            return result
        ok, error, prompts = _validate(task)
        if not ok:
            result["error"] = error
            return result

        result.update({
            "sku": task["sku"],
            "model": Path(task["model_path"]).name,
            "task_type": task["task_type"],
            "status": "running",
        })
        out_dir = Path(args.out_dir) / "artifacts" / f"task_{tid}"
        out_dir.mkdir(parents=True, exist_ok=True)
        plan = prompts.get("reference_plan") or []
        selected = prompts.get("generation_face") or ""
        face_paths = _json(task["face_paths"], [])

        # 1) 脸部描述
        desc_path = out_dir / "describe.json"
        desc = _load_json(desc_path)
        if not desc or args.force:
            if _blocked_unknown(pilot_cfg, tid, "pilot_face_describe"):
                result.update(status="unknown_billing", error="describe unknown，不自动重试")
                return result
            desc, call = describe_face(conn, pilot_cfg, task)
            if not desc:
                result.update(status="describe_failed", error=f"{call.state} {call.error}")
                return result
            _save_json(desc_path, desc)
        result["head_angle"] = desc.get("head_angle", "")
        result["expression"] = desc.get("expression", "")
        if args.phase == "describe":
            result["status"] = "described"
            return result

        # 2) 生成脸 + 质检（失败重试 1 次）
        synth_path = out_dir / "synthetic_face.png"
        synth_qc_path = out_dir / "synthetic_qc.json"
        synth_qc = _load_json(synth_qc_path)
        if not synth_path.is_file() or not synth_qc or args.force:
            if _blocked_unknown(pilot_cfg, tid, "pilot_face_generate") \
                    or _blocked_unknown(pilot_cfg, tid, "pilot_face_generate_qc"):
                result.update(status="unknown_billing", error="生成脸/质检 unknown，不自动重试")
                return result
            refs = pick_face_inputs(face_paths, selected, desc.get("head_angle", ""))
            if not refs:
                result.update(status="synthetic_failed", error="没有可用人脸参考")
                return result
            attempts = 0
            while True:
                synth, call = generate_synthetic_face(
                    conn, pilot_cfg, task, desc, refs, synth_path, attempt=attempts,
                )
                # failed_known（如上游 400）可安全重试一次；unknown 绝不重试
                if not synth and call.state == "failed_known":
                    synth, call = generate_synthetic_face(
                        conn, pilot_cfg, task, desc, refs, synth_path,
                        attempt=attempts + 1,
                    )
                if not synth:
                    result.update(status="synthetic_failed", error=f"{call.state} {call.error}")
                    return result
                synth_qc, call = qc_synthetic_face(
                    conn, pilot_cfg, task, synth, refs[:4], desc, attempt=attempts,
                )
                _save_json(synth_qc_path, synth_qc or {"error": call.error})
                if synth_face_ok(synth_qc):
                    break
                if attempts >= 1:
                    break
                attempts += 1
                desc = dict(desc)
                desc["_retry_advice"] = (synth_qc or {}).get("retry_advice", "")
                _save_json(desc_path, desc)
        result["synthetic_qc"] = {
            "identity_gate": (synth_qc or {}).get("identity_gate"),
            "overall": (synth_qc or {}).get("overall"),
            "identity_score": (synth_qc or {}).get("identity_score"),
            "identity_confidence": (synth_qc or {}).get("identity_confidence"),
            "critical_issues": (synth_qc or {}).get("critical_issues"),
        }
        if not synth_face_ok(synth_qc):
            if not args.run_on_synthetic_qc_fail:
                result.update(status="synthetic_failed", error="生成脸质检未通过")
                return result
        if args.phase == "synthetic":
            result["status"] = "synthetic_ok"
            return result

        # 3) A：生成脸当参考（A 失败不阻断 B）
        a_path = out_dir / "variantA.png"
        a_qc_path = out_dir / "variantA_qc.json"
        a_qc = _load_json(a_qc_path)
        a_error = ""
        if not a_path.is_file() or not a_qc or args.force:
            if _blocked_unknown(pilot_cfg, tid, "pilot_generate_a"):
                a_error = "A unknown_billing，不自动重试"
            else:
                a_plan = build_variant_plan(plan, str(synth_path), desc.get("head_angle", ""))
                if not a_plan:
                    a_error = "A 参考图计划构建失败"
                else:
                    a_prompt = build_one_shot_prompt(
                        task, a_plan, _analysis(prompts),
                        face_view=desc.get("head_angle", ""),
                    ) or prompts.get("one_shot_prompt", "")
                    a_path, call = run_variant_generate(
                        conn, pilot_cfg, task, a_prompt, a_plan,
                        a_path, stage="pilot_generate_a",
                    )
                    if not a_path and call.state == "failed_known":
                        a_path, call = run_variant_generate(
                            conn, pilot_cfg, task, a_prompt, a_plan,
                            a_path, stage="pilot_generate_a", attempt=1,
                        )
                    if not a_path:
                        a_error = f"{call.state} {call.error}"
                    else:
                        a_qc, call = run_pilot_qc(conn, pilot_cfg, task, a_path, "a")
                        _save_json(a_qc_path, a_qc or {"error": call.error})
        result["A"] = {
            "face_pass": face_passed(a_qc),
            "clean": clean_pass(a_qc),
            "failed": failed_items(a_qc),
            "overall": (a_qc or {}).get("_overall"),
            "error": a_error,
        }

        variants = {
            x.strip().upper()
            for x in getattr(args, "variants", "A,B").split(",") if x.strip()
        }
        if "B" not in variants:
            result["B"] = {"face_pass": False, "failed": [], "overall": None, "error": "skipped"}
            result["status"] = "ok"
            return result

        # 4) B：先换脸，再出图
        swap_path = out_dir / "swapped_base.png"
        swap_qc_path = out_dir / "swap_qc.json"
        swap_qc = _load_json(swap_qc_path)
        if not swap_path.is_file() or not swap_qc or args.force:
            if _blocked_unknown(pilot_cfg, tid, "pilot_face_swap") \
                    or _blocked_unknown(pilot_cfg, tid, "pilot_face_swap_qc"):
                result.update(status="B_failed", error="换脸/换脸质检 unknown，不自动重试")
                return result
            swap_path, call = swap_face_onto_model(
                conn, pilot_cfg, task, synth_path, swap_path,
            )
            if not swap_path and call.state == "failed_known":
                swap_path, call = swap_face_onto_model(
                    conn, pilot_cfg, task, synth_path, swap_path, attempt=1,
                )
            if not swap_path:
                result.update(status="B_failed", error=f"swap {call.state} {call.error}")
                return result
            swap_qc, call = qc_swapped_base(
                conn, pilot_cfg, task, swap_path, synth_path,
            )
            _save_json(swap_qc_path, swap_qc or {"error": call.error})
        result["B_swap"] = {
            "face_is_target": (swap_qc or {}).get("face_is_target"),
            "overall": (swap_qc or {}).get("overall"),
            "reason": (swap_qc or {}).get("reason"),
        }
        if not swap_qc or swap_qc.get("face_is_target") != "pass" \
                or swap_qc.get("overall") != "pass":
            result.update(status="B_failed", error="换脸质检未通过")
            return result

        b_path = out_dir / "variantB.png"
        b_qc_path = out_dir / "variantB_qc.json"
        b_qc = _load_json(b_qc_path)
        if not b_path.is_file() or not b_qc or args.force:
            if _blocked_unknown(pilot_cfg, tid, "pilot_generate_b") \
                    or _blocked_unknown(pilot_cfg, tid, "pilot_qc_b"):
                result.update(status="B_failed", error="B 出图/质检 unknown，不自动重试")
                return result
            b_plan = build_variant_plan(
                plan, str(synth_path), desc.get("head_angle", ""),
                base_path=str(swap_path),
            )
            if not b_plan:
                result.update(status="B_failed", error="B 参考图计划构建失败")
                return result
            b_prompt = build_one_shot_prompt(
                task, b_plan, _analysis(prompts),
                face_view=desc.get("head_angle", ""),
            ) or prompts.get("one_shot_prompt", "")
            b_path, call = run_variant_generate(
                conn, pilot_cfg, task, b_prompt, b_plan,
                b_path, stage="pilot_generate_b", preserve_face=True,
            )
            if not b_path and call.state == "failed_known":
                b_path, call = run_variant_generate(
                    conn, pilot_cfg, task, b_prompt, b_plan,
                    b_path, stage="pilot_generate_b", attempt=1,
                    preserve_face=True,
                )
            if not b_path:
                result.update(status="B_failed", error=f"{call.state} {call.error}")
                return result
            b_qc, call = run_pilot_qc(conn, pilot_cfg, task, b_path, "b")
            _save_json(b_qc_path, b_qc or {"error": call.error})
        result["B"] = {
            "face_pass": face_passed(b_qc),
            "clean": clean_pass(b_qc),
            "failed": failed_items(b_qc),
            "overall": (b_qc or {}).get("_overall"),
        }
        result["status"] = "ok"
        return result
    except Exception as exc:  # noqa: BLE001
        result.update(status="error", error=str(exc))
        return result
    finally:
        conn.close()
        prod.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="人脸前置生成试点")
    parser.add_argument("--config", required=True)
    parser.add_argument("--ids", default=",".join(map(str, DEFAULT_IDS)))
    parser.add_argument("--out-dir", default="run/project_12.8/pilot_face_gen")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--variants", default="A,B", help="A,B 或 A（第二轮只跑 A）")
    parser.add_argument("--phase", choices=["describe", "synthetic", "variants", "all"], default="all")
    parser.add_argument("--max-calls", type=int, default=120)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--skip-existing", dest="skip_existing", action="store_true", default=True)
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--run-on-synthetic-qc-fail", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.force:
        args.skip_existing = False

    cfg = load_config(args.config)
    ids = [int(x) for x in args.ids.split(",") if x.strip()]
    if args.limit:
        ids = ids[: args.limit]
    out_dir = Path(args.out_dir)
    pilot_cfg = replace(
        cfg,
        db_path=out_dir / "pilot.db",
        artifacts_dir=out_dir / "artifacts",
        cache_dir=out_dir / "cache",
        logs_dir=out_dir / "logs",
        daily_paid_call_limit=min(cfg.daily_paid_call_limit or 120, 120),
    )

    prod = _prod_conn(cfg)
    try:
        tasks = []
        for tid in ids:
            task = prod.execute("SELECT * FROM tasks WHERE id=?", (tid,)).fetchone()
            if not task:
                print(f"task {tid}: 不存在")
                continue
            ok, error, prompts = _validate(task)
            if not ok:
                print(f"task {tid}: 跳过 {error}")
                continue
            tasks.append((tid, task, prompts))
        before = _prod_stats(prod)
        before_calls = int(prod.execute("SELECT COUNT(*) c FROM api_calls").fetchone()["c"])
    finally:
        prod.close()

    if args.dry_run:
        total = 0
        variants = {
            x.strip().upper()
            for x in getattr(args, "variants", "A,B").split(",") if x.strip()
        }
        for tid, task, prompts in tasks:
            n = {"describe": 1, "synthetic": 2, "variants": 6, "all": 9}[args.phase]
            if "B" not in variants and args.phase in ("variants", "all"):
                n = {"describe": 1, "synthetic": 2, "variants": 4, "all": 5}[args.phase]
            total += n
            print(
                f"task {tid}: {task['sku']} {Path(task['model_path']).name} "
                f"face={Path(prompts.get('generation_face') or '').name} "
                f"view={prompts.get('face_view')} calls~{n}"
            )
        print(f"dry-run tasks={len(tasks)} estimated_calls={total}")
        return 0

    pilot_cfg.ensure_dirs()
    db.init_db(pilot_cfg)
    recovered = _recover_pilot_inflight(pilot_cfg)
    if recovered:
        print(f"pilot 未完成调用标记为 unknown: {recovered}")

    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = {}
        for tid, _task, _prompts in tasks:
            if _calls(pilot_cfg) >= args.max_calls:
                print(f"达到 --max-calls {args.max_calls}，停止提交新任务")
                break
            futures[pool.submit(process_task, cfg, pilot_cfg, tid, args)] = tid
        for future in as_completed(futures):
            tid = futures[future]
            try:
                item = future.result()
            except Exception as exc:  # noqa: BLE001
                item = {"id": tid, "status": "error", "error": str(exc)}
            results.append(item)
            print(
                f"task {tid}: {item.get('status')} "
                f"A={item.get('A')} B={item.get('B')} {item.get('error', '')}"
            )

    prod = _prod_conn(cfg)
    try:
        after = _prod_stats(prod)
        after_calls = int(prod.execute("SELECT COUNT(*) c FROM api_calls").fetchone()["c"])
    finally:
        prod.close()
    pilot = _pilot_conn(pilot_cfg)
    try:
        call_rows = [dict(r) for r in pilot.execute(
            "SELECT id, task_id, stage, attempt, model, state, http_status, "
            "sent_at, finished_at, error FROM api_calls ORDER BY id"
        )]
    finally:
        pilot.close()

    results.sort(key=lambda x: x.get("id", 0))
    a_pass = sum(1 for x in results if (x.get("A") or {}).get("face_pass"))
    b_pass = sum(1 for x in results if (x.get("B") or {}).get("face_pass"))
    a_clean = sum(1 for x in results if (x.get("A") or {}).get("clean"))
    b_clean = sum(1 for x in results if (x.get("B") or {}).get("clean"))
    a_reg = sum(1 for x in results if
                set((x.get("A") or {}).get("failed") or []) & REGRESSION_ITEMS)
    b_reg = sum(1 for x in results if
                set((x.get("B") or {}).get("failed") or []) & REGRESSION_ITEMS)
    a_pose = sum(1 for x in results if
                 "person_identity_pose" in ((x.get("A") or {}).get("failed") or []))
    b_pose = sum(1 for x in results if
                 "person_identity_pose" in ((x.get("B") or {}).get("failed") or []))
    summary = {
        "generated_at": now_iso(),
        "ids": ids,
        "phase": args.phase,
        "results": results,
        "aggregate": {
            "tasks": len(results),
            "A_face_pass": a_pass,
            "B_face_pass": b_pass,
            "A_clean_pass": a_clean,
            "B_clean_pass": b_clean,
            "A_regressions": a_reg,
            "B_regressions": b_reg,
            "A_pose_fail": a_pose,
            "B_pose_fail": b_pose,
            "pilot_calls": len(call_rows),
            "production_task_count_before": before[0],
            "production_task_count_after": after[0],
            "production_max_updated_before": before[1],
            "production_max_updated_after": after[1],
            "production_calls_before": before_calls,
            "production_calls_after": after_calls,
        },
        "calls": call_rows,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    _save_json(out_dir / "summary.json", summary)
    with (out_dir / "summary.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "id", "sku", "model", "status", "head_angle", "expression",
            "synthetic_gate", "synthetic_overall", "synthetic_score",
            "synthetic_confidence", "synthetic_critical",
            "A_face_pass", "A_clean", "A_failed",
            "B_swap_face", "B_swap_overall",
            "B_face_pass", "B_clean", "B_failed", "error",
        ])
        for item in results:
            writer.writerow([
                item.get("id"), item.get("sku"), item.get("model"), item.get("status"),
                item.get("head_angle"), item.get("expression"),
                (item.get("synthetic_qc") or {}).get("identity_gate"),
                (item.get("synthetic_qc") or {}).get("overall"),
                (item.get("synthetic_qc") or {}).get("identity_score"),
                (item.get("synthetic_qc") or {}).get("identity_confidence"),
                ";".join((item.get("synthetic_qc") or {}).get("critical_issues") or []),
                (item.get("A") or {}).get("face_pass"),
                (item.get("A") or {}).get("clean"),
                ";".join((item.get("A") or {}).get("failed") or []),
                (item.get("B_swap") or {}).get("face_is_target"),
                (item.get("B_swap") or {}).get("overall"),
                (item.get("B") or {}).get("face_pass"),
                (item.get("B") or {}).get("clean"),
                ";".join((item.get("B") or {}).get("failed") or []),
                item.get("error", ""),
            ])
    with (out_dir / "calls.jsonl").open("w", encoding="utf-8") as fh:
        for row in call_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")

    print(
        f"done tasks={len(results)} A_pass={a_pass} A_clean={a_clean} "
        f"B_pass={b_pass} B_clean={b_clean} "
        f"A_reg={a_reg} B_reg={b_reg} A_pose={a_pose} B_pose={b_pose} "
        f"calls={len(call_rows)} -> {out_dir}"
    )
    if before != after or before_calls != after_calls:
        print("WARNING: 生产库发生变化或生产 api_calls 有新增，请检查！")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
