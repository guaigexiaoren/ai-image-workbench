"""任务生成后保存 AI 图、四格对比图，并按状态分目录。"""
from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path

from . import db
from .config import Config
from .review_sheet import build_sheet
from .util import atomic_write, now_iso

log = logging.getLogger(__name__)

SUCCESS_DIR = "成功对比图"
REVIEW_DIR = "人工审核"
PASS_LIKE = {"pass", "manual_pass", "DONE"}


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def sku_dir(task) -> Path:
    model_parent = Path(task["model_path"]).parent
    return model_parent.parent if model_parent.name == "模特图" else model_parent


def stem(task) -> str:
    return Path(task["model_path"]).stem


def _ai_root(task) -> Path:
    return sku_dir(task) / "AI成品"


def _success_dir(task) -> Path:
    return _ai_root(task) / SUCCESS_DIR


def _review_dir(task) -> Path:
    return _ai_root(task) / REVIEW_DIR


def _meta_dir(cfg: Config, task) -> Path:
    return Path(cfg.run_dir) / "delivered" / task["project"] / (task["task_type"] or "未分类") / task["sku"]


def _sidecar_path(cfg: Config, task) -> Path:
    base = _meta_dir(cfg, task) / f"{stem(task)}.json"
    if not base.exists():
        return base
    try:
        old = json.loads(base.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base
    if old.get("task_key") != task["task_key"]:
        return base.with_name(f"{base.stem}_{task['task_key'][:6]}.json")
    return base


def _target(directory: Path, name: str, ext: str, task, base_sidecar: Path) -> Path:
    target = directory / f"{name}{ext}"
    if not target.exists():
        return target
    try:
        old = json.loads(base_sidecar.read_text(encoding="utf-8"))
        old_key = old.get("task_key")
    except (OSError, ValueError):
        old_key = None
    if old_key in (None, task["task_key"]):
        return target
    return directory / f"{name}_{task['task_key'][:6]}{ext}"


def _overall(task) -> str:
    qc = _json(task["qc_json"], {})
    overall = task["qc_overall"] or qc.get("overall") or "uncertain"
    if task["status"] == "DONE" and overall not in ("pass", "manual_pass"):
        overall = "manual_pass"
    return overall


def _pass_like(task) -> bool:
    return task["status"] == "DONE" or _overall(task) in PASS_LIKE


def _nas_path(cfg: Config, task, local: Path) -> Path | None:
    if not cfg.nas_dir:
        return None
    try:
        rel = local.resolve().relative_to(Path(cfg.root).resolve())
    except ValueError:
        rel = Path(task["project"]) / (task["task_type"] or "未分类") / task["sku"] / local.name
    return Path(cfg.nas_dir) / rel


def _mirror(cfg: Config, conn, task, paths: list[Path]) -> list[str]:
    mirrored: list[str] = []
    for local in paths:
        target = _nas_path(cfg, task, local)
        if target is None:
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(local, target)
            mirrored.append(str(target))
        except OSError as exc:
            log.warning("写 NAS 失败 %s: %s", target, exc)
            if conn is not None:
                db.add_alert(
                    conn, "nas_down", project=task["project"], sku=task["sku"],
                    task_id=task["id"], detail=f"{target}: {exc}",
                )
    return mirrored


def _backup_dest(cfg: Config, task, path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = (
        Path(cfg.run_dir) / "backup" / "legacy_delivery" / stamp
        / task["project"] / (task["task_type"] or "未分类") / task["sku"]
    )
    return base / path.name


def _backup_remove(cfg: Config, task, path: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    try:
        backup = _backup_dest(cfg, task, path)
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        path.unlink()
    except OSError as exc:
        log.warning("清理旧文件失败 %s: %s", path, exc)
        return
    nas = _nas_path(cfg, task, path)
    if nas is not None:
        try:
            nas.unlink(missing_ok=True)
        except OSError:
            pass


def _can_remove(path: Path, base_meta: Path, task) -> bool:
    if not path.exists():
        return False
    if base_meta.exists():
        try:
            old_key = json.loads(base_meta.read_text(encoding="utf-8")).get("task_key")
        except (OSError, ValueError):
            old_key = None
        if old_key != task["task_key"] and not path.stem.endswith(f"_{task['task_key'][:6]}"):
            return False
    return True


def _cleanup_other(cfg: Config, task, keep_success: bool) -> None:
    name = stem(task)
    ext = Path(task["final_path"]).suffix
    key = task["task_key"][:6]
    base_meta = _meta_dir(cfg, task) / f"{name}.json"
    other = _review_dir(task) if keep_success else _success_dir(task)
    for path in (
        other / f"{name}_AI{ext}",
        other / f"{name}_AI_{key}{ext}",
        other / f"{name}_对比.jpg",
        other / f"{name}_对比_{key}.jpg",
    ):
        if _can_remove(path, base_meta, task):
            _backup_remove(cfg, task, path)


def _cleanup_legacy(cfg: Config, task) -> None:
    """备份并移除旧布局：AI成品 根目录的 _AI 和 人工审核/审核_*.png。"""
    name = stem(task)
    ext = Path(task["final_path"]).suffix
    root = _ai_root(task)
    review = _review_dir(task)
    base_meta = _meta_dir(cfg, task) / f"{name}.json"
    paths = list(root.glob(f"{name}_AI*{ext}"))
    paths += list(review.glob(f"审核_{name}_*.png"))
    if _pass_like(task):
        paths.append(review / f"{name}_AI{ext}")
        paths += list(review.glob(f"{name}_AI_{task['task_key'][:6]}{ext}"))
    for path in dict.fromkeys(paths):
        if _can_remove(path, base_meta, task):
            _backup_remove(cfg, task, path)


def save_generated_image(cfg: Config, conn, task, final_path: str | Path) -> dict:
    """生成成功立即保存 AI 图；QC 前先放人工审核目录。"""
    final = Path(final_path)
    if not final.exists():
        return {"task_id": task["id"], "skipped": "生成文件不存在"}
    review = _review_dir(task)
    review.mkdir(parents=True, exist_ok=True)
    base_meta = _meta_dir(cfg, task) / f"{stem(task)}.json"
    meta_path = _sidecar_path(cfg, task)
    target = _target(review, f"{stem(task)}_AI", final.suffix, task, base_meta)
    atomic_write(target, final.read_bytes())
    nas = _mirror(cfg, conn, task, [target])
    meta = {
        "task_id": task["id"],
        "task_key": task["task_key"],
        "project": task["project"],
        "sku": task["sku"],
        "task_type": task["task_type"],
        "status": task["status"],
        "qc_overall": task["qc_overall"],
        "stage": "generated",
        "model": task["model_path"],
        "final": str(final),
        "ai": str(target),
        "sheet": None,
        "created_at": now_iso(),
    }
    if nas:
        meta["nas"] = nas
    atomic_write(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    log.info("生成图已保存 task=%s ai=%s", task["id"], target)
    return {"task_id": task["id"], "ai": str(target), "nas": nas}


def deliver_task(
    cfg: Config,
    conn,
    task,
    *,
    force: bool = False,
    approved_by: str | None = None,
    dry_run: bool = False,
    clean_legacy: bool = False,
) -> dict:
    """按 QC 状态写成功对比图/人工审核，并补四格对比图。"""
    final = Path(task["final_path"]) if task["final_path"] else None
    if not final or not final.exists():
        return {"task_id": task["id"], "skipped": "final_path 不存在"}

    overall = _overall(task)
    pass_like = _pass_like(task)
    success = _success_dir(task)
    review = _review_dir(task)
    target_dir = success if pass_like else review
    base_meta = _meta_dir(cfg, task) / f"{stem(task)}.json"
    meta_path = _sidecar_path(cfg, task)
    name = stem(task)
    ext = final.suffix

    if dry_run:
        return {
            "task_id": task["id"],
            "ai": str(target_dir / f"{name}_AI{ext}"),
            "sheet": str(target_dir / f"{name}_对比.jpg"),
            "dry_run": True,
        }

    if not force and meta_path.exists():
        try:
            old = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = {}
        if old.get("stage") == "final" and old.get("task_key") == task["task_key"]:
            ai_ok = bool(old.get("ai") and Path(old["ai"]).exists())
            sheet_ok = bool(old.get("sheet") and Path(old["sheet"]).exists())
            if ai_ok and sheet_ok:
                return {"task_id": task["id"], "skipped": "已写入", "ai": old.get("ai"), "sheet": old.get("sheet")}

    success.mkdir(parents=True, exist_ok=True)
    review.mkdir(parents=True, exist_ok=True)
    if pass_like:
        from .pipeline import publish  # 避免循环导入
        ai_target = publish(cfg, task, qc_json=task["qc_json"], qc_overall=overall, approved_by=approved_by)
        if not ai_target or Path(ai_target).parent != success:
            ai_target = _target(success, f"{name}_AI", ext, task, base_meta)
            atomic_write(ai_target, final.read_bytes())
        success.mkdir(parents=True, exist_ok=True)
        sheet_target = _target(success, f"{name}_对比", ".jpg", task, base_meta)
        build_sheet(task, sheet_target)
        _cleanup_other(cfg, task, keep_success=True)
    else:
        review.mkdir(parents=True, exist_ok=True)
        ai_target = _target(review, f"{name}_AI", ext, task, base_meta)
        atomic_write(ai_target, final.read_bytes())
        sheet_target = _target(review, f"{name}_对比", ".jpg", task, base_meta)
        build_sheet(task, sheet_target)
        _cleanup_other(cfg, task, keep_success=False)

    if clean_legacy:
        _cleanup_legacy(cfg, task)

    if pass_like and conn is not None and task["status"] == "DONE":
        if task["published_path"] != str(ai_target):
            conn.execute("UPDATE tasks SET published_path=? WHERE id=?", (str(ai_target), task["id"]))

    written = [Path(ai_target), sheet_target]
    nas = _mirror(cfg, conn, task, written)
    meta = {
        "task_id": task["id"],
        "task_key": task["task_key"],
        "project": task["project"],
        "sku": task["sku"],
        "task_type": task["task_type"],
        "status": task["status"],
        "qc_overall": overall,
        "stage": "final",
        "model": task["model_path"],
        "final": str(final),
        "ai": str(ai_target),
        "sheet": str(sheet_target),
        "approved_by": approved_by,
        "created_at": now_iso(),
    }
    if nas:
        meta["nas"] = nas
    atomic_write(meta_path, json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8"))
    log.info("已写入对比产物 task=%s ai=%s sheet=%s", task["id"], ai_target, sheet_target)
    return {"task_id": task["id"], "ai": str(ai_target), "sheet": str(sheet_target), "nas": nas}


def deliver_tasks(
    cfg: Config,
    conn,
    *,
    projects: list[str] | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    sql = "SELECT * FROM tasks WHERE final_path IS NOT NULL"
    params: list[str] = []
    if projects:
        sql += " AND project IN (%s)" % ",".join("?" for _ in projects)
        params.extend(projects)
    sql += " ORDER BY id"
    rows = conn.execute(sql, params).fetchall()
    summary = {"total": len(rows), "written": 0, "skipped": 0, "failed": 0, "missing": 0}
    for task in rows:
        if not Path(task["final_path"]).exists():
            summary["missing"] += 1
            continue
        try:
            result = deliver_task(
                cfg, conn, task, force=force, dry_run=dry_run, clean_legacy=not dry_run,
            )
        except Exception as exc:  # noqa: BLE001
            log.exception("写入对比产物失败 task=%s", task["id"])
            summary["failed"] += 1
            if conn is not None:
                db.add_alert(
                    conn, "deliver_failed", project=task["project"], sku=task["sku"],
                    task_id=task["id"], detail=str(exc)[:500],
                )
            continue
        if result.get("error"):
            summary["failed"] += 1
        elif result.get("skipped"):
            summary["skipped"] += 1
        else:
            summary["written"] += 1
        print(json.dumps(result, ensure_ascii=False))
    return summary
