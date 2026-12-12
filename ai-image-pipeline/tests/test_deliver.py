import json
import tempfile
import unittest
from pathlib import Path

from helpers import make_cfg, write_png

from app.deliver import deliver_task, save_generated_image
from app.roles import TOP


def make_deliver_task(base: Path, *, overall="pass", status="NEEDS_REVIEW", task_key="abcdef123456"):
    root = base / "素材"
    sku = root / "项目A" / "上装" / "货号1"
    model = sku / "模特图" / "1.png"
    final = base / f"final_{task_key}.png"
    face = base / "face.png"
    garment = base / "garment.png"
    write_png(model, 80, 120)
    write_png(final, 90, 120)
    write_png(face, 64, 64, (230, 200, 180))
    write_png(garment, 80, 100, (40, 80, 160))
    qc = {
        "items": {
            "person_identity_pose": {"verdict": "pass", "severity": 1, "reason": ""},
            "outfit_match": {"verdict": "pass", "severity": 1, "reason": ""},
            "background": {"verdict": "pass", "severity": 1, "reason": ""},
            "garment_shape": {"verdict": "pass", "severity": 1, "reason": ""},
            "garment_details": {"verdict": "pass", "severity": 1, "reason": ""},
            "wearing_logic": {"verdict": "pass", "severity": 1, "reason": ""},
            "lighting": {"verdict": "pass", "severity": 1, "reason": ""},
            "face_identity": {"verdict": "pass", "severity": 1, "reason": ""},
        },
        "overall": overall,
    }
    if overall in ("fail", "manual_pass"):
        qc["items"]["face_identity"] = {"verdict": "fail", "severity": 3, "reason": "未换脸"}
    return {
        "id": 1, "task_key": task_key, "project": "项目A", "sku": "货号1",
        "task_type": TOP, "status": status, "qc_overall": overall,
        "model_path": str(model), "final_path": str(final),
        "face_path": str(face), "face_paths": json.dumps([str(face)]),
        "clothing_paths": json.dumps([str(garment)]),
        "clothing_roles": json.dumps([
            {"part": TOP, "group": "整体", "role": "正面", "path": str(garment)},
        ], ensure_ascii=False),
        "prompt_json": json.dumps({
            "generation_face": str(face), "face_view": "正面", "skip_face": False,
        }, ensure_ascii=False),
        "qc_json": json.dumps(qc, ensure_ascii=False),
        "published_path": None,
        "garment_keywords": "{}", "length_hint": "{}",
        "generation_mode": "one_shot", "prompt_version": "one_shot_v1",
    }


class DeliverTest(unittest.TestCase):
    def test_generated_saves_only_review_ai(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base)
            save_generated_image(cfg, None, task, task["final_path"])
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertTrue((ai_dir / "人工审核" / "1_AI.png").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_对比.jpg").exists())
            self.assertFalse((ai_dir / "成功对比图" / "1_AI.png").exists())

    def test_pass_moves_to_success(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base)
            save_generated_image(cfg, None, task, task["final_path"])
            deliver_task(cfg, None, task, force=True)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertTrue((ai_dir / "成功对比图" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "成功对比图" / "1_对比.jpg").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_AI.png").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_对比.jpg").exists())

    def test_fail_writes_only_review_dir(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base, overall="fail")
            deliver_task(cfg, None, task, force=True)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertFalse((ai_dir / "成功对比图" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "人工审核" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "人工审核" / "1_对比.jpg").exists())

    def test_uncertain_writes_review_dir(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base, overall="uncertain")
            deliver_task(cfg, None, task, force=True)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertTrue((ai_dir / "人工审核" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "人工审核" / "1_对比.jpg").exists())

    def test_manual_pass_moves_to_success(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base, overall="manual_pass", status="DONE")
            deliver_task(cfg, None, task, force=True, approved_by="web")
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertTrue((ai_dir / "成功对比图" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "成功对比图" / "1_对比.jpg").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_AI.png").exists())

    def test_manual_approve_moves_review_to_success(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base, overall="fail")
            deliver_task(cfg, None, task, force=True)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertTrue((ai_dir / "人工审核" / "1_AI.png").exists())
            task["status"] = "DONE"
            task["qc_overall"] = "manual_pass"
            deliver_task(cfg, None, task, force=True, approved_by="web")
            self.assertTrue((ai_dir / "成功对比图" / "1_AI.png").exists())
            self.assertTrue((ai_dir / "成功对比图" / "1_对比.jpg").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_AI.png").exists())
            self.assertFalse((ai_dir / "人工审核" / "1_对比.jpg").exists())

    def test_idempotent_and_collision(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base, overall="fail", task_key="aaaaaa123456")
            deliver_task(cfg, None, task, force=True)
            second = deliver_task(cfg, None, task)
            self.assertTrue(second.get("skipped"))
            other = make_deliver_task(base, overall="fail", task_key="bbbbbb123456")
            other["id"] = 2
            deliver_task(cfg, None, other, force=True)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品" / "人工审核"
            self.assertTrue((ai_dir / "1_AI_bbbbbb.png").exists())
            self.assertTrue((ai_dir / "1_对比_bbbbbb.jpg").exists())

    def test_nas_mirror_success(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            cfg.nas_dir = str(base / "nas")
            task = make_deliver_task(base)
            deliver_task(cfg, None, task, force=True)
            nas = base / "nas" / "项目A" / "上装" / "货号1" / "AI成品" / "成功对比图"
            self.assertTrue((nas / "1_AI.png").exists())
            self.assertTrue((nas / "1_对比.jpg").exists())

    def test_dry_run_no_files(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base)
            result = deliver_task(cfg, None, task, dry_run=True)
            self.assertTrue(result.get("dry_run"))
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            self.assertFalse((ai_dir / "成功对比图" / "1_AI.png").exists())

    def test_legacy_backup_and_cleanup(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cfg = make_cfg(base)
            task = make_deliver_task(base)
            ai_dir = Path(task["model_path"]).parent.parent / "AI成品"
            old_root = ai_dir / "1_AI.png"
            old_sheet = ai_dir / "人工审核" / "审核_1_人脸衣服模特AI.png"
            write_png(old_root, 10, 10)
            write_png(old_sheet, 10, 10)
            deliver_task(cfg, None, task, force=True, clean_legacy=True)
            self.assertFalse(old_root.exists())
            self.assertFalse(old_sheet.exists())
            backups = list((cfg.run_dir / "backup" / "legacy_delivery").rglob("*"))
            self.assertTrue(any(p.name == "1_AI.png" for p in backups))
            self.assertTrue(any(p.name == "审核_1_人脸衣服模特AI.png" for p in backups))


if __name__ == "__main__":
    unittest.main()
