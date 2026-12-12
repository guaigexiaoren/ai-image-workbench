"""生成“衣服图 + 模特图 + AI 图”三格审核图。"""
from __future__ import annotations

import io
import json
import logging
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .oneshot import role_label
from .roles import BOTTOM, SET, TOP
from .util import atomic_write

log = logging.getLogger(__name__)

CANVAS = (1800, 1100)
PANEL_W, PANEL_H = 560, 560
SLOTS = {
    "garment": (30, 100),
    "model": (620, 100),
    "ai": (1210, 100),
}
QC_LEFT, QC_TOP = 30, 700

QC_LABELS = {
    "person_identity_pose": "姿势/身份",
    "outfit_match": "款式",
    "background": "背景",
    "garment_shape": "版型",
    "garment_details": "细节",
    "wearing_logic": "穿着逻辑",
    "lighting": "光影",
    "face_identity": "人脸身份",
}
COLOR_PASS = (0, 110, 60)
COLOR_FAIL = (190, 30, 30)
COLOR_UNCERTAIN = (180, 110, 0)
COLOR_MISSING = (190, 30, 30)
COLOR_BORDER = (190, 190, 190)


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _font(size: int, bold: bool = False):
    # 先 macOS 再 Windows：两套字体路径都试，找不到才回退默认字体。
    if bold:
        names = [
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "C:/Windows/Fonts/msyhbd.ttc",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
        ]
    else:
        names = [
            "/System/Library/Fonts/STHeiti Light.ttc",
            "/System/Library/Fonts/Hiragino Sans GB.ttc",
            "/System/Library/Fonts/STHeiti Medium.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
            "C:/Windows/Fonts/msyh.ttc",
            "C:/Windows/Fonts/simhei.ttf",
        ]
    for name in names:
        path = Path(name)
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                pass
    return ImageFont.load_default()


def _face_label(path: Path, view: str) -> str:
    if path.parent.name == "AI角度":
        return f"本次选用：{view}（AI角度）"
    return f"本次选用：{view}"


def select_face(task, prompts: dict) -> tuple[Path | None, str]:
    """返回本次实际用于生成的人脸和说明文字。"""
    if prompts.get("skip_face"):
        return None, "本次不换脸"
    paths = [Path(p) for p in _json(task["face_paths"], []) if p]
    if not paths and task["face_path"]:
        paths = [Path(task["face_path"])]
    gen = str(prompts.get("generation_face") or "").strip()
    view = str(prompts.get("face_view") or "正面")
    if gen:
        gen_path = Path(gen)
        if gen_path.exists():
            return gen_path, _face_label(gen_path, view)
        for path in paths:
            if path.name == gen_path.name and path.exists():
                return path, _face_label(path, view)
    for path in paths:
        if path.exists():
            return path, _face_label(path, view)
    return None, "本次未使用人脸"


def select_clothing(task) -> list[tuple[Path, str]]:
    """返回衣服正面整体图；套装返回上装+下装两张。"""
    roles = _json(task["clothing_roles"], [])
    task_type = task["task_type"] or ""
    parts = [TOP, BOTTOM] if task_type == SET else [task_type]
    picked: list[tuple[Path, str]] = []
    for part in parts:
        candidates = [
            r for r in roles
            if r.get("group") == "整体" and (not part or r.get("part") == part)
        ]
        candidates.sort(key=lambda r: (0 if r.get("role") == "正面" else 1, r.get("path", "")))
        if candidates:
            item = candidates[0]
            picked.append((Path(item["path"]), role_label(item)))
    if not picked:
        overall = [r for r in roles if r.get("group") == "整体"]
        overall.sort(key=lambda r: (0 if r.get("role") == "正面" else 1, r.get("path", "")))
        if overall:
            picked.append((Path(overall[0]["path"]), role_label(overall[0])))
    if not picked:
        paths = _json(task["clothing_paths"], [])
        if paths:
            picked.append((Path(paths[0]), Path(paths[0]).name))
    return picked[:2]


def _clip(text: str, limit: int = 56) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def qc_lines(qc: dict, overall: str, skip_face: bool) -> tuple[str, list[str], tuple[int, int, int]]:
    """返回 (状态, 底部文案行, 颜色)。状态是 pass/manual_pass/fail/uncertain。"""
    items = qc.get("items") or {}
    if skip_face:
        # 无脸质检里 face_identity 是系统补的 pass，不计入 7 项
        items = {k: v for k, v in items.items() if k != "face_identity"}
    total = len(items) or (7 if skip_face else 8)
    status = overall or qc.get("overall") or "uncertain"
    if status == "DONE":
        status = "manual_pass"
    if status == "pass":
        passed = sum(1 for v in items.values() if v.get("verdict") == "pass")
        return status, [f"√ 质检通过（{passed}/{total}）"], COLOR_PASS
    if status == "manual_pass":
        lines = ["√ 人工通过"]
        bad = [v for v in items.values() if v.get("verdict") == "fail"]
        if bad:
            lines.append(f"原质检问题 {len(bad)} 项（已人工通过）")
            for value in bad[:2]:
                lines.append(f"- {_clip(value.get('reason', ''), 44)}")
        return status, lines, COLOR_PASS
    if status == "fail":
        bad = [(k, v) for k, v in items.items() if v.get("verdict") == "fail"]
        lines: list[str] = []
        for key, value in bad[:4]:
            label = QC_LABELS.get(key, key)
            lines.append(f"X {label}：{_clip(value.get('reason', ''))}（severity {value.get('severity', 1)}）")
        if len(bad) > 4:
            lines.append(f"+ 还有 {len(bad) - 4} 项问题")
        return status, lines or ["X 质检失败（无明细）"], COLOR_FAIL
    uncertain = [(k, v) for k, v in items.items() if v.get("verdict") == "uncertain"]
    lines = []
    for key, value in uncertain[:4]:
        label = QC_LABELS.get(key, key)
        lines.append(f"? {label}：{_clip(value.get('reason', ''))}")
    if len(uncertain) > 4:
        lines.append(f"+ 还有 {len(uncertain) - 4} 项待确认")
    if not lines:
        lines.append("? 质检结果待人工确认")
    return "uncertain", lines, COLOR_UNCERTAIN


def _paste_fit(canvas: Image.Image, path: Path | None, box: tuple[int, int, int, int]) -> bool:
    x, y, w, h = box
    if not path or not path.exists():
        return False
    try:
        img = Image.open(path)
        img = ImageOps.exif_transpose(img).convert("RGB")
    except (OSError, ValueError):
        return False
    img.thumbnail((w, h), Image.Resampling.LANCZOS)
    canvas.paste(img, (x + (w - img.width) // 2, y + (h - img.height) // 2))
    return True


def _draw_panel(
    draw: ImageDraw.ImageDraw,
    canvas: Image.Image,
    slot: str,
    label: str,
    images: list[tuple[Path | None, str]],
    *,
    border: tuple[int, int, int] = COLOR_BORDER,
    border_width: int = 2,
    banner: str | None = None,
    banner_color: tuple[int, int, int] = COLOR_FAIL,
    missing_text: str = "MISSING",
    missing_color: tuple[int, int, int] = COLOR_MISSING,
) -> None:
    x, y = SLOTS[slot]
    label_h = 48
    draw.text((x, y), label, font=_font(26, bold=True), fill=(30, 30, 30))
    area = (x, y + label_h, PANEL_W, PANEL_H - label_h)
    if not images or not any(path and Path(path).exists() for path, _ in images):
        draw.text(
            (x + PANEL_W // 2, y + label_h + (PANEL_H - label_h) // 2),
            missing_text, font=_font(26, bold=True), fill=missing_color, anchor="mm",
        )
    elif len(images) == 1:
        _paste_fit(canvas, images[0][0], area)
    else:
        half = PANEL_W // 2
        for idx, (path, _) in enumerate(images[:2]):
            _paste_fit(canvas, path, (x + idx * half, y + label_h, half, PANEL_H - label_h))

    draw.rectangle((x, y + label_h, x + PANEL_W, y + PANEL_H), outline=border, width=border_width)
    if banner:
        font = _font(30, bold=True)
        tw = draw.textlength(banner, font=font)
        draw.text((x + PANEL_W - tw - 12, y + 6), banner, font=font, fill=banner_color)


def status_label(status: str) -> str:
    if status == "pass":
        return "通过"
    if status == "manual_pass":
        return "人工通过"
    if status == "fail":
        return "有问题"
    return "待人工确认"


def build_sheet(task, out_path: str | Path) -> Path:
    """生成审核图并返回路径。调用方负责确保 final_path 存在。"""
    prompts = _json(task["prompt_json"], {})
    qc = _json(task["qc_json"], {})
    overall = task["qc_overall"] or qc.get("overall") or "uncertain"
    if task["status"] == "DONE" and overall not in ("pass", "manual_pass"):
        overall = "manual_pass"
    status, lines, color = qc_lines(qc, overall, bool(prompts.get("skip_face")))
    label = status_label(status)

    clothing = select_clothing(task)

    canvas = Image.new("RGB", CANVAS, "white")
    draw = ImageDraw.Draw(canvas)
    model_name = Path(task["model_path"]).name
    base_no = Path(model_name).stem.split("__")[0]
    title = _clip(f"{task['sku']} / 底图 {base_no}", 72)
    draw.text((30, 16), title, font=_font(34, bold=True), fill=(20, 20, 20))

    _draw_panel(
        draw, canvas, "garment",
        "衣服图" + (f"（{clothing[0][1]}）" if clothing else ""),
        clothing, missing_text="MISSING",
    )
    _draw_panel(
        draw, canvas, "model",
        f"模特底图 {base_no}.jpg",
        [(Path(task["model_path"]), "")], missing_text="MISSING",
    )

    ai_border = COLOR_BORDER
    ai_width = 2
    banner = None
    banner_color = COLOR_FAIL
    if status == "fail":
        ai_border, ai_width, banner = COLOR_FAIL, 6, "有问题"
    elif status == "uncertain":
        ai_border, ai_width, banner, banner_color = COLOR_UNCERTAIN, 6, "待人工确认", COLOR_UNCERTAIN
    _draw_panel(
        draw, canvas, "ai",
        f"AI成品（{label}）",
        [(Path(task["final_path"]), "")] if task["final_path"] else [],
        border=ai_border, border_width=ai_width, banner=banner, banner_color=banner_color,
    )

    y = QC_TOP + 8
    for line in lines:
        draw.text((QC_LEFT, y), line, font=_font(24), fill=color)
        y += 36

    out = Path(out_path)
    buf = io.BytesIO()
    if out.suffix.lower() in (".jpg", ".jpeg"):
        canvas.save(buf, format="JPEG", quality=92, optimize=True)
    else:
        canvas.save(buf, format="PNG")
    atomic_write(out, buf.getvalue())
    log.info("审核图已生成 %s", out)
    return out
