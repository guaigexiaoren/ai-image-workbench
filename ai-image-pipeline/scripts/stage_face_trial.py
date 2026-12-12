#!/usr/bin/env python3
"""为 12.7 九张人脸试换生成流水线兼容的临时素材树。

源目录是扁平的 浪青/<货号>/{模特图,衣服图}，扫描器需要
root/<项目>/套装/<货号>/{模特图,衣服图/{上装,下装}/...}。
本脚本给每张候选人脸建一个只放 1 张脸的项目，并把衣服图从
白底图/细节 映射成 整体/细节，方便复用现有流水线。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_SOURCE = Path("/Volumes/AI作图/内部项目/AI 项目/12.7/浪青")
DEFAULT_RUN = Path(__file__).resolve().parent.parent / "run" / "trial_12.7"
ALL_SKUS = ("DA244q43273p", "DA264q040756p")


def images(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(
        p for p in directory.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def build_clothing_template(sku_dir: Path, out_dir: Path) -> None:
    """白底图 -> 整体，细节/<角色> -> 细节/<角色>，上身效果 -> 上装/整体。"""
    for part in ("上装", "下装"):
        src_part = sku_dir / "衣服图" / part
        dst_part = out_dir / part
        for path in images(src_part / "白底图"):
            copy_file(path, dst_part / "整体" / path.name)
        detail_root = src_part / "细节"
        if detail_root.is_dir():
            for role_dir in sorted(p for p in detail_root.iterdir() if p.is_dir()):
                for path in images(role_dir):
                    copy_file(path, dst_part / "细节" / role_dir.name / path.name)

    # 只放上装/整体，并去掉“正面/背面”，让它进入 extra_overall 的“上身效果”分支。
    effect = sku_dir / "衣服图" / "上身效果" / "1_正面_裁头.jpg"
    if effect.is_file():
        copy_file(effect, out_dir / "上装" / "整体" / "上身效果_裁头.jpg")


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 12.7 人脸试换的临时素材树")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help="源目录（含 人脸图/ 和两个货号目录）")
    parser.add_argument("--run", type=Path, default=DEFAULT_RUN,
                        help="试用运行目录；staging/ 和 templates/ 会建在这里")
    parser.add_argument("--skus", default=",".join(ALL_SKUS),
                        help="要 staging 的货号，逗号分隔")
    parser.add_argument("--da244-model", default="7", help="DA244 用的模特图编号")
    parser.add_argument("--da264-model", default="5", help="DA264 用的模特图编号")
    args = parser.parse_args()

    source = args.source.expanduser().resolve()
    run_dir = args.run.expanduser().resolve()
    repo = Path(__file__).resolve().parent.parent
    run_root = (repo / "run").resolve()

    if not run_dir.is_relative_to(run_root):
        raise SystemExit(f"run 目录必须在 {run_root} 下: {run_dir}")
    if source.is_relative_to(run_dir) or run_dir.is_relative_to(source):
        raise SystemExit("源目录和 run 目录不能互相包含")

    faces = images(source / "人脸图")
    if len(faces) != 9:
        raise SystemExit(f"预期 9 张人脸，实际 {len(faces)}: {source / '人脸图'}")

    all_models = {"DA244q43273p": args.da244_model, "DA264q040756p": args.da264_model}
    wanted = [s.strip() for s in args.skus.split(",") if s.strip()]
    unknown = [s for s in wanted if s not in all_models]
    if unknown:
        raise SystemExit(f"未知货号: {unknown}，可选: {list(all_models)}")
    models = {sku: all_models[sku] for sku in wanted}
    for sku, model in models.items():
        model_path = source / sku / "模特图" / f"{model}.jpg"
        if not model_path.is_file():
            raise SystemExit(f"底图不存在: {model_path}")

    staging = run_dir / "staging"
    templates = run_dir / "templates"
    for path in (staging, templates):
        if path.exists():
            shutil.rmtree(path)
    staging.mkdir(parents=True)
    templates.mkdir(parents=True)

    # 每个货号的衣服模板只做一次，避免 9 个项目重复读 NAS。
    for sku in models:
        build_clothing_template(source / sku, templates / sku / "衣服图")

    created: list[str] = []
    for face in faces:
        stem = face.stem
        project = staging / f"浪青_外拍_{stem}"
        copy_file(face, project / "人脸图" / f"正面_{stem}.jpg")
        for sku, model in models.items():
            sku_dst = project / "套装" / sku
            copy_file(
                source / sku / "模特图" / f"{model}.jpg",
                sku_dst / "模特图" / f"{model}__{stem}.jpg",
            )
            shutil.copytree(templates / sku / "衣服图", sku_dst / "衣服图")
        created.append(project.name)

    print(f"staging:   {staging}")
    print(f"templates: {templates}")
    print(f"projects:  {len(created)}")
    print(f"tasks:     {len(created) * len(models)}")
    for name in created:
        print(f"  - {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
