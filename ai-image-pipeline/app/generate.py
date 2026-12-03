"""一次生成：换脸 + 换衣 + 保留背景，一次图片调用。"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import api88
from .config import Config
from .oneshot import task_faces
from .prompts import build_chat_body
from .util import atomic_write, best_aspect_ratio

log = logging.getLogger(__name__)


def _save_image(cfg: Config, task, name: str, result: api88.ApiResult) -> Path | None:
    if not result.image:
        return None
    ext = result.ext or "png"
    path = Path(cfg.artifacts_dir) / str(task["id"]) / f"{name}_a{task['attempt']}.{ext}"
    atomic_write(path, result.image)
    return path


def _fail(error: str) -> tuple[bool, api88.ApiResult, None]:
    return False, api88.ApiResult(state="failed_known", error=error), None


def run_generate(conn, cfg: Config, task) -> tuple[bool, api88.ApiResult, Path | None]:
    prompts = json.loads(task["prompt_json"] or "{}")
    skip_face = bool(prompts.get("skip_face"))
    if not skip_face and not task_faces(task):
        return _fail("未配置人脸图")
    prompt = str(prompts.get("one_shot_prompt") or "").strip()
    plan = prompts.get("reference_plan") or []
    if not prompt or not plan:
        return _fail("缺少一次生成提示词或参考图计划")

    paths = [str(item.get("path") or "") for item in plan]
    if any(not p for p in paths):
        return _fail("参考图计划含空路径")
    if len(paths) > cfg.max_one_shot_refs:
        return _fail(f"参考图 {len(paths)} 张，超过上限 {cfg.max_one_shot_refs}")

    face_items = [x for x in plan if x.get("kind") == "face"]
    if skip_face:
        if face_items:
            return _fail("无脸模式不应包含人脸参考")
    elif len(face_items) != 1:
        return _fail("参考图计划必须且只能有 1 张生成人脸")
    if plan[0].get("kind") != "model":
        return _fail("参考图计划第 1 张必须是模特底图")
    missing = [p for p in paths if not Path(p).exists()]
    if missing:
        return _fail(f"参考图不存在: {missing[0]}")

    body = build_chat_body(
        cfg, cfg.image_model, prompt, paths,
        image_resolution=cfg.image_resolution,
        aspect_ratio=best_aspect_ratio(task["model_path"]),
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="generate", attempt=task["attempt"],
        model=cfg.image_model, body=body, expect="image",
    )
    if result.state != "succeeded":
        return False, result, None
    path = _save_image(cfg, task, "final", result)
    if path is None:
        return _fail("生成成功但未解析到图片")
    return True, result, path
