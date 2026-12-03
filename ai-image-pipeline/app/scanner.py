"""扫描 上装/下装/套装/货号 的任务组，数量达标才建任务。"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from . import db
from .config import Config
from .models import make_task_key
from .roles import (
    CLOTHING_DIR, FACE_DIR, ITEM, MODEL_DIR, PAUSE_FILE, TASK_TYPES,
    check_counts, counts, model_images, scan_roles, sort_roles,
)
from .util import is_ignored, list_images, natural_key

log = logging.getLogger(__name__)


def select_faces(face_dir: Path) -> list[Path]:
    """项目级人脸：真实照片在前，AI 补充角度（AI角度/ 子目录）在后。"""
    faces = list_images(face_dir)
    ai_dir = face_dir / "AI角度"
    if ai_dir.is_dir():
        faces.extend(list_images(ai_dir))
    return faces


def _alert(conn, kind: str, project: str, sku: str | None, detail: str, summary: dict) -> None:
    if db.add_alert(conn, kind, project=project, sku=sku, detail=detail):
        summary["alerts"] += 1


def _ingest_sku(
    cfg: Config,
    conn,
    summary: dict,
    now: float,
    project: str,
    sku_dir: Path,
    task_type: str,
    faces: list[Path],
    face_hashes: list[str],
) -> None:
    """检查一个货号并按模特图逐张建任务。"""
    sku = sku_dir.name

    if (sku_dir / PAUSE_FILE).exists():
        summary["skipped"] += 1
        return

    models = model_images(sku_dir)
    if not models:
        _alert(conn, "model_missing", project, sku, f"{sku_dir}/{MODEL_DIR}/ 没有图片", summary)
        return

    roles, unknown = scan_roles(sku_dir, task_type)
    if unknown:
        _alert(
            conn, "unknown_role", project, sku,
            "、".join(unknown),
            summary,
        )

    c = counts(roles)
    errors = check_counts(
        cfg, roles, len(models), len(faces), clothing_only=cfg.clothing_only
    )
    if errors:
        for err in errors:
            _alert(
                conn, err, project, sku,
                f"整体={c['whole']} 细节={c['detail']} 合计={c['total']} "
                f"模特={len(models)} 人脸={len(faces)}",
                summary,
            )
        return

    inputs = [Path(r.path) for r in roles] + models + faces
    if any(now - p.stat().st_mtime < cfg.settle_seconds for p in inputs):
        summary["skipped"] += 1
        return

    for role in roles:
        role.sha256 = db.get_or_create_hash(conn, role.path, "clothing")
    model_hashes = {str(p): db.get_or_create_hash(conn, p, "model") for p in models}
    ordered = sort_roles(roles)
    clothing_paths = [r.path for r in ordered]
    clothing_hashes = [r.sha256 for r in ordered]
    clothing_roles = [r.as_dict() for r in ordered]

    summary["skus"] += 1
    for model in models:
        model_hash = model_hashes[str(model)]
        task_key = make_task_key(
            project, sku, task_type, face_hashes, model_hash,
            clothing_roles,
            generation_mode=cfg.generation_mode,
            prompt_version=cfg.prompt_version,
        )
        exists = conn.execute(
            "SELECT 1 FROM tasks WHERE task_key=?", (task_key,)
        ).fetchone()
        if exists:
            summary["skipped"] += 1
            continue
        db.insert_task(
            conn,
            task_key=task_key,
            project=project,
            sku=sku,
            model_path=str(model),
            model_hash=model_hash,
            face_path=str(faces[0]) if faces else None,
            face_hash=face_hashes[0] if face_hashes else None,
            face_paths=[str(p) for p in faces],
            face_hashes=face_hashes,
            clothing_paths=clothing_paths,
            clothing_hashes=clothing_hashes,
            task_type=task_type,
            clothing_roles=clothing_roles,
            generation_mode=cfg.generation_mode,
            prompt_version=cfg.prompt_version,
        )
        summary["created"] += 1
        log.info(
            "新任务 %s/%s/%s/%s key=%s",
            project, task_type, sku, model.name, task_key,
        )


def _scan_flat(cfg: Config, conn, summary: dict, now: float) -> None:
    """扫描 运营/日期/货号/衣服图|模特图，无需人脸图。"""
    root = Path(cfg.root)
    product_dirs: set[Path] = set()
    for clothing_dir in root.rglob(CLOTHING_DIR):
        if not clothing_dir.is_dir():
            continue
        product_dir = clothing_dir.parent
        try:
            rel_parts = product_dir.relative_to(root).parts
        except ValueError:
            continue
        if any(is_ignored(part) for part in rel_parts):
            continue
        product_dirs.add(product_dir)

    projects = {
        p.relative_to(root).parts[0]
        for p in product_dirs
        if p.relative_to(root).parts
    }
    summary["projects"] = len(projects)

    for sku_dir in sorted(product_dirs, key=lambda p: natural_key(str(p))):
        rel_parts = sku_dir.relative_to(root).parts
        project = rel_parts[0] if rel_parts else "未分类"
        _ingest_sku(
            cfg, conn, summary, now, project, sku_dir, ITEM, [], []
        )


def scan_once(cfg: Config, conn) -> dict:
    root = Path(cfg.root)
    summary = {"projects": 0, "skus": 0, "created": 0, "skipped": 0, "alerts": 0}

    if not root.is_dir():
        _alert(conn, "nas_down", "", None, f"根目录不可访问: {root}", summary)
        conn.commit()
        return summary

    now = time.time()

    if cfg.layout == "flat":
        _scan_flat(cfg, conn, summary, now)
        conn.commit()
        if summary["created"]:
            log.info("扫描完成: %s", summary)
        return summary

    for project_dir in sorted(root.iterdir(), key=lambda p: natural_key(p.name)):
        if not project_dir.is_dir() or is_ignored(project_dir.name):
            continue
        summary["projects"] += 1
        project = project_dir.name

        faces = select_faces(project_dir / FACE_DIR)
        if not faces:
            _alert(conn, "face_missing", project, None, f"{project}/{FACE_DIR}/ 没有图片", summary)
            continue
        if len(faces) < cfg.min_face_images:
            _alert(
                conn, "face_too_few", project, None,
                f"{project}/{FACE_DIR}/ 只有 {len(faces)} 张，建议至少 {cfg.min_face_images} 张不同角度",
                summary,
            )
            continue
        face_hashes = [db.get_or_create_hash(conn, p, "face") for p in faces]

        # 旧平铺结构：项目下直接是货号，没有 上装/下装/套装
        child_dirs = {p.name for p in project_dir.iterdir() if p.is_dir() and not is_ignored(p.name)}
        if child_dirs - {FACE_DIR, *TASK_TYPES}:
            _alert(
                conn, "layout_legacy", project, None,
                "项目下存在旧结构目录；请改成 上装/下装/套装/货号/衣服图+模特图",
                summary,
            )

        for task_type in TASK_TYPES:
            type_dir = project_dir / task_type
            if not type_dir.is_dir():
                continue
            for sku_dir in sorted(type_dir.iterdir(), key=lambda p: natural_key(p.name)):
                if not sku_dir.is_dir() or is_ignored(sku_dir.name):
                    continue
                _ingest_sku(
                    cfg, conn, summary, now, project, sku_dir,
                    task_type, faces, face_hashes,
                )

    conn.commit()
    if summary["created"]:
        log.info("扫描完成: %s", summary)
    return summary
