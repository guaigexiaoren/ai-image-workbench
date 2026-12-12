"""配置加载。密钥只从环境变量 API88_KEY 读取，不写进 config.json。"""
from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.json"


@dataclass
class Config:
    root: Path
    db_path: Path
    run_dir: Path
    artifacts_dir: Path
    cache_dir: Path
    logs_dir: Path
    base_url: str
    fallback_base_url: str
    image_model: str
    image_resolution: str
    llm_model: str
    generation_mode: str
    prompt_mode: str
    qc_mode: str
    max_rounds: int
    concurrency: int
    scan_interval_seconds: int
    settle_seconds: int
    request_timeout_seconds: int
    review_host: str
    review_port: int
    review_token: str
    force_qc_fail: bool
    prompt_dir: Path
    web_dir: Path
    api_key: str
    no_face: bool = False
    auto_publish: bool = False
    prompt_version: str = "one_shot_v1"
    watermark_model: str = "gemini-nano-banana-2.1"
    daily_paid_call_limit: int = 0
    max_one_shot_refs: int = 14
    max_writer_refs: int = 9
    max_qc_detail_images: int = 4
    max_qc_face_images: int = 4
    min_model_images: int = 1
    min_whole_images: int = 1
    min_detail_images: int = 4
    min_clothing_images: int = 7
    min_face_images: int = 4
    ps_max_upload_mb: int = 25
    nas_dir: str = ""

    def ensure_dirs(self) -> None:
        for d in (self.run_dir, self.artifacts_dir, self.cache_dir, self.logs_dir):
            d.mkdir(parents=True, exist_ok=True)


def _load_or_create_token(run_dir: Path) -> str:
    path = run_dir / "review_token.txt"
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(18)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


def load_config(path: str | os.PathLike | None = None) -> Config:
    cfg_path = Path(path or os.environ.get("AI_IMAGE_CONFIG") or DEFAULT_CONFIG_PATH)
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    root_raw = str(raw.get("root", "")).strip()
    if not root_raw:
        raise ValueError(f"配置 {cfg_path} 的 root 不能为空")

    run_raw = str(raw.get("run_dir", "") or os.environ.get("AI_IMAGE_RUN_DIR", "")).strip()
    run_dir = Path(run_raw).expanduser() if run_raw else PROJECT_ROOT / "run"
    if not run_dir.is_absolute():
        run_dir = PROJECT_ROOT / run_dir
    run_dir.mkdir(parents=True, exist_ok=True)

    review = raw.get("review", {})
    token = str(review.get("token", "")).strip() or _load_or_create_token(run_dir)

    cfg = Config(
        root=Path(root_raw).expanduser(),
        db_path=run_dir / "state.db",
        run_dir=run_dir,
        artifacts_dir=run_dir / "artifacts",
        cache_dir=run_dir / "cache" / "prepared",
        logs_dir=run_dir / "logs",
        base_url=str(raw.get("base_url", "https://api.88api.net/v1")).rstrip("/"),
        fallback_base_url=str(raw.get("fallback_base_url", "https://api.88api.net/v1")).rstrip("/"),
        image_model=str(raw.get("image_model", "gemini-3-pro-image")),
        image_resolution=str(raw.get("image_resolution", "2K")).upper(),
        llm_model=str(raw.get("llm_model", "gemini-3-pro")),
        generation_mode=str(raw.get("generation_mode", "one_shot")),
        prompt_mode=str(raw.get("prompt_mode", "ai")),
        qc_mode=str(raw.get("qc_mode", "ai")),
        max_rounds=int(raw.get("max_rounds", 2)),
        concurrency=max(1, int(raw.get("concurrency", 2))),
        scan_interval_seconds=max(5, int(raw.get("scan_interval_seconds", 60))),
        settle_seconds=max(0, int(raw.get("settle_seconds", 10))),
        request_timeout_seconds=max(30, int(raw.get("request_timeout_seconds", 600))),
        review_host=str(review.get("host", "0.0.0.0")),
        review_port=int(review.get("port", 8788)),
        review_token=token,
        force_qc_fail=bool(raw.get("test_mode", {}).get("force_qc_fail", False)),
        prompt_dir=PROJECT_ROOT / "config" / "prompts",
        web_dir=PROJECT_ROOT / "app" / "web",
        api_key=os.environ.get("API88_KEY", "").strip(),
        no_face=bool(raw.get("no_face", False)),
        auto_publish=bool(raw.get("auto_publish", False)),
        prompt_version=str(raw.get("prompt_version", "one_shot_v1")),
        watermark_model=(
            str(raw.get("watermark_model", "gemini-nano-banana-2.1")).strip()
            or "gemini-nano-banana-2.1"
        ),
        daily_paid_call_limit=max(0, int(raw.get("daily_paid_call_limit", 0))),
        max_one_shot_refs=max(1, int(raw.get("max_one_shot_refs", 14))),
        max_writer_refs=max(1, int(raw.get("max_writer_refs", 9))),
        max_qc_detail_images=max(1, int(raw.get("max_qc_detail_images", 4))),
        max_qc_face_images=max(1, int(raw.get("max_qc_face_images", 4))),
        min_model_images=max(0, int(raw.get("min_model_images", 1))),
        min_whole_images=max(0, int(raw.get("min_whole_images", 1))),
        min_detail_images=max(0, int(raw.get("min_detail_images", 4))),
        min_clothing_images=max(0, int(raw.get("min_clothing_images", 7))),
        min_face_images=max(0, int(raw.get("min_face_images", 4))),
        ps_max_upload_mb=max(1, int(raw.get("ps_max_upload_mb", 25))),
        nas_dir=str(raw.get("nas_dir", "")).strip(),
    )
    cfg.ensure_dirs()
    return cfg
