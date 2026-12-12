#!/usr/bin/env python3
"""给现有 staging 项目补全指定货号的全部模特图（不覆盖已存在的文件）。

每个项目的人脸名从项目名 `浪青_外拍_<face>` 取；补进来的模特图命名为
`<模特图编号>__<face>.jpg`，与已有试选底图的命名规则一致。
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
DEFAULT_SOURCE = Path("/Volumes/AI作图/内部项目/AI 项目/12.7/浪青")


def main() -> int:
    parser = argparse.ArgumentParser(description="补全 staging 的全部模特图")
    parser.add_argument("--run", type=Path, required=True,
                        help="运行目录，例如 run/trial_12.7")
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--sku", required=True,
                        choices=["DA244q43273p", "DA264q040756p"])
    args = parser.parse_args()

    run_dir = args.run.expanduser().resolve()
    source = args.source.expanduser().resolve()
    staging = run_dir / "staging"
    models_src = source / args.sku / "模特图"
    if not staging.is_dir():
        raise SystemExit(f"staging 不存在: {staging}")
    if not models_src.is_dir():
        raise SystemExit(f"模特图目录不存在: {models_src}")

    source_models = sorted(
        p for p in models_src.iterdir()
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    )
    added = skipped = 0
    for project in sorted(p for p in staging.iterdir() if p.is_dir()):
        if not project.name.startswith("浪青_外拍_"):
            continue
        face = project.name[len("浪青_外拍_"):]
        models_dir = project / "套装" / args.sku / "模特图"
        if not models_dir.is_dir():
            continue
        for src in source_models:
            dst = models_dir / f"{src.stem}__{face}.jpg"
            if dst.exists():
                skipped += 1
                continue
            shutil.copy2(src, dst)
            added += 1

    print(f"run={run_dir}")
    print(f"sku={args.sku} 模特图 {len(source_models)} 张")
    print(f"added={added} skipped={skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
