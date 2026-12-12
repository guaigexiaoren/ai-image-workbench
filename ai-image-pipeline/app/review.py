"""局域网审核台：列表、详情、图片流、人工决策。"""
from __future__ import annotations

import hmac
import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import db
from .config import Config
from .deliver import deliver_task
from .models import (
    ABANDONED, DONE, GENERATE_RUNNING, NEEDS_REVIEW, PENDING, PROMPT_RUNNING,
    QC_RUNNING, REDO_QUEUED, UNKNOWN_BILLING, transition,
)
from .pipeline import publish
from .prompts import append_feedback
from .util import mime_for_path, now_iso

log = logging.getLogger(__name__)

STATUS_LABELS = {
    PENDING: "待处理",
    PROMPT_RUNNING: "分析服装/写提示词",
    GENERATE_RUNNING: "一次生成中",
    QC_RUNNING: "质检中",
    NEEDS_REVIEW: "待人工复核",
    UNKNOWN_BILLING: "计费不明",
    REDO_QUEUED: "重做排队",
    DONE: "已发布",
    ABANDONED: "已放弃",
}


class ReviewHandler(BaseHTTPRequestHandler):
    cfg: Config = None  # type: ignore[assignment]

    # ---------- 基础 ----------
    def log_message(self, fmt, *args):
        log.debug("review %s - %s", self.address_string(), fmt % args)

    def _cookie(self, name: str) -> str | None:
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" in part:
                key, value = part.strip().split("=", 1)
                if key == name:
                    return value
        return None

    def _auth(self, need_header: bool = False) -> bool:
        token = self.cfg.review_token
        if not token:
            return True
        if need_header:
            supplied = self.headers.get("X-Review-Token") or self._cookie("review_csrf")
            return bool(supplied) and hmac.compare_digest(supplied, token)
        query_token = parse_qs(urlparse(self.path).query).get("token", [None])[0]
        supplied = query_token or self._cookie("review_auth") or self.headers.get("X-Review-Token")
        if query_token and hmac.compare_digest(query_token, token):
            self._set_auth_cookie = True
        return bool(supplied) and hmac.compare_digest(supplied, token)

    def _send(self, code: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if getattr(self, "_set_auth_cookie", False):
            token = self.cfg.review_token
            self.send_header("Set-Cookie", f"review_auth={token}; Path=/; HttpOnly; SameSite=Strict")
            self.send_header("Set-Cookie", f"review_csrf={token}; Path=/; SameSite=Strict")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _json(self, code: int, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b"{}"
        try:
            obj = json.loads(raw.decode("utf-8"))
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}

    def _serve_file(self, filename: str, content_type: str):
        path = Path(self.cfg.web_dir) / filename
        if not path.is_file():
            return self._send(404, b"not found")
        self._send(200, path.read_bytes(), content_type)

    def _path_allowed(self, path: str | Path) -> bool:
        resolved = Path(path).resolve()
        for root in (Path(self.cfg.root).resolve(), Path(self.cfg.run_dir).resolve()):
            try:
                resolved.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    # ---------- GET ----------
    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/healthz":
            return self._json(200, {"ok": True})
        if not self._auth():
            return self._send(401, "unauthorized".encode())

        if path in ("/", "/index.html") or path.startswith("/task/"):
            return self._serve_file("index.html", "text/html; charset=utf-8")
        if path == "/app.js":
            return self._serve_file("app.js", "application/javascript; charset=utf-8")
        if path == "/style.css":
            return self._serve_file("style.css", "text/css; charset=utf-8")
        if path == "/api/tasks":
            return self._api_task_list(parsed.query)
        if path == "/api/overview":
            return self._api_overview()
        if path.startswith("/api/tasks/"):
            return self._api_task_detail(path)
        if path.startswith("/img/"):
            return self._serve_image(path)
        return self._send(404, b"not found")

    def _task_summary(self, row) -> dict:
        return {
            "id": row["id"],
            "task_key": row["task_key"],
            "project": row["project"],
            "sku": row["sku"],
            "status": row["status"],
            "status_label": STATUS_LABELS.get(row["status"], row["status"]),
            "attempt": row["attempt"],
            "task_type": row["task_type"],
            "qc_overall": row["qc_overall"],
            "last_error": row["last_error"],
            "has_final": bool(row["final_path"]),
            "model_name": Path(row["model_path"]).name,
            "clothing_count": len(json.loads(row["clothing_paths"])),
            "updated_at": row["updated_at"],
        }

    def _api_task_list(self, query: str):
        qs = parse_qs(query)
        status = qs.get("status", ["all"])[0]
        project = qs.get("project", [""])[0].strip()
        date_from = qs.get("from", [""])[0].strip()
        date_to = qs.get("to", [""])[0].strip()
        try:
            limit = min(200, max(1, int(qs.get("limit", ["100"])[0])))
            offset = max(0, int(qs.get("offset", ["0"])[0]))
        except ValueError:
            limit, offset = 100, 0
        where: list[str] = []
        params: list = []
        if status and status != "all":
            where.append("status=?")
            params.append(status)
        if project:
            where.append("project=?")
            params.append(project)
        if date_from:
            where.append("date(updated_at,'localtime')>=?")
            params.append(date_from)
        if date_to:
            where.append("date(updated_at,'localtime')<=?")
            params.append(date_to)
        sql = "SELECT * FROM tasks"
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        conn = db.connect(self.cfg)
        try:
            rows = conn.execute(sql, (*params, limit, offset)).fetchall()
        finally:
            conn.close()
        return self._json(200, {"tasks": [self._task_summary(r) for r in rows]})

    def _api_overview(self):
        conn = db.connect(self.cfg)
        try:
            counts = {
                r["status"]: r["n"]
                for r in conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
            }
            alerts = [dict(r) for r in db.open_alerts(conn)]
            paid = conn.execute(
                "SELECT COUNT(*) AS n FROM api_calls "
                "WHERE date(created_at,'localtime')=date('now','localtime') "
                "AND state IN ('sent','succeeded','unknown')"
            ).fetchone()["n"]
            unknown = conn.execute(
                "SELECT COUNT(*) AS n FROM api_calls WHERE state='unknown'"
            ).fetchone()["n"]
            projects = [
                r["project"] for r in conn.execute(
                    "SELECT DISTINCT project FROM tasks ORDER BY project"
                )
            ]
        finally:
            conn.close()
        return self._json(200, {
            "counts": counts,
            "alerts": alerts,
            "paid_calls_today": paid,
            "unknown_calls": unknown,
            "projects": projects,
        })

    def _api_task_detail(self, path: str):
        try:
            task_id = int(path.strip("/").split("/")[2])
        except (IndexError, ValueError):
            return self._send(400, b"bad task id")
        conn = db.connect(self.cfg)
        try:
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not row:
                return self._send(404, b"not found")
            detail = dict(row)
            for key in (
                "clothing_paths", "clothing_hashes", "face_paths", "face_hashes",
                "clothing_roles", "garment_keywords", "length_hint", "retouch_meta",
            ):
                if detail.get(key):
                    detail[key] = json.loads(detail[key])
            for key in ("prompt_json", "qc_json", "tryon_qc_json"):
                if detail.get(key):
                    detail[key] = json.loads(detail[key])
            detail["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
            detail["api_calls"] = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM api_calls WHERE task_id=? ORDER BY id", (task_id,)
                )
            ]
            detail["decisions"] = [
                dict(r) for r in conn.execute(
                    "SELECT * FROM decisions WHERE task_id=? ORDER BY id", (task_id,)
                )
            ]
        finally:
            conn.close()
        return self._json(200, detail)

    def _serve_image(self, path: str):
        parts = path.strip("/").split("/")
        if len(parts) < 3:
            return self._send(404, b"bad image path")
        try:
            task_id = int(parts[1])
        except ValueError:
            return self._send(400, b"bad task id")
        slot = "/".join(parts[2:])

        conn = db.connect(self.cfg)
        try:
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        finally:
            conn.close()
        if not task:
            return self._send(404, b"not found")

        if slot == "model":
            target = task["model_path"]
        elif slot == "face":
            target = task["face_path"]
        elif slot.startswith("face/"):
            try:
                index = int(slot.split("/", 1)[1])
                target = json.loads(task["face_paths"] or "[]")[index]
            except (ValueError, IndexError, TypeError):
                return self._send(404, b"bad face index")
        elif slot == "tryon":
            target = task["tryon_path"]
        elif slot == "final":
            target = task["final_path"]
        elif slot.startswith("garment/"):
            try:
                index = int(slot.split("/", 1)[1])
                target = json.loads(task["clothing_paths"])[index]
            except (ValueError, IndexError):
                return self._send(404, b"bad garment index")
        else:
            return self._send(404, b"unknown slot")

        if not target or not Path(target).exists():
            return self._send(404, b"file missing")
        if not self._path_allowed(target):
            return self._send(403, b"forbidden")
        self._send(200, Path(target).read_bytes(), mime_for_path(target))

    # ---------- POST ----------
    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        if not self._auth(need_header=True):
            return self._send(403, b"forbidden")
        if path.startswith("/api/tasks/") and path.endswith("/decision"):
            return self._api_decision(path)
        return self._send(404, b"not found")

    def _api_decision(self, path: str):
        try:
            task_id = int(path.strip("/").split("/")[2])
        except (IndexError, ValueError):
            return self._send(400, b"bad task id")
        payload = self._read_json()
        action = str(payload.get("action", ""))
        note = payload.get("note") or None
        from_stage = str(payload.get("from_stage") or "")

        conn = db.connect(self.cfg)
        try:
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                return self._send(404, b"not found")
            status = task["status"]
            to_status = None
            fields: dict = {}

            if action == "approve":
                if status != NEEDS_REVIEW:
                    return self._json(409, {"error": f"当前状态 {status} 不能通过"})
                published = publish(self.cfg, task, approved_by="web")
                if not published:
                    return self._json(400, {"error": "成品文件不存在，无法发布"})
                to_status = DONE
                fields = {
                    "published_path": str(published),
                    "qc_overall": "manual_pass",
                    "next_run_at": None,
                }

            elif action in ("redo", "redo_with_note"):
                if status not in (NEEDS_REVIEW, UNKNOWN_BILLING):
                    return self._json(409, {"error": f"当前状态 {status} 不能重做"})
                resume = from_stage if from_stage in ("prompt", "generate") else "generate"
                fields = {
                    "attempt": 0,
                    "resume_stage": resume,
                    "review_note": note,
                    "last_error": None,
                    "published_path": None,
                    "next_run_at": now_iso(),
                }
                if action == "redo_with_note" and note and resume == "generate":
                    prompts = json.loads(task["prompt_json"]) if task["prompt_json"] else {}
                    qc = json.loads(task["qc_json"]) if task["qc_json"] else None
                    updated = append_feedback(prompts, qc, note=note, stage="one_shot")
                    fields["prompt_json"] = json.dumps(updated, ensure_ascii=False)
                to_status = REDO_QUEUED

            elif action == "abandon":
                if status in (DONE, ABANDONED):
                    return self._json(409, {"error": "任务已结束"})
                to_status = ABANDONED
                fields = {"next_run_at": None}

            elif action == "recover_result":
                return self._json(400, {"error": "第一版暂不支持手动取回结果"})

            else:
                return self._json(400, {"error": f"未知操作: {action}"})

            if not transition(conn, task["id"], status, to_status, task["version"], **fields):
                conn.rollback()
                return self._json(409, {"error": "任务状态已变化，请刷新后重试"})

            conn.execute(
                "INSERT INTO decisions(task_id, action, note, actor, from_status, to_status, created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (task["id"], action, note, "web", status, to_status, now_iso()),
            )
            if action == "approve":
                updated = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                try:
                    deliver_task(self.cfg, conn, updated, force=True, approved_by="web")
                except Exception as exc:  # noqa: BLE001
                    log.exception("刷新审核图失败 task=%s", task_id)
                    db.add_alert(
                        conn, "deliver_failed", project=task["project"], sku=task["sku"],
                        task_id=task_id, detail=str(exc)[:500],
                    )
            conn.commit()
            return self._json(200, {"ok": True, "status": to_status})
        finally:
            conn.close()


def make_server(cfg: Config) -> ThreadingHTTPServer:
    handler = type("BoundReviewHandler", (ReviewHandler,), {"cfg": cfg})
    server = ThreadingHTTPServer((cfg.review_host, cfg.review_port), handler)
    server.daemon_threads = True
    return server
