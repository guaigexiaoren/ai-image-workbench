"""SQLite 存储：任务、文件指纹、付费台账、人工决策、告警。"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from .config import Config
from .util import now_iso, sha256_file

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id INTEGER PRIMARY KEY,
  task_key TEXT NOT NULL UNIQUE,
  project TEXT NOT NULL,
  sku TEXT NOT NULL,
  model_path TEXT NOT NULL,
  model_hash TEXT NOT NULL,
  face_path TEXT,
  face_hash TEXT,
  face_paths TEXT,
  face_hashes TEXT,
  clothing_paths TEXT NOT NULL,
  clothing_hashes TEXT NOT NULL,
  task_type TEXT,
  clothing_roles TEXT,
  garment_keywords TEXT,
  length_hint TEXT,
  generation_mode TEXT,
  prompt_version TEXT,
  retouch_path TEXT,
  retouch_meta TEXT,
  status TEXT NOT NULL,
  attempt INTEGER NOT NULL DEFAULT 0,
  prompt_json TEXT,
  tryon_path TEXT,
  final_path TEXT,
  published_path TEXT,
  qc_json TEXT,
  tryon_qc_json TEXT,
  qc_overall TEXT,
  review_note TEXT,
  resume_stage TEXT,
  next_run_at TEXT,
  last_error TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_claim ON tasks(status, next_run_at);
CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project, sku);

CREATE TABLE IF NOT EXISTS files (
  path TEXT PRIMARY KEY,
  size INTEGER NOT NULL,
  mtime_ns INTEGER NOT NULL,
  sha256 TEXT NOT NULL,
  kind TEXT,
  seen_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_calls (
  id INTEGER PRIMARY KEY,
  task_id INTEGER REFERENCES tasks(id),
  stage TEXT NOT NULL,
  attempt INTEGER NOT NULL,
  model TEXT NOT NULL,
  endpoint TEXT NOT NULL,
  state TEXT NOT NULL,
  http_status INTEGER,
  sent_at TEXT,
  finished_at TEXT,
  response_path TEXT,
  error TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_unknown ON api_calls(state, sent_at);
CREATE INDEX IF NOT EXISTS idx_api_task ON api_calls(task_id, id);

CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY,
  task_id INTEGER NOT NULL REFERENCES tasks(id),
  action TEXT NOT NULL,
  note TEXT,
  actor TEXT NOT NULL,
  from_status TEXT,
  to_status TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(task_id, id);

CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,
  project TEXT,
  sku TEXT,
  task_id INTEGER,
  detail TEXT,
  created_at TEXT NOT NULL,
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alerts_open ON alerts(resolved_at, kind);
"""


def connect(cfg: Config) -> sqlite3.Connection:
    conn = sqlite3.connect(str(cfg.db_path), timeout=5, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(cfg: Config) -> None:
    conn = connect(cfg)
    try:
        conn.executescript(SCHEMA)
        cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        if "tryon_qc_json" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN tryon_qc_json TEXT")
        if "face_paths" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN face_paths TEXT")
        if "face_hashes" not in cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN face_hashes TEXT")
        for name in (
            "task_type", "clothing_roles", "garment_keywords", "length_hint",
            "generation_mode", "prompt_version", "retouch_path", "retouch_meta",
        ):
            if name not in cols:
                conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} TEXT")
        conn.commit()
    finally:
        conn.close()


def get_or_create_hash(conn: sqlite3.Connection, path: str | Path, kind: str) -> str:
    """按 (size, mtime_ns) 复用旧 hash，避免每次扫描都重读大图。"""
    path = str(path)
    st = os.stat(path)
    row = conn.execute(
        "SELECT size, mtime_ns, sha256 FROM files WHERE path=?", (path,)
    ).fetchone()
    if row and row["size"] == st.st_size and row["mtime_ns"] == st.st_mtime_ns:
        conn.execute("UPDATE files SET seen_at=? WHERE path=?", (now_iso(), path))
        return str(row["sha256"])
    digest = sha256_file(path)
    conn.execute(
        """INSERT INTO files(path, size, mtime_ns, sha256, kind, seen_at)
           VALUES(?,?,?,?,?,?)
           ON CONFLICT(path) DO UPDATE SET
             size=excluded.size, mtime_ns=excluded.mtime_ns,
             sha256=excluded.sha256, kind=excluded.kind, seen_at=excluded.seen_at""",
        (path, st.st_size, st.st_mtime_ns, digest, kind, now_iso()),
    )
    return digest


def insert_task(
    conn: sqlite3.Connection,
    *,
    task_key: str,
    project: str,
    sku: str,
    model_path: str,
    model_hash: str,
    face_path: str | None,
    face_hash: str | None,
    clothing_paths: list[str],
    clothing_hashes: list[str],
    face_paths: list[str] | None = None,
    face_hashes: list[str] | None = None,
    task_type: str | None = None,
    clothing_roles: list[dict] | None = None,
    generation_mode: str = "one_shot",
    prompt_version: str = "one_shot_v1",
) -> sqlite3.Row:
    now = now_iso()
    conn.execute(
        """INSERT OR IGNORE INTO tasks(
             task_key, project, sku, model_path, model_hash,
             face_path, face_hash, face_paths, face_hashes,
             clothing_paths, clothing_hashes,
             task_type, clothing_roles, generation_mode, prompt_version,
             status, attempt, created_at, updated_at, version)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'PENDING', 0, ?, ?, 0)""",
        (
            task_key, project, sku, model_path, model_hash,
            face_path, face_hash,
            json.dumps(face_paths if face_paths is not None else ([face_path] if face_path else []), ensure_ascii=False),
            json.dumps(face_hashes if face_hashes is not None else ([face_hash] if face_hash else []), ensure_ascii=False),
            json.dumps(clothing_paths, ensure_ascii=False),
            json.dumps(clothing_hashes, ensure_ascii=False),
            task_type,
            json.dumps(clothing_roles or [], ensure_ascii=False),
            generation_mode,
            prompt_version,
            now, now,
        ),
    )
    return conn.execute("SELECT * FROM tasks WHERE task_key=?", (task_key,)).fetchone()


def add_alert(
    conn: sqlite3.Connection,
    kind: str,
    *,
    project: str | None = None,
    sku: str | None = None,
    task_id: int | None = None,
    detail: str = "",
) -> bool:
    """同一 (kind, project, sku) 未解决时只记一条。"""
    row = conn.execute(
        "SELECT id FROM alerts WHERE kind=? AND project IS ? AND sku IS ? AND resolved_at IS NULL",
        (kind, project, sku),
    ).fetchone()
    if row:
        return False
    conn.execute(
        "INSERT INTO alerts(kind, project, sku, task_id, detail, created_at) VALUES(?,?,?,?,?,?)",
        (kind, project, sku, task_id, detail, now_iso()),
    )
    return True


def open_alerts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM alerts WHERE resolved_at IS NULL ORDER BY id DESC"
    ).fetchall()
