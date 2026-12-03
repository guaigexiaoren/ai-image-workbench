"""把生成结果整理回各货号的 AI成品 目录。

- 已完成：在 AI成品/成功对比图/ 生成 衣服图 + 模特图 + AI图 横排对比。
- 待审核 / 质检未完成 / 历史图：AI 图复制到 AI成品/人工审核/，并生成带问题的对比图。
- 只要有最终图或历史 final_a* 图就导出；没有图才跳过。
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
import sqlite3
import sys
import threading
from difflib import SequenceMatcher
from io import BytesIO
from pathlib import Path

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps
    PIL_AVAILABLE = True
except ImportError:  # pragma: no cover - Pillow 正常已安装
    PIL_AVAILABLE = False

from .config import Config, load_config
from .util import atomic_write

log = logging.getLogger(__name__)

STATUS_DONE = "DONE"
STATUS_REVIEW = "NEEDS_REVIEW"
STATUS_QC_RUNNING = "QC_RUNNING"
STATUS_REDO_QUEUED = "REDO_QUEUED"
STATUS_UNKNOWN = "UNKNOWN_BILLING"
REVIEW_STATUSES = {STATUS_REVIEW, STATUS_QC_RUNNING, STATUS_REDO_QUEUED, STATUS_UNKNOWN}

AI_DIR = "AI成品"
SUCCESS_COMPARE_DIR = "成功对比图"
REVIEW_DIR = "人工审核"

_COMPARE_LOCK = threading.BoundedSemaphore(2)

CHECK_LABELS = {
    "garment_details": "细节/材质",
    "garment_shape": "版型/长度",
    "wearing_logic": "穿着逻辑",
    "person_identity_pose": "人物姿势/构图",
    "background": "背景",
    "outfit_match": "服装款式",
    "lighting": "光影",
    "face_identity": "人脸",
}

STATUS_LABELS = {
    STATUS_DONE: "已完成",
    STATUS_REVIEW: "待人工审核",
    STATUS_QC_RUNNING: "质检未完成",
    STATUS_REDO_QUEUED: "未完成（历史生成）",
    STATUS_UNKNOWN: "未完成（计费不明）",
}

STATUS_COLORS = {
    STATUS_DONE: "#2A7A50",
    STATUS_REVIEW: "#C0392B",
    STATUS_QC_RUNNING: "#B36B00",
    STATUS_REDO_QUEUED: "#B36B00",
    STATUS_UNKNOWN: "#B36B00",
}

FONT_CANDIDATES = [
    Path("C:/Windows/Fonts/msyh.ttc"),
    Path("C:/Windows/Fonts/msyhbd.ttc"),
    Path("C:/Windows/Fonts/simhei.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
]

CELL = 900
GAP = 28
MARGIN = 40
LABEL_H = 44
TITLE_H = 78
FOOTER_PAD = 24
LINE_H = 38


def _json(value, default):
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    candidates = FONT_CANDIDATES[1:] + FONT_CANDIDATES[:1] if bold else FONT_CANDIDATES
    for path in candidates:
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size=size, index=0)
            except OSError:
                continue
    return ImageFont.load_default()


def _safe_stem(text: str) -> str:
    value = re.sub(r'[<>:"/\\|?*]', "_", text).strip().rstrip(".")
    return value or "未命名"


def _sku_dir(task) -> Path:
    model = Path(task["model_path"])
    if model.parent.name == "模特图":
        return model.parent.parent
    return model.parent


def _date_path(task, root: Path) -> str:
    sku_dir = _sku_dir(task)
    try:
        parts = sku_dir.relative_to(root).parts
    except ValueError:
        return sku_dir.parent.name
    return "/".join(parts[:-1])


def _source_path(cfg: Config, value) -> Path | None:
    """源素材可能被整体移动到 AI自动出图/ 下，按相对路径兜底查找。"""
    if not value:
        return None
    path = Path(value)
    if path.is_file():
        return path
    try:
        rel = path.relative_to(cfg.root)
    except ValueError:
        return None
    alt = Path(cfg.root) / "AI自动出图" / rel
    return alt if alt.is_file() else None


def _resolve_image(cfg: Config, task) -> tuple[Path | None, bool]:
    """返回 (图片路径, 是否为历史尝试图)。"""
    candidates = []
    if task["status"] == STATUS_DONE:
        candidates.append(task["published_path"])
    candidates.append(task["final_path"])
    for value in candidates:
        if value and Path(value).is_file():
            return Path(value), False

    art_dir = Path(cfg.artifacts_dir) / str(task["id"])
    if art_dir.is_dir():
        history = sorted(
            art_dir.glob("final_a*.*"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if history:
            return history[0], True
    return None, False


def _pick_clothing(cfg: Config, task) -> Path | None:
    roles = _json(task["clothing_roles"], [])
    overall = []
    for item in roles:
        path = _source_path(cfg, item.get("path"))
        if item.get("group") == "整体" and path is not None:
            overall.append((item, path))
    overall.sort(key=lambda pair: 0 if pair[0].get("role") == "正面" else 1)
    if overall:
        return overall[0][1]
    for value in _json(task["clothing_paths"], []):
        path = _source_path(cfg, value)
        if path is not None:
            return path
    return None


def _issue_lines(task, historical: bool = False) -> list[str]:
    if historical:
        return ["历史生成：该图来自未完成的重试，请人工检查。"]
    if task["status"] == STATUS_QC_RUNNING:
        return ["质检问题：图片已生成，质检未完成，请人工检查。"]

    qc = _json(task["qc_json"], {})
    entries: list[tuple[str, str]] = []

    def add(key: str, text: str) -> None:
        label = CHECK_LABELS.get(key, key or "问题")
        value = re.sub(r"\s+", "", str(text or "")).strip()
        if not value:
            return
        for index, (old_label, old_value) in enumerate(entries):
            if old_label != label:
                continue
            if value in old_value or old_value in value:
                if len(value) > len(old_value):
                    entries[index] = (label, value)
                return
            if SequenceMatcher(None, value, old_value).ratio() >= 0.72:
                if len(value) > len(old_value):
                    entries[index] = (label, value)
                return
        entries.append((label, value))

    for key, info in (qc.get("items") or {}).items():
        if not isinstance(info, dict):
            continue
        if info.get("verdict") not in ("fail", "uncertain"):
            continue
        reason = str(info.get("reason") or "").strip()
        if reason:
            add(key, reason)

    for issue in qc.get("blocking_issues") or []:
        if not isinstance(issue, dict):
            continue
        detail = str(issue.get("detail") or "").strip()
        if detail:
            add(str(issue.get("item") or ""), detail)

    advice = str(qc.get("retry_advice") or "").strip()
    if advice and advice not in {"无", "无需", "无需重做", "当前成品无需重做"}:
        if not any(advice in value or value in advice for _, value in entries):
            entries.append(("建议", advice))

    # 质检 JSON 整体解析失败时，7 个检查项会重复同一句话，合并成一条。
    if entries and all(
        "解析失败" in value and "JSON" in value.upper()
        for _, value in entries
    ):
        return [f"质检未完成：{entries[0][1]}，请人工复核。"]

    if not entries:
        if qc.get("overall") == "pass":
            entries.append(("发布失败", "质检通过但自动发布未成功，请人工检查成品。"))
        elif task["last_error"]:
            entries.append(("处理异常", str(task["last_error"])))
        else:
            entries.append(("质检问题", "图片已生成，质检未完成，请人工检查。"))
    return [f"{label}：{value}" for label, value in entries]


def _wrap(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    if not text:
        return [""]
    lines: list[str] = []
    current = ""
    for ch in text:
        if ch == "\n":
            lines.append(current)
            current = ""
            continue
        trial = current + ch
        if current and draw.textlength(trial, font=font) > max_width:
            lines.append(current)
            current = ch
        else:
            current = trial
    if current or not lines:
        lines.append(current)
    return lines


def _ellipsize(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    if draw.textlength(text, font=font) <= max_width:
        return text
    value = text
    while value and draw.textlength(value + "…", font=font) > max_width:
        value = value[:-1]
    return (value + "…") if value else "…"


def _fit_image(path: Path, size: int) -> Image.Image:
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        return ImageOps.contain(image, (size, size), Image.LANCZOS)


def _draw_panel(
    canvas: Image.Image,
    box: tuple[int, int],
    image_path: Path,
    label: str,
    draw: ImageDraw.ImageDraw,
) -> None:
    x, y = box
    border = "#DCE5F2"
    draw.rounded_rectangle(
        (x, y, x + CELL, y + CELL),
        radius=16,
        fill="#FFFFFF",
        outline=border,
        width=3,
    )
    try:
        image = _fit_image(image_path, CELL - 24)
    except Exception as exc:  # noqa: BLE001
        draw.text((x + 24, y + 24), f"图片读取失败\n{exc}", font=_font(22), fill="#A63C3C")
        return
    px = x + (CELL - image.width) // 2
    py = y + (CELL - image.height) // 2
    canvas.paste(image, (px, py))
    draw.text(
        (x + 18, y - LABEL_H + 7),
        label,
        font=_font(26, bold=True),
        fill="#1F3350",
    )


def _build_compare(
    clothing: Path | None,
    model: Path,
    ai_image: Path,
    title: str,
    task,
    issues: list[str],
) -> bytes:
    font_title = _font(34, bold=True)
    font_label = _font(26, bold=True)
    font_status = _font(24, bold=True)
    font_issue = _font(24)
    font_issue_title = _font(28, bold=True)

    top = MARGIN + TITLE_H
    width = MARGIN * 2 + CELL * 3 + GAP * 2
    footer_lines: list[str] = []
    footer_h = 0

    if issues:
        measure = ImageDraw.Draw(Image.new("RGB", (10, 10)))
        max_text_width = width - MARGIN * 2 - 48
        for issue in issues:
            footer_lines.extend(_wrap(measure, "• " + issue, font_issue, max_text_width))
        footer_h = FOOTER_PAD * 2 + 44 + LINE_H * len(footer_lines)

    height = top + LABEL_H + CELL + MARGIN + footer_h
    canvas = Image.new("RGB", (width, height), "#F5F7FB")
    draw = ImageDraw.Draw(canvas)

    status = task["status"]
    status_text = STATUS_LABELS.get(status, status)
    status_color = STATUS_COLORS.get(status, "#60708A")
    badge_w = int(draw.textlength(status_text, font=font_status)) + 34
    badge_x = width - MARGIN - badge_w
    title = _ellipsize(draw, title, font_title, badge_x - MARGIN - 24)
    draw.text((MARGIN, MARGIN), title, font=font_title, fill="#243044")
    draw.rounded_rectangle(
        (badge_x, MARGIN + 2, badge_x + badge_w, MARGIN + 48),
        radius=22,
        fill=status_color,
    )
    draw.text(
        (badge_x + 17, MARGIN + 8),
        status_text,
        font=font_status,
        fill="#FFFFFF",
    )

    labels = ["衣服图", "模特图", "AI图"]
    paths = [clothing, model, ai_image]
    for index, (label, path) in enumerate(zip(labels, paths)):
        x = MARGIN + index * (CELL + GAP)
        if path is None:
            draw.rounded_rectangle(
                (x, top, x + CELL, top + CELL), radius=16,
                fill="#FFFFFF", outline="#DCE5F2", width=3,
            )
            draw.text((x + 24, top + 24), "缺图", font=font_label, fill="#A63C3C")
        else:
            _draw_panel(canvas, (x, top), path, label, draw)

    if issues:
        footer_top = top + LABEL_H + CELL + 18
        draw.rounded_rectangle(
            (MARGIN, footer_top, width - MARGIN, height - MARGIN),
            radius=14,
            fill="#FFF5F5",
            outline="#E7B7B7",
            width=2,
        )
        draw.text(
            (MARGIN + 24, footer_top + 16),
            "质检问题",
            font=font_issue_title,
            fill="#A63C2B",
        )
        y = footer_top + 16 + 44
        for line in footer_lines:
            draw.text(
                (MARGIN + 24, y),
                line,
                font=font_issue,
                fill="#7A2020",
            )
            y += LINE_H

    buffer = BytesIO()
    canvas.save(buffer, format="JPEG", quality=90, optimize=True)
    return buffer.getvalue()


def _readonly_conn(cfg: Config) -> sqlite3.Connection:
    conn = sqlite3.connect(str(cfg.db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _same_stem_tasks(conn, task) -> list:
    """同货号目录、同模特文件名的全部任务，按 id 升序。"""
    if conn is None:
        return [task]
    rows = conn.execute(
        "SELECT id, project, sku, model_path FROM tasks WHERE project=? AND sku=?",
        (task["project"], task["sku"]),
    ).fetchall()
    sku_dir = _sku_dir(task)
    stem = _safe_stem(Path(task["model_path"]).stem)
    group = [
        row for row in rows
        if _sku_dir(row) == sku_dir
        and _safe_stem(Path(row["model_path"]).stem) == stem
    ]
    if not any(row["id"] == task["id"] for row in group):
        group.append(task)
    return sorted(group, key=lambda row: row["id"])


def _output_suffix(conn, task) -> str:
    group = _same_stem_tasks(conn, task)
    if len(group) <= 1:
        return ""
    owner = group[0]["id"]
    return "" if task["id"] == owner else f"_{task['id']}"


def _remove_review_outputs(ai_dir: Path, name: str) -> list[Path]:
    review_dir = ai_dir / REVIEW_DIR
    if not review_dir.is_dir():
        return []
    removed: list[Path] = []
    for path in list(review_dir.iterdir()):
        if not path.is_file():
            continue
        if (
            path.name.startswith(f"{name}_AI.")
            or path.name in {f"{name}_对比.jpg", f"{name}_对比_待审核.jpg"}
        ):
            try:
                path.unlink()
                removed.append(path)
            except OSError:
                log.warning("删除旧待审核文件失败: %s", path)
    return removed


def _remove_old_review_compare(ai_dir: Path, name: str) -> None:
    old = ai_dir / REVIEW_DIR / f"{name}_对比_待审核.jpg"
    if old.is_file():
        try:
            old.unlink()
        except OSError:
            log.warning("删除旧命名对比图失败: %s", old)


def save_generated_image(
    cfg: Config,
    task,
    image_path,
    conn=None,
) -> str:
    """图片一生成成功就复制到人工审核，不等待质检状态。"""
    if not cfg.local_export:
        return "skipped"
    source = Path(image_path)
    if not source.is_file():
        return "no_image"
    sku_dir = _sku_dir(task)
    review_dir = sku_dir / AI_DIR / REVIEW_DIR
    stem = _safe_stem(Path(task["model_path"]).stem)
    name = f"{stem}{_output_suffix(conn, task)}"
    target = review_dir / f"{name}_AI{source.suffix or '.jpg'}"
    if source.resolve() == target.resolve():
        return "saved"
    review_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return "saved"


def export_task(
    cfg: Config,
    task,
    conn=None,
    dry_run: bool = False,
) -> str:
    ai_path, historical = _resolve_image(cfg, task)
    if ai_path is None:
        return "no_image"

    sku_dir = _sku_dir(task)
    ai_dir = sku_dir / AI_DIR
    stem = _safe_stem(Path(task["model_path"]).stem)
    suffix = _output_suffix(conn, task)
    name = f"{stem}{suffix}"
    model_path = _source_path(cfg, task["model_path"]) or Path(task["model_path"])
    clothing = _pick_clothing(cfg, task)
    title = f"{_date_path(task, cfg.root)} · {task['sku']} · {model_path.stem}"

    if task["status"] == STATUS_DONE:
        output_dir = ai_dir / SUCCESS_COMPARE_DIR
        ai_target = output_dir / f"{name}_AI{ai_path.suffix or '.jpg'}"
        compare_target = output_dir / f"{name}_对比.jpg"
        result = "done"
    else:
        output_dir = ai_dir / REVIEW_DIR
        ai_target = output_dir / f"{name}_AI{ai_path.suffix or '.jpg'}"
        compare_target = output_dir / f"{name}_对比.jpg"
        result = "review"

    if dry_run:
        print(f"[{result}] {task['id']} -> {ai_target}")
        print(f"[对比图] {task['id']} -> {compare_target}")
        return result

    ai_target.parent.mkdir(parents=True, exist_ok=True)
    if ai_path.resolve() != ai_target.resolve():
        shutil.copy2(ai_path, ai_target)

    if not PIL_AVAILABLE:
        return f"{result}_no_compare"

    compare_target.parent.mkdir(parents=True, exist_ok=True)
    issues = _issue_lines(task, historical) if task["status"] != STATUS_DONE else []
    try:
        with _COMPARE_LOCK:
            payload = _build_compare(clothing, model_path, ai_path, title, task, issues)
        atomic_write(compare_target, payload)
    except Exception:  # noqa: BLE001
        log.exception("对比图失败 task=%s", task["id"])
        return "error"

    if task["status"] == STATUS_DONE:
        _remove_review_outputs(ai_dir, name)
    else:
        _remove_old_review_compare(ai_dir, name)
    return result


def export_task_by_id(
    cfg: Config,
    task_id: int,
    conn=None,
    dry_run: bool = False,
) -> str:
    own = conn is None
    if own:
        conn = _readonly_conn(cfg)
    try:
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            return "no_image"
        return export_task(cfg, task, conn, dry_run)
    finally:
        if own:
            conn.close()


def export_after_commit(
    cfg: Config,
    conn,
    task_id: int,
    expected_status: str | None = None,
) -> str | None:
    if not cfg.local_export:
        return None
    try:
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task:
            return None
        if task["status"] not in {STATUS_DONE, STATUS_QC_RUNNING, STATUS_REVIEW}:
            return None
        if expected_status and task["status"] != expected_status:
            return None
        return export_task(cfg, task, conn)
    except Exception:  # noqa: BLE001
        log.exception("本地导出失败 task=%s", task_id)
        return "error"


def _status_counts(cfg: Config, conn) -> dict:
    return dict(conn.execute(
        "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
    ).fetchall())


def run_export(
    cfg: Config,
    limit: int = 0,
    dry_run: bool = False,
) -> dict:
    conn = _readonly_conn(cfg)
    try:
        total_tasks = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
        rows = conn.execute(
            "SELECT * FROM tasks ORDER BY project, sku, id"
        ).fetchall()
        rows = rows[:limit] if limit > 0 else rows

        counts = {
            "done": 0, "review": 0, "no_image": 0, "error": 0,
            "done_no_compare": 0, "review_no_compare": 0,
        }
        for task in rows:
            result = export_task(cfg, task, conn, dry_run)
            counts[result] = counts.get(result, 0) + 1
        return {
            "total": total_tasks,
            "processed": len(rows),
            "counts": counts,
            "status_counts": _status_counts(cfg, conn),
        }
    finally:
        conn.close()


def main(argv=None, config_path: str | Path | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="导出 AI 生成结果并生成对比图")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 个任务")
    parser.add_argument("--dry-run", action="store_true", help="只打印，不写文件")
    args = parser.parse_args(argv)

    cfg = load_config(config_path or (Path(__file__).resolve().parent.parent / "config" / "config.json"))
    if not cfg.db_path.is_file():
        print(f"数据库不存在：{cfg.db_path}", file=sys.stderr)
        return 1

    summary = run_export(cfg, args.limit, args.dry_run)
    counts = summary["counts"]
    print("\n导出完成")
    print(f"  任务总数：{summary['total']}")
    print(f"  已完成对比：{counts.get('done', 0) + counts.get('done_no_compare', 0)}")
    print(f"  人工审核：{counts.get('review', 0) + counts.get('review_no_compare', 0)}")
    print(f"  无图跳过：{counts.get('no_image', 0) + summary['total'] - summary['processed']}")
    print(f"  缺少对比图：{counts.get('done_no_compare', 0) + counts.get('review_no_compare', 0)}")
    print(f"  错误：{counts.get('error', 0)}")
    if args.dry_run:
        print("  当前为 dry-run，没有写入文件。")
    return 1 if counts.get("error") else 0


if __name__ == "__main__":
    raise SystemExit(main())
