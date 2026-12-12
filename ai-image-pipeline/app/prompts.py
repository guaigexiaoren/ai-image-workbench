"""服装分析、一次生成提示词拼装、质检反馈。"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import api88
from .config import Config
from .oneshot import build_one_shot_prompt, build_reference_plan, role_label, task_roles
from .roles import BOTTOM, TOP, balance_details
from .util import prepare_image, to_data_uri

log = logging.getLogger(__name__)

ANALYZE_TAG = "[TASK:GARMENT_ANALYZE]"
QC_TAG = "[TASK:QC_JUDGE]"

_FILE_CACHE: dict[str, tuple[int, str]] = {}


def read_prompt_file(cfg: Config, name: str) -> str:
    path = Path(cfg.prompt_dir) / name
    stat = path.stat()
    cached = _FILE_CACHE.get(str(path))
    if cached and cached[0] == stat.st_mtime_ns:
        return cached[1]
    text = path.read_text(encoding="utf-8")
    _FILE_CACHE[str(path)] = (stat.st_mtime_ns, text)
    return text


def build_chat_body(
    cfg: Config,
    model: str,
    text: str,
    image_paths: list[str],
    image_resolution: str | None = None,
    aspect_ratio: str | None = None,
) -> dict:
    content: list[dict] = [{"type": "text", "text": text}]
    for path in image_paths:
        data, mime = prepare_image(path, cfg.cache_dir)
        content.append({"type": "image_url", "image_url": {"url": to_data_uri(data, mime)}})
    body: dict = {"model": model, "messages": [{"role": "user", "content": content}]}
    if image_resolution and model.startswith("gemini"):
        image_config: dict = {"image_size": image_resolution}
        if aspect_ratio:
            image_config["aspect_ratio"] = aspect_ratio
        body["extra_body"] = {"google": {"image_config": image_config}}
    return body


def _empty_part() -> dict:
    return {
        "category": "", "colors": [], "fabric": "", "fit": "", "collar": "",
        "sleeves": "", "length": "", "waistline": "", "hem": "", "closures": "",
        "pockets": "", "pattern": "", "trims": [],
    }


def template_analysis() -> dict:
    return {
        "garment_keywords": {"top": _empty_part(), "bottom": _empty_part()},
        "length_hint": {
            "top": {"length": "", "waistline": "", "hem": "", "confidence": "low"},
            "bottom": {"length": "", "waistline": "", "hem": "", "confidence": "low"},
        },
        "risks": [],
    }


def normalize_analysis(obj) -> dict | None:
    if not isinstance(obj, dict):
        return None
    keywords = obj.get("garment_keywords")
    length = obj.get("length_hint")
    if not isinstance(keywords, dict) or not isinstance(length, dict):
        return None
    out = template_analysis()
    for side in ("top", "bottom"):
        if isinstance(keywords.get(side), dict):
            merged = _empty_part()
            merged.update({k: v for k, v in keywords[side].items() if k in merged})
            out["garment_keywords"][side] = merged
        if isinstance(length.get(side), dict):
            out["length_hint"][side] = {
                "length": str(length[side].get("length", "") or ""),
                "waistline": str(length[side].get("waistline", "") or ""),
                "hem": str(length[side].get("hem", "") or ""),
                "confidence": str(length[side].get("confidence", "low") or "low"),
            }
    out["risks"] = obj.get("risks") if isinstance(obj.get("risks"), list) else []
    return out


def _analysis_roles(cfg: Config, task) -> list[dict]:
    roles = task_roles(task)
    overall = [r for r in roles if r.get("group") == "整体"]
    details = [r for r in roles if r.get("group") == "细节"]

    def key(r: dict):
        part = 0 if r.get("part") == TOP else 1
        role = 0 if r.get("role") == "正面" else (1 if r.get("role") == "背面" else 2)
        return (part, role, r.get("path", ""))

    selected = sorted(overall, key=key)[: cfg.max_writer_refs]
    remaining = cfg.max_writer_refs - len(selected)
    if remaining > 0:
        selected.extend(balance_details(details, remaining, [TOP, BOTTOM]))
    return selected


def generate_prompts(
    conn, cfg: Config, task,
    generation_face: str | None = None,
    face_view: str | None = None,
    skip_face: bool = False,
) -> tuple[dict, api88.ApiResult | None]:
    """分析服装（版型/面料/长度/细节），拼一次生成提示词。"""
    analysis = template_analysis()
    result = None
    roles = _analysis_roles(cfg, task)
    if cfg.prompt_mode == "ai" and cfg.api_key and roles:
        system = read_prompt_file(cfg, "garment_analyze.md")
        labels = "\n".join(
            f"图{i} = {role_label(r)}" for i, r in enumerate(roles, start=1)
        )
        text = (
            f"{ANALYZE_TAG}\n{system}\n\n"
            f"任务类型：{task['task_type']}\n"
            f"图片顺序：\n{labels}\n\n"
            f"只输出 JSON。"
        )
        body = build_chat_body(cfg, cfg.llm_model, text, [r["path"] for r in roles])
        result = api88.paid_chat(
            conn, cfg,
            task_id=task["id"], stage="prompt", attempt=task["attempt"],
            model=cfg.llm_model, body=body, expect="text",
        )
        if result.state == "succeeded":
            parsed = normalize_analysis(api88.extract_json(result.text))
            if parsed:
                analysis = parsed
            else:
                log.warning("服装分析 JSON 解析失败，使用空模板")
        else:
            log.warning("服装分析模型调用失败(%s)，使用空模板", result.state)

    plan = build_reference_plan(cfg, task, generation_face, face_view, skip_face=skip_face)
    prompt = build_one_shot_prompt(task, plan, analysis, face_view, skip_face=skip_face) if plan else ""
    payload = {
        "one_shot_prompt": prompt,
        "garment_keywords": analysis.get("garment_keywords", {}),
        "length_hint": analysis.get("length_hint", {}),
        "reference_plan": plan,
        "generation_face": (
            "" if skip_face else
            (plan[1]["path"] if len(plan) > 1 and plan[1].get("kind") == "face" else "")
        ),
        "face_view": "" if skip_face else (face_view or ""),
        "face_visible": not skip_face,
        "skip_face": skip_face,
        "risks": analysis.get("risks", []),
    }
    return payload, result


def _feedback_lines(qc_json: dict, note: str | None) -> list[str]:
    lines = []
    blocking = qc_json.get("blocking_issues") or []
    for issue in blocking:
        if isinstance(issue, dict):
            item = issue.get("item", "")
            severity = issue.get("severity", "")
            detail = issue.get("detail", "")
            lines.append(f"- {item} (severity {severity}): {detail}")
    items = qc_json.get("items") or {}
    for name, info in items.items():
        if isinstance(info, dict) and info.get("verdict") in ("fail", "uncertain"):
            reason = info.get("reason", "")
            if reason:
                lines.append(f"- {name}: {reason}")
    if note:
        lines.append(f"- 人工备注: {note}")
    return lines


def append_feedback(prompt_json: dict, qc_json: dict | None, note: str | None = None, stage: str = "one_shot") -> dict:
    updated = dict(prompt_json)
    lines = _feedback_lines(qc_json or {}, note)
    if not lines:
        return updated
    advice = ""
    if qc_json and qc_json.get("retry_advice"):
        advice = f"\n修复建议: {qc_json['retry_advice']}"
    marker = "\n\n上一版被质检拒绝，必须修复："
    base = str(updated.get("one_shot_prompt", "")).rstrip()
    idx = base.find(marker)
    if idx >= 0:
        base = base[:idx].rstrip()
    block = (
        marker
        + "\n"
        + "\n".join(lines)
        + advice
        + "\n只修复以上问题，不要改动已通过的部分。"
    )
    updated["one_shot_prompt"] = base + block
    return updated
