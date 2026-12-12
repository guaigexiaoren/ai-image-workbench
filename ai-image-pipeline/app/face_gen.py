"""人脸前置生成/换脸的共用函数。

试点阶段由 scripts/pilot_face_generate.py 调用；通过后再接入主流水线。
所有付费调用都走 app.api88.paid_chat，账本/每日上限与现有逻辑一致。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import api88
from .config import Config
from .prompts import build_chat_body, read_prompt_file
from .qc import aggregate, apply_hard_checks, build_qc_text, parse_qc_json
from .util import atomic_write, best_aspect_ratio

_FACE_NAME_RE = re.compile(r"^(\d+)_(正面|左\d+|右\d+)_")


def face_angle(path: str | Path) -> str:
    match = _FACE_NAME_RE.match(Path(path).name)
    return match.group(2) if match else ""


def _normalize_angle(text: str) -> str:
    """把 左侧30/右侧45/正面 归一成文件夹标签 左30/右45/正面。"""
    text = str(text or "").strip()
    match = re.search(r"(左|右)(?:侧)?(\d+)", text)
    if match:
        return f"{match.group(1)}{match.group(2)}"
    if "正面" in text or "正对" in text:
        return "正面"
    return ""


def pick_face_inputs(
    faces: list[str],
    selected: str | None,
    described_angle: str = "",
    max_inputs: int = 4,
) -> list[str]:
    """角度锚点 + 选中脸 + 正面 + 同侧相邻角度；去重后最多 max_inputs 张。

    角度以视觉模型对模特图的描述为准（described_angle），因为文件夹文件名的
    左右命名和 VLM 的左右判断可能相反；选中文件只作为身份锚。
    """
    faces = [str(p) for p in faces if p]
    if not faces:
        return []
    selected = str(selected) if selected else faces[0]
    by_label: dict[str, str] = {}
    for path in faces:
        label = face_angle(path)
        if label and label not in by_label:
            by_label[label] = path

    order: list[str] = []

    def add(path: str | None) -> None:
        if path and path not in order:
            order.append(path)

    anchor_label = _normalize_angle(described_angle)
    add(by_label.get(anchor_label))
    add(selected)
    add(by_label.get("正面"))
    match = re.match(r"(左|右)(\d+)", anchor_label)
    if match:
        side = match.group(1)
        for deg in (30, 45, 60, 90):
            add(by_label.get(f"{side}{deg}"))
    else:
        for cand in ("左45", "右45", "左30", "右30"):
            add(by_label.get(cand))
    for path in faces:
        add(path)
    return order[:max_inputs]


def _description_text(desc: dict) -> str:
    return json.dumps(desc or {}, ensure_ascii=False, indent=2)


def describe_face(conn, cfg: Config, task) -> tuple[dict | None, api88.ApiResult]:
    prompt = read_prompt_file(cfg, "pilot/face_describe.md")
    text = f"[TASK:FACE_DESCRIBE]\n{prompt}"
    body = build_chat_body(cfg, cfg.llm_model, text, [task["model_path"]])
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="pilot_face_describe", attempt=0,
        model=cfg.llm_model, body=body, expect="text",
    )
    if result.state != "succeeded":
        return None, result
    return api88.extract_json(result.text or ""), result


def generate_synthetic_face(
    conn, cfg: Config, task, desc: dict, input_faces: list[str],
    out_path: str | Path, attempt: int = 0,
) -> tuple[Path | None, api88.ApiResult]:
    prompt = read_prompt_file(cfg, "pilot/face_generate.md")
    text = f"[TASK:FACE_GENERATE]\n{prompt}\n{_description_text(desc)}"
    body = build_chat_body(
        cfg, cfg.image_model, text, input_faces,
        image_resolution=cfg.image_resolution, aspect_ratio="3:4",
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="pilot_face_generate", attempt=attempt,
        model=cfg.image_model, body=body, expect="image",
    )
    if result.state != "succeeded" or not result.image:
        return None, result
    out = Path(out_path)
    atomic_write(out, result.image)
    return out, result


def qc_synthetic_face(
    conn, cfg: Config, task, synth_path: str | Path,
    reference_faces: list[str], desc: dict, attempt: int = 0,
) -> tuple[dict | None, api88.ApiResult]:
    prompt = read_prompt_file(cfg, "pilot/face_qc.md")
    text = f"[TASK:FACE_GENERATE_QC]\n{prompt}\n{_description_text(desc)}"
    body = build_chat_body(
        cfg, cfg.llm_model, text, [str(synth_path), *reference_faces],
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="pilot_face_generate_qc", attempt=attempt,
        model=cfg.llm_model, body=body, expect="text",
    )
    if result.state != "succeeded":
        return None, result
    return api88.extract_json(result.text or ""), result


def swap_face_onto_model(
    conn, cfg: Config, task, synth_path: str | Path,
    out_path: str | Path, attempt: int = 0,
) -> tuple[Path | None, api88.ApiResult]:
    prompt = read_prompt_file(cfg, "pilot/face_swap.md")
    text = f"[TASK:FACE_SWAP]\n{prompt}"
    body = build_chat_body(
        cfg, cfg.image_model, text, [task["model_path"], str(synth_path)],
        image_resolution=cfg.image_resolution,
        aspect_ratio=best_aspect_ratio(task["model_path"]),
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="pilot_face_swap", attempt=attempt,
        model=cfg.image_model, body=body, expect="image",
    )
    if result.state != "succeeded" or not result.image:
        return None, result
    out = Path(out_path)
    atomic_write(out, result.image)
    return out, result


def qc_swapped_base(
    conn, cfg: Config, task, swapped_path: str | Path,
    synth_path: str | Path, attempt: int = 0,
) -> tuple[dict | None, api88.ApiResult]:
    prompt = read_prompt_file(cfg, "pilot/face_swap_qc.md")
    text = f"[TASK:FACE_SWAP_QC]\n{prompt}"
    body = build_chat_body(
        cfg, cfg.llm_model, text,
        [task["model_path"], str(swapped_path), str(synth_path)],
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage="pilot_face_swap_qc", attempt=attempt,
        model=cfg.llm_model, body=body, expect="text",
    )
    if result.state != "succeeded":
        return None, result
    return api88.extract_json(result.text or ""), result


def build_variant_plan(
    base_plan: list[dict], face_path: str, view: str = "",
    base_path: str | None = None,
) -> list[dict]:
    """复制现有 plan，只替换图2 的人脸；B 方案再替换图1 的底图。"""
    try:
        plan = json.loads(json.dumps(base_plan, ensure_ascii=False))
    except (TypeError, ValueError):
        return []
    if len(plan) < 2 or plan[0].get("kind") != "model" or plan[1].get("kind") != "face":
        return []
    plan[1]["path"] = str(face_path)
    plan[1]["label"] = f"目标人脸（合成；{view or '对应角度'}；身份基准）"
    if base_path:
        plan[0]["path"] = str(base_path)
        plan[0]["label"] = "底图（已完成换脸；脸必须保持不变）"
    return plan


def run_variant_generate(
    conn, cfg: Config, task, prompt: str, plan: list[dict],
    out_path: str | Path, stage: str, attempt: int = 0,
    preserve_face: bool = False,
) -> tuple[Path | None, api88.ApiResult]:
    if not prompt or not plan:
        return None, api88.ApiResult(state="failed_known", error="缺少提示词或参考图计划")
    if preserve_face:
        prompt = (
            f"{prompt}\n\n注意：图1 已经是目标人脸；保持图1 的脸、五官、脸型、"
            "肤色、发型、头部角度不变，只替换服装。"
        )
    paths = [str(item.get("path") or "") for item in plan]
    if any(not p for p in paths):
        return None, api88.ApiResult(state="failed_known", error="参考图计划含空路径")
    body = build_chat_body(
        cfg, cfg.image_model, prompt, paths,
        image_resolution=cfg.image_resolution,
        aspect_ratio=best_aspect_ratio(paths[0]),
    )
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage=stage, attempt=attempt,
        model=cfg.image_model, body=body, expect="image",
    )
    if result.state != "succeeded" or not result.image:
        return None, result
    out = Path(out_path)
    atomic_write(out, result.image)
    return out, result


def run_pilot_qc(
    conn, cfg: Config, task, final_path: str | Path, variant: str,
) -> tuple[dict | None, api88.ApiResult]:
    """用正式 8 项 QC 提示词质检试点成品；不写任务表。"""
    fake = dict(task)
    fake["final_path"] = str(final_path)
    text, paths = build_qc_text(cfg, fake)
    body = build_chat_body(cfg, cfg.llm_model, text, paths)
    result = api88.paid_chat(
        conn, cfg,
        task_id=task["id"], stage=f"pilot_qc_{variant}", attempt=0,
        model=cfg.llm_model, body=body, expect="text",
    )
    if result.state != "succeeded":
        return None, result
    qc = parse_qc_json(result.text or "")
    if qc is None:
        return None, result
    qc = apply_hard_checks(qc, str(final_path), task["model_path"])
    qc["_overall"] = aggregate(qc)
    return qc, result


REGRESSION_ITEMS = {
    "garment_details", "garment_shape", "outfit_match",
    "background", "wearing_logic", "lighting",
}


def synth_face_ok(qc: dict | None) -> bool:
    """第二轮更严格的合成脸门槛：身份 gate + 分数 + 无关键问题。"""
    if not qc:
        return False
    if qc.get("identity_gate") != "pass" or qc.get("overall") != "pass":
        return False
    if qc.get("critical_issues"):
        return False
    if qc.get("identity_confidence") == "low":
        return False
    score = qc.get("identity_score")
    try:
        score_value = int(score)
    except (TypeError, ValueError):
        score_value = None
    if score_value is not None and score_value < 7:
        return False
    features = qc.get("feature_check") or {}
    if any(str(v).lower() == "different" for v in features.values()):
        return False
    return True


def clean_pass(qc: dict | None) -> bool:
    """按用户标准：脸通过，且衣服/背景等非姿势项没有回退。"""
    if not face_passed(qc):
        return False
    return not (set(failed_items(qc)) & REGRESSION_ITEMS)


def failed_items(qc: dict | None) -> list[str]:
    if not qc:
        return []
    return [
        key for key, value in (qc.get("items") or {}).items()
        if value.get("verdict") == "fail"
    ]


def face_passed(qc: dict | None) -> bool:
    if not qc:
        return False
    return (qc.get("items", {}).get("face_identity", {}).get("verdict") == "pass")
