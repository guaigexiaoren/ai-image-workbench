"""测试辅助：临时配置与素材目录。"""
from __future__ import annotations

import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.config import Config  # noqa: E402
from app.roles import BOTTOM, SET, TOP  # noqa: E402
from app.util import make_solid_png  # noqa: E402


def make_cfg(base: Path, root: Path | None = None, **overrides) -> Config:
    run_dir = base / "run"
    cfg = Config(
        root=root or (base / "素材"),
        db_path=run_dir / "state.db",
        run_dir=run_dir,
        artifacts_dir=run_dir / "artifacts",
        cache_dir=run_dir / "cache" / "prepared",
        logs_dir=run_dir / "logs",
        base_url="http://127.0.0.1:8899/v1",
        fallback_base_url="http://127.0.0.1:8899/v1",
        image_model="gemini-3-pro-image",
        image_resolution="2K",
        llm_model="gemini-3-pro",
        generation_mode="one_shot",
        prompt_mode="template",
        qc_mode="manual",
        max_rounds=2,
        concurrency=1,
        scan_interval_seconds=60,
        settle_seconds=0,
        request_timeout_seconds=30,
        review_host="127.0.0.1",
        review_port=0,
        review_token="test-token",
        force_qc_fail=False,
        prompt_dir=PROJECT_ROOT / "config" / "prompts",
        web_dir=PROJECT_ROOT / "app" / "web",
        api_key="test-key",
    )
    for key, value in overrides.items():
        setattr(cfg, key, value)
    cfg.ensure_dirs()
    return cfg


def write_png(path: Path, width: int = 64, height: int = 64, rgb=(200, 200, 200)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(make_solid_png(width, height, rgb))


def build_role_tree(
    root: Path,
    task_type: str = TOP,
    sku: str = "货号1",
    model_count: int = 2,
    face_count: int = 4,
    whole: int = 2,
    details: int = 5,
) -> Path:
    """按新目录建一个任务组；返回项目目录。"""
    project = root / "项目A"
    for i in range(1, face_count + 1):
        write_png(project / "人脸图" / f"{i:02d}.png", 80, 80, (230, 200, 180))

    sku_dir = project / task_type / sku
    clothing = sku_dir / "衣服图"
    for i in range(1, whole + 1):
        write_png(clothing / "整体" / f"{i:02d}.png", 120, 160, (40, 80, 160))
    roles = ["领口", "袖口", "口袋", "拉链", "图案", "面料"]
    for i in range(details):
        role = roles[i % len(roles)]
        write_png(clothing / "细节" / role / f"{i:02d}.png", 120, 120, (50, 90, 170))
    for i in range(1, model_count + 1):
        write_png(sku_dir / "模特图" / f"{i:02d}.png", 64, 64, (170 + i * 10, 180, 180))
    return project


def build_set_tree(root: Path, sku: str = "货号1", model_count: int = 1, face_count: int = 4) -> Path:
    """套装任务组：衣服图/上装 + 衣服图/下装。"""
    project = root / "项目A"
    for i in range(1, face_count + 1):
        write_png(project / "人脸图" / f"{i:02d}.png", 80, 80, (230, 200, 180))
    sku_dir = project / SET / sku
    for part in (TOP, BOTTOM):
        base = sku_dir / "衣服图" / part
        for i in range(1, 3):
            write_png(base / "整体" / f"{i:02d}.png", 120, 160, (40, 80, 160))
        for role in ("领口", "袖口", "口袋"):
            write_png(base / "细节" / role / "01.png", 120, 120, (50, 90, 170))
    for i in range(1, model_count + 1):
        write_png(sku_dir / "模特图" / f"{i:02d}.png", 64, 64, (170 + i * 10, 180, 180))
    return project


def build_demo_tree(root: Path) -> None:
    build_role_tree(root)
