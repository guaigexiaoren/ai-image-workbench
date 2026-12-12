"""上装/下装/套装的文件夹角色扫描。只做路径与角色，不调用模型。"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path

from .util import is_ignored, list_images, natural_key

TOP = "上装"
BOTTOM = "下装"
SET = "套装"
TASK_TYPES = (TOP, BOTTOM, SET)

FACE_DIR = "人脸图"
MODEL_DIR = "模特图"
CLOTHING_DIR = "衣服图"
WHOLE_DIR = "整体"
DETAIL_DIR = "细节"
AI_DIR = "AI成品"
PAUSE_FILE = "_暂缓.txt"

DETAIL_ROLES = (
    "领口", "门襟", "袖口", "下摆", "肩部",
    "腰头", "裤脚", "裆部", "侧缝", "后袋",
    "口袋", "拉链", "纽扣", "图案", "走线", "面料",
)
DETAIL_ALIASES = {"裤头": "腰头"}
DETAIL_PRIORITY = {name: i for i, name in enumerate(DETAIL_ROLES)}


@dataclass
class RoleImage:
    task_type: str
    part: str          # 上装/下装/无
    group: str         # 整体/细节
    role: str          # 正面/背面/领口...
    path: str
    sha256: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _whole_role(path: Path, index: int) -> str:
    name = path.stem
    if "正面" in name or "front" in name.lower():
        return "正面"
    if "背面" in name or "back" in name.lower():
        return "背面"
    return f"整体{index}"


def _scan_part(base: Path, task_type: str, part: str) -> tuple[list[RoleImage], list[str]]:
    """读 整体/ 和 细节/<角色>/；返回角色图片和未知目录名。"""
    roles: list[RoleImage] = []
    unknown: list[str] = []
    if not base.is_dir():
        return roles, unknown

    whole_dir = base / WHOLE_DIR
    for idx, path in enumerate(list_images(whole_dir), start=1):
        roles.append(RoleImage(task_type, part, "整体", _whole_role(path, idx), str(path)))

    detail_root = base / DETAIL_DIR
    if detail_root.is_dir():
        # 细节根目录下直接放的图片：不丢，标为“其他”
        for idx, path in enumerate(list_images(detail_root), start=1):
            roles.append(RoleImage(task_type, part, "细节", f"其他{idx}", str(path)))
        for child in sorted(detail_root.iterdir(), key=lambda p: natural_key(p.name)):
            if not child.is_dir() or is_ignored(child.name):
                continue
            role = DETAIL_ALIASES.get(child.name, child.name)
            if role not in DETAIL_ROLES:
                unknown.append(child.name)
                continue
            for path in list_images(child):
                roles.append(RoleImage(task_type, part, "细节", role, str(path)))
    return roles, unknown


def balance_details(details: list[dict], limit: int, parts: list[str]) -> list[dict]:
    """按 part 轮询取细节，避免套装的某一边被另一边挤掉。"""
    if limit <= 0:
        return []
    groups: dict[str, list[dict]] = {}
    for item in details:
        groups.setdefault(item.get("part") or "", []).append(item)
    for items in groups.values():
        items.sort(key=lambda r: (DETAIL_PRIORITY.get(r.get("role"), 99), r.get("path", "")))
    order = [p for p in parts if groups.get(p)]
    order += [p for p in groups if p not in order]
    picked: list[dict] = []
    while len(picked) < limit:
        progressed = False
        for part in order:
            if groups[part]:
                picked.append(groups[part].pop(0))
                progressed = True
                if len(picked) >= limit:
                    break
        if not progressed:
            break
    return picked


def scan_roles(sku_dir: Path, task_type: str) -> tuple[list[RoleImage], list[str]]:
    """扫描一个货号文件夹的 衣服图/。"""
    base = sku_dir / CLOTHING_DIR
    unknown: list[str] = []
    roles: list[RoleImage] = []

    if task_type == SET:
        has_parts = any((base / part).is_dir() for part in (TOP, BOTTOM))
        if has_parts:
            for part in (TOP, BOTTOM):
                part_dir = base / part
                if part_dir.is_dir():
                    got, bad = _scan_part(part_dir, task_type, part)
                    roles.extend(got)
                    unknown.extend(f"{part}/{name}" for name in bad)
        else:
            # 兼容：套装没有分上装/下装时，整体当一套处理，提示词让分析模型判断
            got, bad = _scan_part(base, task_type, "无")
            roles.extend(got)
            unknown.extend(bad)
            unknown.append("套装未分上装/下装")
    else:
        got, bad = _scan_part(base, task_type, task_type)
        roles.extend(got)
        unknown.extend(bad)
        # 上装/下装文件夹里出现 上装/下装 子目录，说明放错层
        for wrong in (TOP, BOTTOM):
            if (base / wrong).is_dir():
                unknown.append(f"多余目录:{wrong}")

    return roles, unknown


def counts(roles: list[RoleImage]) -> dict:
    whole = sum(1 for r in roles if r.group == "整体")
    detail = sum(1 for r in roles if r.group == "细节")
    return {"whole": whole, "detail": detail, "total": len(roles)}


def check_counts(cfg, roles: list[RoleImage], model_count: int, face_count: int) -> list[str]:
    """返回不足项；空列表表示可以开始。"""
    c = counts(roles)
    errors: list[str] = []
    if model_count < cfg.min_model_images:
        errors.append("model_too_few")
    if c["whole"] < cfg.min_whole_images:
        errors.append("whole_missing")
    if c["detail"] < cfg.min_detail_images:
        errors.append("detail_too_few")
    if c["total"] < cfg.min_clothing_images:
        errors.append("clothing_too_few")
    if not getattr(cfg, "no_face", False) and face_count < cfg.min_face_images:
        errors.append("face_too_few")
    return errors


def sort_roles(roles: list[RoleImage]) -> list[RoleImage]:
    """整体优先、正面/背面、细节按角色优先级、同角色自然序。"""
    def key(r: RoleImage):
        group = 0 if r.group == "整体" else 1
        whole = 0 if r.role in ("正面", "背面") else 1
        detail = DETAIL_PRIORITY.get(r.role, 99)
        return (group, whole, detail, natural_key(Path(r.path).name))

    return sorted(roles, key=key)


def model_images(sku_dir: Path) -> list[Path]:
    """模特图只读顶层；模特图/备选/ 子目录会被忽略。"""
    return list_images(sku_dir / MODEL_DIR)
