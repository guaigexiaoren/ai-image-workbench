#!/usr/bin/env python3
"""把 12.8 这种扁平项目 staging 成流水线布局。

源结构：
  <source>/{人脸图, <货号>/{模特图, 衣服图/{上装/{白底图,细节}, 下装/{白底图,细节}, 上身效果}}}

目标结构：
  <run>/staging/<project>/人脸图/
  <run>/staging/<project>/套装/<货号>/{模特图, 衣服图/{上装,下装}/...}
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.roles import DETAIL_ROLES
from app.util import is_ignored, list_images, natural_key

DEFAULT_SOURCE = Path("/Volumes/AI作图/内部项目/AI 项目/12.8/浪清待生成款式图")
DEFAULT_RUN = Path(__file__).resolve().parent.parent / "run" / "project_12.8"


ANGLE_PREFIX = (
    ("left30", "2_左30"),
    ("left45", "3_左45"),
    ("left60", "4_左60"),
    ("left90", "5_左90"),
    ("right30", "6_右30"),
    ("right45", "7_右45"),
    ("right60", "8_右60"),
    ("right90", "9_右90"),
)


def face_target_name(path: Path) -> str:
    stem = path.stem
    low = stem.lower()
    suffix = path.suffix.lower()
    for token, prefix in ANGLE_PREFIX:
        if token in low:
            return f"{prefix}_{stem}{suffix}"
    return f"1_正面_{stem}{suffix}"


def copy_image(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def discover_skus(source: Path) -> list[Path]:
    return sorted(
        [
            p for p in source.iterdir()
            if p.is_dir() and not is_ignored(p.name) and (p / "模特图").is_dir()
        ],
        key=lambda p: natural_key(p.name),
    )


def _part_has_refs(part_dir: Path) -> bool:
    if list_images(part_dir / "白底图"):
        return True
    detail = part_dir / "细节"
    if list_images(detail):
        return True
    return any(list_images(detail / role) for role in DETAIL_ROLES)


def detect_task_type(sku_dir: Path) -> str | None:
    base = sku_dir / "衣服图"
    has_top = _part_has_refs(base / "上装")
    has_bottom = _part_has_refs(base / "下装")
    if has_top and has_bottom:
        return "套装"
    if has_top:
        return "上装"
    if has_bottom:
        return "下装"
    return None


def stage_clothing(sku_dir: Path, dst: Path, task_type: str) -> dict:
    """dst 是货号的 衣服图/ 目录。

    主分支布局：
      上装/下装：衣服图/{整体,细节}
      套装：衣服图/{上装,下装}/{整体,细节}
    """
    counts = {"whole": 0, "detail": 0}
    parts = ("上装", "下装") if task_type == "套装" else (task_type,)
    for part in parts:
        src_part = sku_dir / "衣服图" / part
        dst_part = dst / part if task_type == "套装" else dst

        for path in list_images(src_part / "白底图"):
            copy_image(path, dst_part / "整体" / path.name)
            counts["whole"] += 1

        detail_root = src_part / "细节"
        if detail_root.is_dir():
            roles = sorted(
                (p for p in detail_root.iterdir() if p.is_dir() and not is_ignored(p.name)),
                key=lambda p: natural_key(p.name),
            )
            for role_dir in roles:
                if role_dir.name not in DETAIL_ROLES:
                    raise SystemExit(f"未知细节目录: {role_dir}")
                for path in list_images(role_dir):
                    copy_image(path, dst_part / "细节" / role_dir.name / path.name)
                    counts["detail"] += 1
            for path in list_images(detail_root):
                copy_image(path, dst_part / "细节" / path.name)
                counts["detail"] += 1

    # 上身效果：兼容 衣服图/上身效果 和 货号/上身效果；装到对应整体图目录
    effect_dir = sku_dir / "衣服图" / "上身效果"
    if not list_images(effect_dir):
        effect_dir = sku_dir / "上身效果"
    effect_dst = (dst / "上装" / "整体") if task_type == "套装" else (dst / "整体")
    for idx, path in enumerate(list_images(effect_dir), start=1):
        stem = path.stem
        for word in ("正面", "背面", "front", "back"):
            stem = stem.replace(word, "")
        stem = stem.strip("_- ") or "上身效果"
        name = f"上身效果_{idx}_{stem}{path.suffix.lower()}"
        copy_image(path, effect_dst / name)
        counts["whole"] += 1

    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description="把扁平项目 staging 成流水线布局")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN)
    parser.add_argument("--project-name", default=None)
    parser.add_argument("--skus", default="all", help="all 或逗号分隔的货号")
    parser.add_argument("--force", action="store_true", help="删除已有 staging 后重建")
    args = parser.parse_args()

    source = args.source.expanduser().resolve()
    run_dir = args.run.expanduser().resolve()
    project_name = args.project_name or source.name
    repo = Path(__file__).resolve().parent.parent
    run_root = (repo / "run").resolve()

    if not source.is_dir():
        raise SystemExit(f"源目录不存在: {source}")
    if not run_dir.is_relative_to(run_root):
        raise SystemExit(f"run 目录必须在 {run_root} 下: {run_dir}")
    if source.is_relative_to(run_dir) or run_dir.is_relative_to(source):
        raise SystemExit("源目录和 run 目录不能互相包含")

    faces = list_images(source / "人脸图")  # 无脸模式允许为空

    skus = discover_skus(source)
    if not skus:
        raise SystemExit(f"没有发现含 模特图/ 的货号: {source}")

    if args.skus.strip().lower() == "all":
        selected = skus
    else:
        wanted = {s.strip() for s in args.skus.split(",") if s.strip()}
        selected = [s for s in skus if s.name in wanted]
        missing = wanted - {s.name for s in selected}
        if missing:
            raise SystemExit(f"货号不存在: {sorted(missing)}")

    staging = run_dir / "staging"
    project = staging / project_name
    if staging.exists():
        if not args.force:
            raise SystemExit(
                f"staging 已存在: {staging}\n"
                "确认重来请加 --force，并同时清理 state.db / delivered / published / artifacts / cache"
            )
        shutil.rmtree(staging)
    project.mkdir(parents=True)

    for face in faces:
        copy_image(face, project / "人脸图" / face_target_name(face))

    total_models = 0
    for sku_dir in selected:
        sku = sku_dir.name
        task_type = detect_task_type(sku_dir)
        if task_type is None:
            raise SystemExit(f"{sku} 没有可用的 白底图/细节，无法判断上装/下装/套装")
        models = list_images(sku_dir / "模特图")
        if not models:
            raise SystemExit(f"{sku}/模特图 为空")
        sku_dst = project / task_type / sku
        for model in models:
            copy_image(model, sku_dst / "模特图" / model.name)
        counts = stage_clothing(sku_dir, sku_dst / "衣服图", task_type)
        total_models += len(models)
        print(
            f"  {sku}: type={task_type} models={len(models)} "
            f"whole={counts['whole']} detail={counts['detail']}"
        )
        if counts["whole"] < 1:
            raise SystemExit(f"{sku} 白底图/上身效果不足: {counts}")

    print(f"source:  {source}")
    print(f"project: {project}")
    print(f"skus:    {len(selected)}")
    print(f"faces:   {len(faces)}")
    print(f"tasks:   {total_models}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
