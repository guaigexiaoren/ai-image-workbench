"""命令行入口。

用法：
  python3.11 -m app init-db
  python3.11 -m app doctor
  python3.11 -m app models
  python3.11 -m app scan
  python3.11 -m app once --limit 1
  python3.11 -m app serve
  python3.11 -m app report
  python3.11 -m app task list|show|retry|approve|abandon ...
"""
from __future__ import annotations

import argparse
import json
import logging
import logging.handlers
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path

from . import api88, db
from .config import Config, load_config
from .deliver import deliver_tasks, deliver_task
from .models import (
    ABANDONED, DONE, NEEDS_REVIEW, REDO_QUEUED, UNKNOWN_BILLING,
    transition,
)
from .pipeline import Pipeline, publish, recover_inflight, scanner_loop
from .prompts import append_feedback
from .review import make_server, STATUS_LABELS
from .scanner import scan_once
from .util import cleanup_cache, image_backend, now_iso


def setup_logging(cfg: Config | None = None, verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if cfg is not None:
        cfg.logs_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                cfg.logs_dir / "app.log", maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def cmd_init_db(cfg: Config) -> int:
    db.init_db(cfg)
    print(f"数据库已初始化: {cfg.db_path}")
    return 0


def cmd_doctor(cfg: Config) -> int:
    problems = 0
    print("== 环境 ==")
    print(f"Python: {sys.version.split()[0]} ({sys.executable})")
    print(f"项目根: {Path(__file__).resolve().parent.parent}")
    print(f"配置: {cfg.db_path.parent}")

    print("\n== 素材根目录 ==")
    if cfg.root.is_dir():
        print(f"OK   {cfg.root}")
    else:
        print(f"失败 根目录不存在: {cfg.root}")
        problems += 1

    print("\n== 系统工具 ==")
    backend = image_backend()
    if backend:
        print(f"OK   图片缩放: {backend}")
    else:
        print("警告 没有图片缩放后端（Pillow/sips/PowerShell）；将原图上传，可能超过 API 大小限制")
    print(f"OK   sqlite3 模块: {sqlite3.sqlite_version}")

    print("\n== 模型与密钥 ==")
    if cfg.api_key:
        masked = cfg.api_key[:4] + "…" + cfg.api_key[-4:] if len(cfg.api_key) > 8 else "已配置"
        print(f"OK   API88_KEY: {masked}")
        try:
            ids, base = api88.list_models(cfg)
            print(f"OK   /v1/models 可用，共 {len(ids)} 个模型（线路 {base}）")
            for model in (cfg.image_model, cfg.llm_model):
                ok = model in ids
                print(f"{'OK  ' if ok else '失败'} 模型 {model}: {'可用' if ok else '不在当前分组'}")
                if not ok:
                    problems += 1
        except Exception as exc:  # noqa: BLE001
            print(f"失败 无法读取模型列表: {exc}")
            problems += 1
    else:
        print("失败 未设置 API88_KEY（真实出图会失败；可先用 mock_api 测试）")
        problems += 1

    print("\n== 数据库 ==")
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        count = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
        print(f"OK   {cfg.db_path}（任务 {count} 条）")
    finally:
        conn.close()

    print("\n== 审核台 ==")
    print(f"地址: http://127.0.0.1:{cfg.review_port}/?token={cfg.review_token}")
    print(f"token 文件: {cfg.run_dir / 'review_token.txt'}")

    print(f"\n结论：{'通过' if problems == 0 else f'有 {problems} 个问题需处理'}")
    return 0 if problems == 0 else 1


def cmd_models(cfg: Config) -> int:
    ids, base = api88.list_models(cfg)
    print(f"线路: {base}")
    for model in sorted(ids):
        mark = ""
        if model == cfg.image_model:
            mark = "  <- image_model"
        elif model == cfg.llm_model:
            mark = "  <- llm_model"
        print(model + mark)
    return 0


def cmd_scan(cfg: Config) -> int:
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        summary = scan_once(cfg, conn)
    finally:
        conn.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 0


def cmd_once(cfg: Config, limit: int) -> int:
    removed = cleanup_cache(cfg.cache_dir)
    if removed:
        print(f"清理旧缓存 {removed} 个")
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        recover_inflight(conn, cfg)
        summary = scan_once(cfg, conn)
        print("扫描:", json.dumps(summary, ensure_ascii=False))
        pipeline = Pipeline(cfg)
        seen: set[int] = set()
        idle_since = None
        while len(seen) < limit:
            task = pipeline.claim(conn)
            if task is None:
                # 其余任务可能在退避重试；最多等待 120 秒再退出。
                if idle_since is None:
                    idle_since = time.time()
                elif time.time() - idle_since > 120:
                    break
                time.sleep(2)
                continue
            idle_since = None
            if task["id"] not in seen:
                seen.add(task["id"])
                print(f"处理任务 #{task['id']} {task['project']}/{task['sku']} ({task['status']})")
            pipeline.process(conn, task)
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
        ).fetchall()
        print("任务状态:", {r["status"]: r["n"] for r in rows})
    finally:
        conn.close()
    return 0


def _lan_ip() -> str:
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except Exception:
        return "127.0.0.1"


def cmd_serve(cfg: Config) -> int:
    removed = cleanup_cache(cfg.cache_dir)
    if removed:
        print(f"清理旧缓存 {removed} 个")
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        recover_inflight(conn, cfg)
    finally:
        conn.close()

    stop = threading.Event()
    scanner = threading.Thread(target=scanner_loop, args=(cfg, stop), daemon=True, name="scanner")
    scanner.start()

    workers = []
    for i in range(cfg.concurrency):
        worker = threading.Thread(
            target=Pipeline(cfg, stop).worker_loop, daemon=True, name=f"worker-{i + 1}"
        )
        worker.start()
        workers.append(worker)

    server = make_server(cfg)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True, name="review")
    server_thread.start()

    ip = _lan_ip()
    print("=" * 60)
    print("AI换图流水线已启动")
    print(f"素材根目录: {cfg.root}")
    print(f"出图模型: {cfg.image_model}  提示词/质检模型: {cfg.llm_model}")
    print(f"审核台: http://{ip}:{cfg.review_port}/?token={cfg.review_token}")
    print(f"本机:   http://127.0.0.1:{cfg.review_port}/?token={cfg.review_token}")
    print("按 Ctrl+C 停止")
    print("=" * 60)

    try:
        while not stop.is_set():
            time.sleep(1)
    except KeyboardInterrupt:
        print("\n正在停止…")
        stop.set()
    finally:
        server.shutdown()
        server.server_close()
        for worker in workers:
            worker.join(timeout=3)
        scanner.join(timeout=3)
    return 0


def cmd_review_only(cfg: Config) -> int:
    """只启动审核台，不跑扫描/Worker（调试或人工处理时用）。"""
    db.init_db(cfg)
    server = make_server(cfg)
    ip = _lan_ip()
    print(f"审核台: http://{ip}:{cfg.review_port}/?token={cfg.review_token}")
    print(f"本机:   http://127.0.0.1:{cfg.review_port}/?token={cfg.review_token}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_report(cfg: Config) -> int:
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status ORDER BY status"
        ).fetchall()
        calls = conn.execute(
            "SELECT state, COUNT(*) AS n FROM api_calls "
            "WHERE date(created_at,'localtime')=date('now','localtime') GROUP BY state"
        ).fetchall()
        unknown = conn.execute(
            "SELECT COUNT(*) AS n FROM api_calls WHERE state='unknown'"
        ).fetchone()["n"]
        alerts = db.open_alerts(conn)
    finally:
        conn.close()
    print("== 任务状态 ==")
    for row in rows:
        print(f"{STATUS_LABELS.get(row['status'], row['status'])}: {row['n']}")
    if not rows:
        print("(无任务)")
    print("\n== 今日 API 调用 ==")
    for row in calls:
        print(f"{row['state']}: {row['n']}")
    if not calls:
        print("(无调用)")
    print(f"历史计费不明(unknown): {unknown}")
    print(f"未解决告警: {len(alerts)}")
    for alert in alerts[:20]:
        print(f"  - {alert['kind']} {alert['project'] or ''}/{alert['sku'] or ''}: {alert['detail'] or ''}")
    return 0


def _load_task(conn, task_id: int):
    return conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()


def cmd_deliver(cfg: Config, projects: list[str] | None, force: bool, dry_run: bool) -> int:
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        summary = deliver_tasks(cfg, conn, projects=projects, force=force, dry_run=dry_run)
        conn.commit()
    finally:
        conn.close()
    print("写入汇总:", json.dumps(summary, ensure_ascii=False))
    return 0


def cmd_task(cfg: Config, args) -> int:
    db.init_db(cfg)
    conn = db.connect(cfg)
    try:
        if args.action == "list":
            rows = conn.execute(
                "SELECT id, project, sku, status, attempt, qc_overall, last_error FROM tasks ORDER BY id DESC LIMIT 200"
            ).fetchall()
            for row in rows:
                print(
                    f"#{row['id']}\t{row['project']}/{row['sku']}\t{row['status']}"
                    f"\tround={row['attempt'] + 1}\tqc={row['qc_overall'] or '-'}\t{row['last_error'] or ''}"
                )
            return 0

        task = _load_task(conn, args.id)
        if not task:
            print(f"任务不存在: {args.id}")
            return 1

        if args.action == "show":
            detail = dict(task)
            for key in (
                "clothing_paths", "clothing_roles", "garment_keywords", "length_hint",
                "prompt_json", "qc_json", "tryon_qc_json",
            ):
                if detail.get(key):
                    try:
                        detail[key] = json.loads(detail[key])
                    except json.JSONDecodeError:
                        pass
            print(json.dumps(detail, ensure_ascii=False, indent=2, default=str))
            return 0

        if args.action == "retry":
            if task["status"] not in (NEEDS_REVIEW, UNKNOWN_BILLING):
                print(f"当前状态 {task['status']} 不能重做")
                return 1
            fields = dict(
                attempt=0, resume_stage=args.from_stage, review_note=args.note,
                published_path=None, last_error=None, next_run_at=now_iso(),
            )
            if args.from_stage == "prompt":
                fields["prompt_json"] = None
            elif args.note and task["prompt_json"]:
                prompts = json.loads(task["prompt_json"])
                qc = json.loads(task["qc_json"]) if task["qc_json"] else None
                fields["prompt_json"] = json.dumps(
                    append_feedback(prompts, qc, note=args.note, stage="one_shot"),
                    ensure_ascii=False,
                )
            ok = transition(
                conn, task["id"], task["status"], REDO_QUEUED, task["version"], **fields
            )
        elif args.action == "approve":
            if task["status"] != NEEDS_REVIEW:
                print(f"当前状态 {task['status']} 不能通过")
                return 1
            published = publish(cfg, task, approved_by="cli")
            if not published:
                print("成品文件不存在，无法发布")
                return 1
            ok = transition(
                conn, task["id"], task["status"], DONE, task["version"],
                published_path=str(published), qc_overall="manual_pass", next_run_at=None,
            )
            if ok:
                conn.execute(
                    "INSERT INTO decisions(task_id, action, note, actor, from_status, to_status, created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (task["id"], "approve", args.note, "cli", task["status"], DONE, now_iso()),
                )
        elif args.action == "abandon":
            ok = transition(
                conn, task["id"], task["status"], ABANDONED, task["version"],
                next_run_at=None,
            )
        else:
            print(f"未知操作: {args.action}")
            return 1

        if ok and args.action == "approve":
            updated = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            try:
                deliver_task(cfg, conn, updated, force=True, approved_by="cli")
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).exception("刷新审核图失败 task=%s", task["id"])
                db.add_alert(
                    conn, "deliver_failed", project=task["project"], sku=task["sku"],
                    task_id=task["id"], detail=str(exc)[:500],
                )
        conn.commit()
        print("OK" if ok else "状态已变化，未执行")
        return 0 if ok else 1
    finally:
        conn.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app", description="AI 换衣+换脸流水线")
    parser.add_argument("--config", help="配置文件路径（默认 config/config.json）")
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db")
    sub.add_parser("doctor")
    sub.add_parser("models")
    sub.add_parser("scan")

    once = sub.add_parser("once")
    once.add_argument("--limit", type=int, default=1)

    sub.add_parser("serve")
    sub.add_parser("review")
    sub.add_parser("report")

    deliver = sub.add_parser("deliver")
    deliver.add_argument("--project", action="append", default=None)
    deliver.add_argument("--force", action="store_true")
    deliver.add_argument("--dry-run", action="store_true")

    task = sub.add_parser("task")
    task.add_argument("action", choices=["list", "show", "retry", "approve", "abandon"])
    task.add_argument("id", nargs="?", type=int)
    task.add_argument("--note", default=None)
    task.add_argument("--from", dest="from_stage", choices=["prompt", "generate"], default="generate")

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    cfg = load_config(args.config)
    setup_logging(cfg, args.verbose)

    if args.command == "init-db":
        return cmd_init_db(cfg)
    if args.command == "doctor":
        return cmd_doctor(cfg)
    if args.command == "models":
        return cmd_models(cfg)
    if args.command == "scan":
        return cmd_scan(cfg)
    if args.command == "once":
        return cmd_once(cfg, args.limit)
    if args.command == "serve":
        return cmd_serve(cfg)
    if args.command == "deliver":
        return cmd_deliver(cfg, args.project, args.force, args.dry_run)
    if args.command == "review":
        return cmd_review_only(cfg)
    if args.command == "report":
        return cmd_report(cfg)
    if args.command == "task":
        return cmd_task(cfg, args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
