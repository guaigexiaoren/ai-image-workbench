"""Worker 主循环：一次生成 → 质检 → 发布/人工。"""
from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import api88, db
from .config import Config
from .deliver import deliver_task, save_generated_image
from .faces import select_generation_face
from .generate import run_generate
from .models import (
    DONE, GENERATE_RUNNING, NEEDS_REVIEW, PENDING, PROMPT_RUNNING,
    QC_RUNNING, REDO_QUEUED, RUNNING_STATUSES, UNKNOWN_BILLING,
    backoff_iso, transition,
)
from .prompts import append_feedback, generate_prompts
from .qc import run_qc
from .scanner import scan_once
from .util import atomic_write, now_iso

log = logging.getLogger(__name__)

CLAIMABLE = [PENDING, REDO_QUEUED, PROMPT_RUNNING, GENERATE_RUNNING, QC_RUNNING]


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def publish(
    cfg: Config,
    task,
    qc_json: str | None = None,
    qc_overall: str | None = None,
    approved_by: str | None = None,
) -> Path | None:
    """合格或人工通过后，原子写入 货号/AI成品/。"""
    final = Path(task["final_path"]) if task["final_path"] else None
    if not final or not final.exists():
        return None
    if task["published_path"]:
        existing = Path(task["published_path"])
        if existing.exists() and existing.parent.name == "成功对比图":
            return existing

    model_parent = Path(task["model_path"]).parent
    sku_dir = model_parent.parent if model_parent.name == "模特图" else model_parent
    out_dir = sku_dir / "AI成品" / "成功对比图"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(task["model_path"]).stem
    ext = final.suffix
    task_type = task["task_type"] or "未分类"
    meta_dir = Path(cfg.run_dir) / "published" / task["project"] / task_type / task["sku"]
    meta_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{stem}_AI{ext}"
    if target.exists():
        existing_key = None
        try:
            existing_meta = json.loads((meta_dir / f"{target.stem}.json").read_text(encoding="utf-8"))
            existing_key = existing_meta.get("task_key")
        except (OSError, ValueError, TypeError):
            pass
        if existing_key != task["task_key"]:
            target = out_dir / f"{stem}_AI_{task['task_key'][:6]}{ext}"

    atomic_write(target, final.read_bytes())
    sidecar = meta_dir / f"{target.stem}.json"
    meta = {
        "task_key": task["task_key"],
        "project": task["project"],
        "sku": task["sku"],
        "task_type": task_type,
        "model": task["model_path"],
        "face": task["face_path"],
        "faces": _json(task["face_paths"], []),
        "generation_face": _json(task["prompt_json"], {}).get("generation_face"),
        "face_view": _json(task["prompt_json"], {}).get("face_view"),
        "clothing": _json(task["clothing_paths"], []),
        "clothing_roles": _json(task["clothing_roles"], []),
        "garment_keywords": _json(task["garment_keywords"], {}),
        "length_hint": _json(task["length_hint"], {}),
        "generation_mode": task["generation_mode"],
        "prompt_version": task["prompt_version"],
        "model_used": cfg.image_model,
        "qc_overall": qc_overall if qc_overall is not None else task["qc_overall"],
        "qc": _json(qc_json if qc_json is not None else task["qc_json"], None),
        "approved_by": approved_by,
        "created_at": now_iso(),
    }
    atomic_write(sidecar, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    log.info("已发布 %s", target)
    return target


class Pipeline:
    def __init__(self, cfg: Config, stop_event: threading.Event | None = None):
        self.cfg = cfg
        self.stop = stop_event or threading.Event()

    @staticmethod
    def _reload(conn, task_id: int):
        return conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()

    @staticmethod
    def _lease_until() -> str:
        return (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(timespec="seconds")

    def _trans(self, conn, task, to_status: str, **fields) -> bool:
        ok = transition(
            conn, task["id"], task["status"], to_status, task["version"], **fields
        )
        conn.commit()
        if not ok:
            log.warning("状态迁移冲突 task=%s %s -> %s", task["id"], task["status"], to_status)
        return ok

    def claim(self, conn):
        now = now_iso()
        placeholders = ",".join("?" for _ in CLAIMABLE)
        row = conn.execute(
            f"SELECT * FROM tasks WHERE status IN ({placeholders}) "
            "AND (next_run_at IS NULL OR next_run_at <= ?) ORDER BY id LIMIT 1",
            (*CLAIMABLE, now),
        ).fetchone()
        if not row:
            return None
        lease = self._lease_until()
        cur = conn.execute(
            "UPDATE tasks SET next_run_at=?, updated_at=? "
            "WHERE id=? AND (next_run_at IS NULL OR next_run_at <= ?)",
            (lease, now_iso(), row["id"], now),
        )
        conn.commit()
        if cur.rowcount != 1:
            return None
        return self._reload(conn, row["id"])

    def _deliver(self, conn, task) -> None:
        try:
            deliver_task(self.cfg, conn, task)
        except Exception as exc:  # noqa: BLE001
            log.exception("写对比产物失败 task=%s", task["id"])
            try:
                db.add_alert(
                    conn, "deliver_failed", project=task["project"], sku=task["sku"],
                    task_id=task["id"], detail=str(exc)[:500],
                )
            except Exception:  # noqa: BLE001
                pass

    def _save_generated(self, conn, task, path) -> None:
        try:
            save_generated_image(self.cfg, conn, task, path)
        except Exception as exc:  # noqa: BLE001
            log.exception("生成图落盘失败 task=%s", task["id"])
            try:
                db.add_alert(
                    conn, "deliver_failed", project=task["project"], sku=task["sku"],
                    task_id=task["id"], detail=str(exc)[:500],
                )
            except Exception:  # noqa: BLE001
                pass

    def _api_failure(self, conn, task, result: api88.ApiResult, stage_status: str) -> None:
        if result.state == "unknown":
            db.add_alert(
                conn, "unknown_billing",
                project=task["project"], sku=task["sku"], task_id=task["id"],
                detail=result.error,
            )
            self._trans(conn, task, UNKNOWN_BILLING, last_error=result.error, next_run_at=None)
            return
        if result.http_status == 429:
            retries = conn.execute(
                "SELECT COUNT(*) AS n FROM api_calls WHERE task_id=? AND http_status=429",
                (task["id"],),
            ).fetchone()["n"]
            if retries < 5:
                self._trans(
                    conn, task, stage_status,
                    last_error=result.error,
                    next_run_at=backoff_iso(retries),
                )
                return
        self._trans(conn, task, NEEDS_REVIEW, last_error=result.error, next_run_at=None)

    def process(self, conn, task) -> None:
        status = task["status"]

        if status == REDO_QUEUED:
            resume = task["resume_stage"] or "generate"
            to = PROMPT_RUNNING if (resume == "prompt" or not task["prompt_json"]) else GENERATE_RUNNING
            if not self._trans(conn, task, to):
                return
            task = self._reload(conn, task["id"])
            status = task["status"]

        if status == PENDING:
            if not self._trans(conn, task, PROMPT_RUNNING):
                return
            task = self._reload(conn, task["id"])
            status = task["status"]

        if status == PROMPT_RUNNING:
            if self.cfg.no_face:
                face = {
                    "visible": False, "swappable": False, "path": "", "view": "",
                    "confidence": "", "reason": "无脸模式，不选人脸",
                    "warning": "", "result": None,
                }
                skip_face = True
            else:
                face = select_generation_face(conn, self.cfg, task)
                if face["result"] is not None and face["result"].state == "unknown":
                    self._api_failure(conn, task, face["result"], PROMPT_RUNNING)
                    return
                skip_face = not face.get("swappable", face["visible"])
            prompts, analysis = generate_prompts(
                conn, self.cfg, task,
                generation_face=None if skip_face else face["path"],
                face_view=None if skip_face else face.get("view"),
                skip_face=skip_face,
            )
            if analysis is not None and analysis.state == "unknown":
                self._api_failure(conn, task, analysis, PROMPT_RUNNING)
                return
            prompts.update({
                "face_view": "" if skip_face else face.get("view", ""),
                "generation_face": "" if skip_face else face["path"],
                "face_visible": not skip_face,
                "skip_face": skip_face,
                "face_select_reason": face.get("reason", ""),
                "face_select_confidence": face.get("confidence", ""),
                "face_select_warning": face.get("warning", ""),
            })
            if task["review_note"]:
                prompts = append_feedback(prompts, None, note=task["review_note"], stage="one_shot")
            if not self._trans(
                conn, task, GENERATE_RUNNING,
                prompt_json=json.dumps(prompts, ensure_ascii=False),
                garment_keywords=json.dumps(prompts.get("garment_keywords", {}), ensure_ascii=False),
                length_hint=json.dumps(prompts.get("length_hint", {}), ensure_ascii=False),
                review_note=None,
                last_error=None, next_run_at=self._lease_until(),
            ):
                return
            task = self._reload(conn, task["id"])
            status = task["status"]

        if status == GENERATE_RUNNING:
            ok, result, path = run_generate(conn, self.cfg, task)
            if not ok:
                self._api_failure(conn, task, result, GENERATE_RUNNING)
                return
            self._save_generated(conn, task, path)
            if not self._trans(
                conn, task, QC_RUNNING, final_path=str(path), next_run_at=self._lease_until()
            ):
                return
            task = self._reload(conn, task["id"])
            status = task["status"]

        if status == QC_RUNNING:
            ok, qc = run_qc(conn, self.cfg, task)
            if not ok:
                self._api_failure(conn, task, qc, QC_RUNNING)
                return
            overall = qc.get("overall", "uncertain")
            qc_json = json.dumps(qc, ensure_ascii=False)

            if overall == "pass":
                if self.cfg.auto_publish:
                    published = publish(self.cfg, task, qc_json=qc_json, qc_overall="pass")
                    if published:
                        self._trans(
                            conn, task, DONE,
                            qc_json=qc_json, qc_overall="pass",
                            published_path=str(published), next_run_at=None, last_error=None,
                        )
                    else:
                        self._trans(
                            conn, task, NEEDS_REVIEW,
                            qc_json=qc_json, qc_overall="pass",
                            last_error="发布失败：成品文件不存在", next_run_at=None,
                        )
                else:
                    self._trans(
                        conn, task, NEEDS_REVIEW,
                        qc_json=qc_json, qc_overall="pass",
                        last_error=None, next_run_at=None,
                    )
                self._deliver(conn, self._reload(conn, task["id"]))
                return

            if overall == "fail" and task["attempt"] + 1 < self.cfg.max_rounds:
                prompts = json.loads(task["prompt_json"])
                updated = append_feedback(prompts, qc, note=task["review_note"], stage="one_shot")
                self._trans(
                    conn, task, GENERATE_RUNNING,
                    attempt=task["attempt"] + 1,
                    prompt_json=json.dumps(updated, ensure_ascii=False),
                    qc_json=qc_json, qc_overall="fail",
                    review_note=None, next_run_at=now_iso(), last_error=None,
                )
                return

            self._trans(
                conn, task, NEEDS_REVIEW,
                qc_json=qc_json, qc_overall=overall, next_run_at=None,
            )
            self._deliver(conn, self._reload(conn, task["id"]))

    def fail_task(self, conn, task, error: str) -> None:
        if task["status"] in CLAIMABLE and task["status"] != REDO_QUEUED:
            try:
                self._trans(conn, task, NEEDS_REVIEW, last_error=error[:2000], next_run_at=None)
            except Exception:  # noqa: BLE001
                log.exception("标记任务失败时出错 task=%s", task["id"])

    def worker_loop(self) -> None:
        conn = db.connect(self.cfg)
        try:
            while not self.stop.is_set():
                task = None
                try:
                    task = self.claim(conn)
                    if task is None:
                        self.stop.wait(2)
                        continue
                    self.process(conn, task)
                except Exception as exc:  # noqa: BLE001
                    log.exception("处理任务出错")
                    conn.rollback()
                    if task:
                        self.fail_task(conn, task, str(exc))
        finally:
            conn.close()


def scanner_loop(cfg: Config, stop: threading.Event) -> None:
    conn = db.connect(cfg)
    try:
        while not stop.is_set():
            try:
                scan_once(cfg, conn)
            except Exception:  # noqa: BLE001
                log.exception("扫描失败")
                conn.rollback()
            stop.wait(cfg.scan_interval_seconds)
    finally:
        conn.close()


def recover_inflight(conn, cfg: Config) -> None:
    """进程重启后：在途付费请求标 unknown；已成功但没落盘的生成结果尽量找回。"""
    rows = conn.execute(
        "SELECT id, task_id FROM api_calls WHERE state='sent' AND finished_at IS NULL"
    ).fetchall()
    for row in rows:
        conn.execute(
            "UPDATE api_calls SET state='unknown', finished_at=?, "
            "error='worker restarted while request in flight' WHERE id=?",
            (now_iso(), row["id"]),
        )
        if not row["task_id"]:
            continue
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (row["task_id"],)).fetchone()
        if task and task["status"] in RUNNING_STATUSES:
            try:
                transition(
                    conn, task["id"], task["status"], UNKNOWN_BILLING, task["version"],
                    last_error="worker restarted while request in flight", next_run_at=None,
                )
                db.add_alert(
                    conn, "unknown_billing",
                    project=task["project"], sku=task["sku"], task_id=task["id"],
                    detail="worker restarted while request in flight",
                )
            except ValueError:
                pass

    recovered = conn.execute(
        """SELECT c.task_id AS task_id, c.attempt AS attempt,
                  c.response_path AS response_path, t.status AS status, t.version AS version
           FROM api_calls c JOIN tasks t ON t.id = c.task_id
           WHERE c.state='succeeded' AND c.stage='generate' AND c.response_path IS NOT NULL
             AND c.attempt = t.attempt AND t.status='GENERATE_RUNNING'
           ORDER BY c.id"""
    ).fetchall()
    for row in recovered:
        try:
            text = Path(row["response_path"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        parsed = api88.parse_image(text)
        if not parsed:
            continue
        data, ext = parsed
        path = Path(cfg.artifacts_dir) / str(row["task_id"]) / f"final_a{row['attempt']}.{ext}"
        atomic_write(path, data)
        try:
            transition(
                conn, row["task_id"], GENERATE_RUNNING, QC_RUNNING, row["version"],
                final_path=str(path), next_run_at=None,
            )
        except ValueError:
            pass
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (row["task_id"],)).fetchone()
        if task:
            try:
                save_generated_image(cfg, conn, task, path)
            except Exception:  # noqa: BLE001
                log.exception("恢复生成图落盘失败 task=%s", row["task_id"])
