"""一次生成的参考图计划与中文提示词拼装。"""
from __future__ import annotations

import json
from pathlib import Path

from .roles import BOTTOM, DETAIL_PRIORITY, ITEM, SET, TOP


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def task_roles(task) -> list[dict]:
    return _json(task["clothing_roles"], [])


def task_faces(task) -> list[str]:
    paths = _json(task["face_paths"], [])
    if not paths and task["face_path"]:
        paths = [task["face_path"]]
    return paths


def front_face(faces: list[str]) -> str:
    """优先取文件名带「正面」的人脸，找不到就用第一张。"""
    for path in faces:
        name = Path(path).name.lower()
        if "正面" in name or "front" in name:
            return path
    return faces[0] if faces else ""


def role_label(item: dict) -> str:
    part = item.get("part") or ""
    if part == ITEM:
        part = ""
    role = item.get("role") or ""
    if item.get("group") == "整体":
        if role in ("正面", "背面") and part:
            return f"{part}{role}整体图"
        return f"{part}整体图" if part else "整体图"
    if part:
        return f"{part}{role}细节图"
    return f"{role}细节图"


def build_reference_plan(cfg, task, generation_face: str | None = None,
                         face_view: str | None = None,
                         skip_face: bool = False) -> list[dict]:
    """参考图顺序：底图 → 目标人脸 → 服装整体 → 细节。

    生成只带 1 张与模特头部角度最接近的人脸；4 张以上人脸容易让模型
    把人物转成正面、改姿势。其余人脸留给质检比对。
    下装无脸模式（skip_face=True）不带人脸，只带底图和服装参考。
    """
    roles = task_roles(task)
    faces = task_faces(task)
    if not roles:
        return []
    if not skip_face and not faces:
        return []
    gen_face = ""
    if not skip_face:
        gen_face = generation_face if generation_face in faces else front_face(faces)
    budget = cfg.max_one_shot_refs - (1 if skip_face else 2)  # 留底图（及人脸）
    if budget < 1:
        return []

    overall: dict[str, list[dict]] = {}
    details: dict[str, list[dict]] = {}
    for role in roles:
        part = role.get("part") or task["task_type"] or ""
        if role.get("group") == "整体":
            overall.setdefault(part, []).append(role)
        else:
            details.setdefault(part, []).append(role)

    parts = [TOP, BOTTOM]
    if not any(overall.get(p) or details.get(p) for p in parts):
        parts = sorted(set(overall) | set(details)) or [""]

    ordered: list[dict] = []
    extra_overall: list[dict] = []
    for part in parts:
        items = overall.get(part, [])
        items = sorted(items, key=lambda x: (0 if x.get("role") == "正面" else 1, x.get("path", "")))
        ordered.extend(items[:2])
        if len(items) > 2:
            extra_overall.extend(items[2:4])
    if len(ordered) > budget:
        ordered = sorted(ordered, key=lambda x: (0 if x.get("role") == "正面" else 1, x.get("part") != TOP))
        ordered = ordered[:budget]

    # 整体里第 3 张起作为“补充/上身效果”参考，最多带 2 张进生成
    extra_overall = extra_overall[:max(0, min(2, budget - len(ordered)))]
    remaining = budget - len(ordered) - len(extra_overall)
    detail_items: list[dict] = []
    if remaining > 0:
        buckets = []
        for part in parts:
            buckets.extend(details.get(part, []))
        buckets.sort(
            key=lambda x: (
                DETAIL_PRIORITY.get(x.get("role"), 99),
                0 if x.get("part") == TOP else 1,
                x.get("path", ""),
            )
        )
        detail_items = buckets[:remaining]

    plan: list[dict] = [
        {
            "path": Path(task["model_path"]).as_posix(), "kind": "model",
            "part": "", "role": "",
            "label": "底图（姿势、构图、背景、下装、鞋、包、手持物品基准）",
        },
    ]
    if not skip_face:
        plan.append({
            "path": gen_face, "kind": "face", "part": "", "role": "",
            "label": f"目标人脸（{face_view or '正面'}；身份基准）",
        })
    for item in ordered:
        plan.append({
            "path": item["path"], "kind": "overall",
            "part": item.get("part", ""), "role": item.get("role", ""),
            "label": role_label(item),
        })
    for item in extra_overall:
        part = item.get("part") or ""
        plan.append({
            "path": item["path"], "kind": "overall_extra",
            "part": part, "role": item.get("role", ""),
            "label": (
                f"{part}整体补充参考图（上身效果：优先参考面料质感、衣长、版型；不参考人物）"
                if part else
                "整体补充参考图（上身效果：优先参考面料质感、衣长、版型；不参考人物）"
            ),
        })
    for item in detail_items:
        plan.append({
            "path": item["path"], "kind": "detail",
            "part": item.get("part", ""), "role": item.get("role", ""),
            "label": role_label(item),
        })
    for idx, item in enumerate(plan, start=1):
        item["index"] = idx
    # 硬约束：图1 是底图；需要换脸时图2 必须是选定人脸
    if plan[0]["kind"] != "model":
        return []
    if skip_face:
        if any(x["kind"] == "face" for x in plan):
            return []
    elif len(plan) < 2 or plan[1]["kind"] != "face" or plan[1]["path"] != gen_face:
        return []
    return plan


def _kw_line(keyword: dict | None) -> str:
    if not isinstance(keyword, dict):
        return ""
    parts = []
    for key in ("category", "colors", "fabric", "fit", "collar", "sleeves", "length",
                "waistline", "hem", "closures", "pockets", "pattern", "trims"):
        value = keyword.get(key)
        if isinstance(value, list):
            value = "、".join(str(v) for v in value if v)
        if value:
            parts.append(str(value))
    return "，".join(parts)


def _length_line(hint: dict | None) -> str:
    if not isinstance(hint, dict):
        return ""
    parts = []
    for key in ("length", "waistline", "hem"):
        value = hint.get(key)
        if value:
            parts.append(str(value))
    return "；".join(parts)


def build_one_shot_prompt(task, plan: list[dict], analysis: dict,
                          face_view: str | None = None,
                          skip_face: bool = False) -> str:
    if len(plan) < 2:
        return ""
    task_type = task["task_type"] or ""
    face_label = face_view or "正面"

    if task_type == TOP:
        task_line = (
            "将[图1]中人物的上装改为图3 及之后的服装参考图中的上装；"
            "下装、鞋、包、配饰、手持物品全部保留图1原样。"
        )
        keep_line = "图1 原来的上装不再出现；下装、鞋、包、配饰、手持物品保持不变。"
    elif task_type == BOTTOM:
        task_line = (
            "将[图1]中人物的下装改为图3 及之后的服装参考图中的下装；"
            "上装、鞋、包、配饰、手持物品全部保留图1原样。"
        )
        keep_line = "图1 原来的下装不再出现；上装、鞋、包、配饰、手持物品保持不变。"
    elif task_type == ITEM:
        task_line = (
            "将[图1]中人物身上与图3 及之后的服装参考图对应的那一件衣服"
            "（上装或下装，以参考图为准）替换成参考图中的服装；"
            "另一件衣物、鞋、包、配饰、手持物品全部保留图1原样。"
        )
        keep_line = (
            "图1 原来的那件衣服不再出现；另一件衣物、鞋、包、配饰、手持物品保持不变。"
        )
    else:
        task_line = (
            "将[图1]中人物的上装和下装一起改为图3 及之后的服装参考图中的对应服装；"
            "鞋、包、配饰、手持物品保留图1原样。"
        )
        keep_line = "图1 原来的上装和下装都不再出现；鞋、包、配饰、手持物品保持不变。"

    table = "\n".join(f"图{x['index']} = {x['label']}" for x in plan)
    top_kw = _kw_line((analysis.get("garment_keywords") or {}).get("top"))
    bottom_kw = _kw_line((analysis.get("garment_keywords") or {}).get("bottom"))
    top_len = _length_line((analysis.get("length_hint") or {}).get("top"))
    bottom_len = _length_line((analysis.get("length_hint") or {}).get("bottom"))
    extra_refs = [f"图{x['index']}" for x in plan if x.get("kind") == "overall_extra"]
    if extra_refs:
        texture_line = (
            f"面料质感优先参考{'、'.join(extra_refs)}（上身效果/补充参考图）：保持自然平整，"
            "保留参考图可见的材质纹理与缝线（如绗缝、条纹、格纹），方向和间距一致；禁止夸张褶皱、起球、破损。"
        )
    else:
        texture_line = (
            "面料质感以整体图和细节图为准：保持自然平整，保留参考图可见的材质纹理与缝线（如绗缝、条纹、格纹），"
            "方向和间距一致；禁止夸张褶皱、起球、破损。"
        )

    if skip_face:
        if task_type == TOP:
            no_face_task = (
                "将[图1]中人物的上装改为图2 及之后的服装参考图中的上装；"
                "下装、鞋、包、配饰、手持物品全部保留图1原样。"
            )
            no_face_keep = "图1 原来的上装不再出现；下装、鞋、包、配饰、手持物品保持不变。"
            no_face_label = "上装"
            no_top_kw = top_kw or "以上装整体图为准"
            no_bottom_kw = "保持图1原样，不替换"
            no_top_len = top_len or "以上装整体图比例为准，不自行改短/加长"
            no_bottom_len = "保持图1原样"
        elif task_type == BOTTOM:
            no_face_task = (
                "将[图1]中人物的下装改为图2 及之后的服装参考图中的下装；"
                "上装、鞋、包、配饰、手持物品全部保留图1原样。"
            )
            no_face_keep = "图1 原来的下装不再出现；上装、鞋、包、配饰、手持物品保持不变。"
            no_face_label = "下装"
            no_top_kw = "保持图1原样，不替换"
            no_bottom_kw = bottom_kw or "以下装整体图为准"
            no_top_len = "保持图1原样"
            no_bottom_len = bottom_len or "以下装整体图比例为准，不自行改短/加长"
        elif task_type == ITEM:
            no_face_task = (
                "将[图1]中人物身上与图2 及之后的服装参考图对应的那一件衣服"
                "（上装或下装，以参考图为准）替换成参考图中的服装；"
                "另一件衣物、鞋、包、配饰、手持物品全部保留图1原样。"
            )
            no_face_keep = (
                "图1 原来的那件衣服不再出现；另一件衣物、鞋、包、配饰、手持物品保持不变。"
            )
            no_face_label = "目标服装（上装或下装，以参考图为准）"
            no_top_kw = top_kw or "参考图为上装时以上装整体图为准；否则保持图1原样"
            no_bottom_kw = bottom_kw or "参考图为下装时以下装整体图为准；否则保持图1原样"
            no_top_len = top_len or "参考图为上装时以上装整体图比例为准；否则保持图1原样"
            no_bottom_len = bottom_len or "参考图为下装时以下装整体图比例为准；否则保持图1原样"
        else:
            no_face_task = (
                "将[图1]中人物的上装和下装一起改为图2 及之后的服装参考图中的对应服装；"
                "鞋、包、配饰、手持物品保留图1原样。"
            )
            no_face_keep = "图1 原来的上装和下装都不再出现；鞋、包、配饰、手持物品保持不变。"
            no_face_label = "上装和下装"
            no_top_kw = top_kw or "以上装整体图为准"
            no_bottom_kw = bottom_kw or "以下装整体图为准"
            no_top_len = top_len or "以上装整体图比例为准，不自行改短/加长"
            no_bottom_len = bottom_len or "以下装整体图比例为准，不自行改短/加长"

        return f"""# 任务
{no_face_task}
只输出一张写实电商服装图，保留图1原有构图，不要拼图或多张。

# 参考图编号
{table}

# 姿势/背景（最高优先级）
- 保持图1的姿势、身材比例、机位、构图、背景、光线不变。
- 本次不需要换脸：图1 原来的人物、脸、发型、表情保持原样；如果脸被遮挡、背对镜头或不在画面内，保持原样，不要补画、替换或生成新脸。
- 只替换{no_face_label}；其余衣物、鞋、包、配饰、手持物品保持不变。
- 图1 中的项链、耳环、手表、手链、戒指、眼镜、帽子、包、鞋、手持物品必须原样保留；不得移除、替换、改色或新增。
- 原图有项链时，项链必须继续戴在脖子上、位于新衣服领口外侧并清晰可见；不得被新领口遮住、藏进衣服里或删除。
- 只对服装区域做局部替换：图1 的人物姿势、身体轮廓、四肢、手、腿、脚、头部位置、构图、裁切必须逐项保持；不得重绘或改变人体结构。

# 服装关键词（必须逐项还原）
上装：{no_top_kw}
下装：{no_bottom_kw}

# 长度/版型（必须遵守）
上装：{no_top_len}
下装：{no_bottom_len}

# 面料质感（必须遵守）
{texture_line}

# 参考图使用边界
- 图2 及之后的参考图中，若某张是真人上身效果图（图中有人穿着这件衣服），只用于核对衣长、裤长、腰线、下摆位置、版型比例和面料质感；不要参考其中人物的脸、发型、肤色、身材、背景和姿势，服装本体以平铺整体图和细节图为准。

# 要求
1. 服装穿着合身自然；{no_face_keep}
2. 服装的版型、颜色、面料、图案、纽扣、拉链、口袋、纹理必须与参考图一致；不得改成其他款式；图1 原服装的领口、袖口、下摆、腰头、纽扣、拉链、口袋、松紧带、纹理必须彻底移除，不得残留；新服装完全以参考图为准；不要出现水印。
3. 姿势、场景、光线、角度、构图、裁切参考图1。
4. 不得新增包、帽子、首饰、腰带；禁止多手多腿、重复衣物、悬浮布料。
5. 超写实电商摄影，85mm f/1.8，自然光影，高清材质细节；禁止文字、水印、边框、拼图。
"""

    return f"""# 任务
{task_line}
把图2 的人脸身份换到图1 人物脸上，只输出一张写实电商全身照，不要拼图或多张。

# 参考图编号
{table}

# 身份/姿势（最高优先级）
- 输出人物的五官、脸型、眉形、眼睛、鼻子、嘴唇、肤色必须来自图2，不是图1 原模特。
- 图2 是{face_label}角度；如果图1 原模特戴眼镜而图2 不戴，输出必须去掉眼镜；图2 戴眼镜则保留。
- 如果图1 有帽子、头发、口罩等遮挡，保留遮挡物，但露出的鼻子、嘴唇、下颌、肤色必须与图2 一致；不得保留图1 原模特的侧脸或正脸轮廓。
- 只替换头部五官和服装；图1 的发型轮廓、发际线、头部角度、身体、四肢、手部动作、手持物品、姿势、背景必须保持不变。
- 不得让图1 人物转身正对镜头、站定或重新摆姿势；人物与景物比例协调自然。

# 服装关键词（必须逐项还原）
上装：{top_kw or "以上装整体图为准"}
下装：{bottom_kw or "以下装整体图为准"}

# 长度/版型（必须遵守）
上装：{top_len or "以上装整体图比例为准，不自行改短/加长"}
下装：{bottom_len or "以下装整体图比例为准，不自行改短/加长"}

# 面料质感（必须遵守）
{texture_line}

# 参考图使用边界
- 图3 及之后的参考图中，若某张是真人上身效果图（图中有人穿着这件衣服），只用于核对衣长、裤长、腰线、下摆位置、版型比例和面料质感；不要参考其中人物的脸、发型、肤色、身材、背景和姿势，服装本体以平铺整体图和细节图为准。

# 要求
1. 服装穿着合身自然；{keep_line}
2. 保持服装的面料质感、颜色、文字、图案、纹理、设计细节、人物、背景不变；绗缝/格纹/拼接线的方向和位置必须与参考图一致，禁止新增竖向绗缝或方格纹；不要出现水印。
3. 姿势、场景、光线、角度、构图、裁切参考图1。
4. 上装与下装同时替换时，层次必须正确：上装下摆覆盖/塞入下装、腰线位置以整体图为准；不得把两件衣服合并、错位、串色、串款。
5. 表情力度可参考图1，但脸必须是图2 的人；不美颜、不改年龄性别、不改姿势和背景。
6. 超写实手持拍摄，85mm f/1.8，皮肤毛孔/小痣/肤色变化，眼睛多层捕光，单根头发，唇纹，胶片颗粒，面部高清晰对焦。
7. 禁止文字、水印、边框、拼图；禁止多手多腿、重复衣物、悬浮布料；禁止新增包、帽子、首饰、腰带。
"""
