"""任务状态机与任务唯一键。"""
from __future__ import annotations

import hashlib
import sqlite3
from datetime import datetime, timedelta, timezone

from .util import now_iso

PENDING = "PENDING"
PROMPT_RUNNING = "PROMPT_RUNNING"
GENERATE_RUNNING = "GENERATE_RUNNING"
QC_RUNNING = "QC_RUNNING"
NEEDS_REVIEW = "NEEDS_REVIEW"
UNKNOWN_BILLING = "UNKNOWN_BILLING"
REDO_QUEUED = "REDO_QUEUED"
DONE = "DONE"
ABANDONED = "ABANDONED"

STATUSES = [
    PENDING, PROMPT_RUNNING, GENERATE_RUNNING, QC_RUNNING,
    NEEDS_REVIEW, UNKNOWN_BILLING, REDO_QUEUED, DONE, ABANDONED,
]

RUNNING_STATUSES = [PROMPT_RUNNING, GENERATE_RUNNING, QC_RUNNING]

ALLOWED: dict[str, set[str]] = {
    PENDING: {PROMPT_RUNNING, NEEDS_REVIEW},
    PROMPT_RUNNING: {GENERATE_RUNNING, PROMPT_RUNNING, NEEDS_REVIEW, UNKNOWN_BILLING},
    GENERATE_RUNNING: {QC_RUNNING, GENERATE_RUNNING, NEEDS_REVIEW, UNKNOWN_BILLING},
    QC_RUNNING: {DONE, GENERATE_RUNNING, QC_RUNNING, NEEDS_REVIEW, UNKNOWN_BILLING},
    NEEDS_REVIEW: {DONE, REDO_QUEUED, ABANDONED},
    UNKNOWN_BILLING: {REDO_QUEUED, ABANDONED},
    REDO_QUEUED: {PROMPT_RUNNING, GENERATE_RUNNING},
    DONE: set(),
    ABANDONED: set(),
}

STAGE_TO_RUNNING = {
    "prompt": PROMPT_RUNNING,
    "generate": GENERATE_RUNNING,
    "qc": QC_RUNNING,
}


def can_transition(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED.get(from_status, set())


def make_task_key(
    project: str,
    sku: str,
    task_type: str,
    face_hashes: list[str] | str | None,
    model_hash: str,
    clothing_roles: list[dict] | list[str],
    generation_mode: str = "one_shot",
    prompt_version: str = "one_shot_v1",
) -> str:
    """只含输入内容+角色结构。同一输入组合永远得到同一个 key，避免重复计费。"""
    if isinstance(face_hashes, str):
        face_hashes = [face_hashes]
    entries: list[tuple[str, str, str, str]] = []
    for role in clothing_roles:
        if isinstance(role, str):
            entries.append(("", "", "", role))
        else:
            entries.append((
                str(role.get("part", "")),
                str(role.get("group", "")),
                str(role.get("role", "")),
                str(role.get("sha256") or role.get("hash") or ""),
            ))
    h = hashlib.sha256()
    parts = [
        "v3", generation_mode, prompt_version, project, sku, task_type,
        *sorted(face_hashes or []), model_hash,
    ]
    for part, group, role, digest in sorted(entries):
        parts.append(f"{part}|{group}|{role}|{digest}")
    for part in parts:
        h.update(part.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:32]


def backoff_iso(attempt: int, base_seconds: int = 30) -> str:
    seconds = min(base_seconds * (2 ** max(0, attempt)), 3600)
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def transition(
    conn: sqlite3.Connection,
    task_id: int,
    from_status: str,
    to_status: str,
    expected_version: int,
    **fields,
) -> bool:
    """乐观锁状态迁移。返回 True 表示成功。"""
    if not can_transition(from_status, to_status):
        raise ValueError(f"非法状态迁移: {from_status} -> {to_status}")

    extra = {k: v for k, v in fields.items() if k not in ("status", "updated_at", "version")}
    extra["status"] = to_status
    columns = list(extra.keys())
    assignments = ", ".join(f"{col}=?" for col in columns)
    sql = (
        f"UPDATE tasks SET {assignments}, version=version+1, updated_at=? "
        "WHERE id=? AND status=? AND version=?"
    )
    params = [extra[col] for col in columns] + [now_iso(), task_id, from_status, expected_version]
    cur = conn.execute(sql, params)
    return cur.rowcount == 1
