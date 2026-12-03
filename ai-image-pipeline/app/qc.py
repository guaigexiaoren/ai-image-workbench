"""一次生成的 8 项质检。"""
from __future__ import annotations

import json
import logging

from . import api88
from .config import Config
from .oneshot import role_label, task_faces, task_roles
from .prompts import QC_TAG, build_chat_body, read_prompt_file
from .roles import DETAIL_PRIORITY, TOP
from .util import best_aspect_ratio, image_size

log = logging.getLogger(__name__)

FACE_IDENTITY = "face_identity"
QC_ITEMS = [
    "person_identity_pose",
    "outfit_match",
    "background",
    "garment_shape",
    "garment_details",
    "wearing_logic",
    "lighting",
    FACE_IDENTITY,
]
QC_ITEMS_NO_FACE = [x for x in QC_ITEMS if x != FACE_IDENTITY]


def _empty_items(items, verdict: str, reason: str = "") -> dict:
    return {
        name: {"verdict": verdict, "severity": 1, "reason": reason, "evidence": ""}
        for name in items
    }


def parse_qc_json(text: str, items=QC_ITEMS) -> dict | None:
    obj = api88.extract_json(text)
    if not isinstance(obj, dict):
        return None
    got = obj.get("items")
    if not isinstance(got, dict):
        return None
    normalized = {}
    for name in items:
        info = got.get(name)
        if not isinstance(info, dict):
            return None
        if info.get("verdict") not in ("pass", "fail", "uncertain"):
            return None
        normalized[name] = {
            "verdict": info["verdict"],
            "severity": info.get("severity", 1),
            "reason": info.get("reason", ""),
            "evidence": info.get("evidence", ""),
        }
    obj["items"] = normalized
    obj.setdefault("blocking_issues", [])
    obj.setdefault("retry_advice", "")
    return obj


def aggregate(qc: dict, items=QC_ITEMS) -> str:
    verdicts = [qc["items"][name]["verdict"] for name in items]
    if all(v == "pass" for v in verdicts):
        return "pass"
    if any(v == "fail" for v in verdicts):
        return "fail"
    return "uncertain"


def apply_hard_checks(qc: dict, image_path: str | None, model_path: str | None = None) -> dict:
    """代码侧廉价硬校验，防止模型放过明显问题。"""
    for issue in qc.get("blocking_issues") or []:
        if not isinstance(issue, dict):
            continue
        item = issue.get("item")
        if item in qc["items"] and int(issue.get("severity") or 0) >= 3:
            qc["items"][item]["verdict"] = "fail"

    if model_path and image_path:
        target_label = best_aspect_ratio(model_path)
        b = image_size(image_path)
        if target_label and b:
            tw, th = target_label.split(":")
            ratio_a = int(tw) / int(th)
            ratio_b = b[0] / b[1]
            if abs(ratio_a - ratio_b) / max(ratio_a, ratio_b) > 0.03:
                qc["items"]["person_identity_pose"]["verdict"] = "fail"
                qc["items"]["person_identity_pose"]["reason"] = (
                    f"图片比例与目标画幅 {target_label} 不一致: {b}"
                )
    return qc


def _qc_reference_items(cfg: Config, task, include_faces: bool = True) -> list[tuple[str, str, str]]:
    """返回 (path, kind, label)；kind=model/overall/detail/face/final。"""
    roles = task_roles(task)
    overall = [r for r in roles if r.get("group") == "整体"]
    details = [r for r in roles if r.get("group") == "细节"]
    overall.sort(key=lambda r: (0 if r.get("part") == TOP else 1,
                                0 if r.get("role") == "正面" else 1,
                                r.get("path", "")))
    details.sort(key=lambda r: (DETAIL_PRIORITY.get(r.get("role"), 99),
                                0 if r.get("part") == TOP else 1,
                                r.get("path", "")))
    faces = task_faces(task)[: cfg.max_qc_face_images]
    items: list[tuple[str, str, str]] = [
        (task["model_path"], "model", "模特原图（姿势/构图/背景/光线基准）")
    ]
    for r in overall:
        items.append((r["path"], "overall", role_label(r)))
    for r in details[: cfg.max_qc_detail_images]:
        items.append((r["path"], "detail", role_label(r)))
    if include_faces:
        for idx, path in enumerate(faces, start=1):
            items.append((path, "face", f"人脸图{idx}（身份基准）"))
    items.append((task["final_path"], "final", "成品（被检对象，最后一张）"))

    # 14 张上限：超了先丢细节，不丢人脸和成品
    while len(items) > cfg.max_one_shot_refs:
        for i in range(len(items) - 1, -1, -1):
            if items[i][1] == "detail":
                items.pop(i)
                break
        else:
            break
    return items


def build_qc_text(cfg: Config, task) -> tuple[str, list[str]]:
    prompts = json.loads(task["prompt_json"] or "{}")
    skip_face = bool(prompts.get("skip_face"))
    items = _qc_reference_items(cfg, task, include_faces=not skip_face)
    paths = [p for p, _, _ in items]
    numbered = "\n".join(f"图{i} = {label}" for i, (_, _, label) in enumerate(items, start=1))
    prompt_file = "qc_no_face.md" if skip_face else "qc_one_shot.md"
    count = len(QC_ITEMS_NO_FACE) if skip_face else len(QC_ITEMS)
    text = (
        f"{QC_TAG}\n{read_prompt_file(cfg, prompt_file)}\n\n"
        f"图片顺序：\n{numbered}\n\n"
        f"请输出 {count} 项 JSON。只输出 JSON。"
    )
    return text, paths


def _run_qc_call(
    conn, cfg: Config, task, text: str, paths: list[str], items, stage: str,
    image_path: str | None, face_not_applicable: bool = False,
) -> tuple[bool, dict | api88.ApiResult]:
    body = build_chat_body(cfg, cfg.llm_model, text, paths)
    last_text = ""
    for _ in range(2):
        result = api88.paid_chat(
            conn, cfg,
            task_id=task["id"], stage=stage, attempt=task["attempt"],
            model=cfg.llm_model, body=body, expect="text",
        )
        if result.state != "succeeded":
            return False, result
        last_text = result.text
        qc = parse_qc_json(result.text, items)
        if qc:
            qc = apply_hard_checks(qc, image_path, task["model_path"])
            if face_not_applicable:
                qc["items"][FACE_IDENTITY] = {
                    "verdict": "pass", "severity": 1,
                    "reason": "本次不换脸，跳过人脸身份判定", "evidence": "",
                }
                qc["overall"] = aggregate(qc, QC_ITEMS)
            else:
                qc["overall"] = aggregate(qc, items)
            return True, qc

    log.warning("质检 JSON 连续两次解析失败（%s）", stage)
    fallback_items = _empty_items(items, "uncertain", "质检 JSON 解析失败")
    if face_not_applicable:
        fallback_items[FACE_IDENTITY] = {
            "verdict": "pass", "severity": 1,
            "reason": "本次不换脸，跳过人脸身份判定", "evidence": "",
        }
    return True, {
        "items": fallback_items,
        "overall": "uncertain",
        "blocking_issues": [],
        "retry_advice": "",
        "raw": last_text[:4000],
    }


def run_qc(conn, cfg: Config, task) -> tuple[bool, dict | api88.ApiResult]:
    if cfg.qc_mode != "ai":
        return True, {
            "items": _empty_items(QC_ITEMS, "uncertain", "qc_mode=manual"),
            "overall": "uncertain",
            "blocking_issues": [],
            "retry_advice": "",
        }
    if cfg.force_qc_fail:
        items = _empty_items(QC_ITEMS, "pass")
        items["garment_details"] = {
            "verdict": "fail", "severity": 3,
            "reason": "测试模式强制失败", "evidence": "",
        }
        return True, {
            "items": items,
            "overall": "fail",
            "blocking_issues": [
                {"item": "garment_details", "detail": "测试模式强制失败", "severity": 3}
            ],
            "retry_advice": "测试模式：无需修复",
        }
    prompts = json.loads(task["prompt_json"] or "{}")
    skip_face = bool(prompts.get("skip_face"))
    text, paths = build_qc_text(cfg, task)
    if skip_face:
        return _run_qc_call(
            conn, cfg, task, text, paths, QC_ITEMS_NO_FACE, "qc_no_face",
            task["final_path"], face_not_applicable=True,
        )
    return _run_qc_call(conn, cfg, task, text, paths, QC_ITEMS, "qc", task["final_path"])
