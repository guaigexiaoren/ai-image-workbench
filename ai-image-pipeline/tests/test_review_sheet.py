import json
import tempfile
import unittest
from pathlib import Path

from helpers import make_cfg, write_png

from app.review_sheet import build_sheet, qc_lines, select_clothing, select_face
from app.roles import BOTTOM, SET, TOP

QC_NAMES = [
    "person_identity_pose", "outfit_match", "background", "garment_shape",
    "garment_details", "wearing_logic", "lighting", "face_identity",
]
NO_FACE_NAMES = QC_NAMES[:-1]


def make_qc(verdicts):
    return {"items": {
        name: {"verdict": verdicts.get(name, "pass"), "severity": 2, "reason": f"{name} 原因"}
        for name in QC_NAMES
    }, "overall": "fail" if "fail" in verdicts.values() else "pass"}


def make_task(base: Path, *, overall="pass", skip_face=False, status="NEEDS_REVIEW",
              task_type=TOP, qc=None):
    model = base / "model.png"
    final = base / "final.png"
    face = base / "face.png"
    top = base / "top.png"
    bottom = base / "bottom.png"
    write_png(model, 80, 120)
    write_png(final, 90, 120)
    write_png(face, 64, 64, (230, 200, 180))
    write_png(top, 80, 100, (40, 80, 160))
    write_png(bottom, 80, 100, (40, 80, 160))
    roles = [
        {"part": TOP, "group": "整体", "role": "正面", "path": str(top)},
        {"part": TOP, "group": "细节", "role": "领口", "path": str(top)},
    ]
    if task_type == SET:
        roles.append({"part": BOTTOM, "group": "整体", "role": "正面", "path": str(bottom)})
    names = NO_FACE_NAMES if skip_face else QC_NAMES
    qc = qc or {"items": {n: {"verdict": "pass", "severity": 1, "reason": ""} for n in names},
                "overall": overall}
    return {
        "id": 1, "task_key": "abcdef123456", "project": "项目A", "sku": "货号1",
        "task_type": task_type, "status": status, "qc_overall": overall,
        "model_path": str(model), "final_path": str(final),
        "face_path": str(face), "face_paths": json.dumps([str(face)]),
        "clothing_paths": json.dumps([str(top)]),
        "clothing_roles": json.dumps(roles, ensure_ascii=False),
        "prompt_json": json.dumps({
            "generation_face": str(face), "face_view": "正面", "skip_face": skip_face,
        }, ensure_ascii=False),
        "qc_json": json.dumps(qc, ensure_ascii=False),
    }


class ReviewSheetTest(unittest.TestCase):
    def test_pass_sheet_size_and_border(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td))
            out = Path(td) / "sheet.png"
            build_sheet(task, out)
            self.assertTrue(out.exists())
            from PIL import Image
            with Image.open(out) as img:
                self.assertEqual(img.size, (1800, 1100))
                self.assertEqual(img.getpixel((1211, 300)), (190, 190, 190))

    def test_jpg_output(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td))
            out = Path(td) / "sheet.jpg"
            build_sheet(task, out)
            from PIL import Image
            with Image.open(out) as img:
                self.assertEqual(img.format, "JPEG")
                self.assertEqual(img.size, (1800, 1100))

    def test_fail_sheet_red_border(self):
        with tempfile.TemporaryDirectory() as td:
            qc = {
                "items": {n: {"verdict": "pass", "severity": 1, "reason": ""} for n in QC_NAMES},
                "overall": "fail",
            }
            qc["items"]["face_identity"] = {"verdict": "fail", "severity": 3, "reason": "未换脸"}
            task = make_task(Path(td), overall="fail", qc=qc)
            out = Path(td) / "sheet.png"
            build_sheet(task, out)
            from PIL import Image
            with Image.open(out) as img:
                self.assertEqual(img.getpixel((1211, 300)), (190, 30, 30))

    def test_uncertain_sheet_yellow_border(self):
        with tempfile.TemporaryDirectory() as td:
            qc = {
                "items": {n: {"verdict": "uncertain", "severity": 1, "reason": "看不清"} for n in QC_NAMES},
                "overall": "uncertain",
            }
            task = make_task(Path(td), overall="uncertain", qc=qc)
            out = Path(td) / "sheet.png"
            build_sheet(task, out)
            from PIL import Image
            with Image.open(out) as img:
                self.assertEqual(img.getpixel((1211, 300)), (180, 110, 0))

    def test_no_face_sheet(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td), skip_face=True)
            out = Path(td) / "sheet.png"
            build_sheet(task, out)
            self.assertTrue(out.exists())

    def test_missing_final_still_saves(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td))
            task["final_path"] = str(Path(td) / "nope.png")
            out = Path(td) / "sheet.png"
            build_sheet(task, out)
            self.assertTrue(out.exists())

    def test_qc_lines_pass_and_no_face_count(self):
        pass_qc = {"items": {n: {"verdict": "pass", "severity": 1} for n in QC_NAMES}}
        self.assertEqual(qc_lines(pass_qc, "pass", False)[1], ["√ 质检通过（8/8）"])
        no_face = {"items": {n: {"verdict": "pass", "severity": 1} for n in NO_FACE_NAMES}}
        self.assertEqual(qc_lines(no_face, "pass", True)[1], ["√ 质检通过（7/7）"])

    def test_no_face_sheet_counts_seven_even_with_injected_face(self):
        qc = {"items": {n: {"verdict": "pass", "severity": 1} for n in QC_NAMES}}
        self.assertEqual(qc_lines(qc, "pass", True)[1], ["√ 质检通过（7/7）"])

    def test_qc_lines_fail_limit(self):
        qc = {"items": {n: {"verdict": "fail", "severity": 2, "reason": "问题"} for n in QC_NAMES}}
        self.assertEqual(qc_lines(qc, "fail", False)[0], "fail")
        self.assertIn("还有 4 项问题", qc_lines(qc, "fail", False)[1][-1])

    def test_manual_pass_keeps_original_issues(self):
        qc = {"items": {n: {"verdict": "pass", "severity": 1} for n in QC_NAMES}}
        qc["items"]["face_identity"] = {"verdict": "fail", "severity": 3, "reason": "原脸"}
        status, lines, _ = qc_lines(qc, "manual_pass", False)
        self.assertEqual(status, "manual_pass")
        self.assertEqual(lines[0], "√ 人工通过")
        self.assertIn("原质检问题 1 项", lines[1])

    def test_face_and_clothing_selection(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td), task_type=SET)
            prompts = json.loads(task["prompt_json"])
            face, note = select_face(task, prompts)
            self.assertTrue(face and face.exists())
            self.assertIn("本次选用", note)
            clothes = select_clothing(task)
            self.assertEqual(len(clothes), 2)
            self.assertEqual([part for _, part in clothes], ["上装正面整体图", "下装正面整体图"])

    def test_no_face_selection(self):
        with tempfile.TemporaryDirectory() as td:
            task = make_task(Path(td), skip_face=True)
            prompts = json.loads(task["prompt_json"])
            face, note = select_face(task, prompts)
            self.assertIsNone(face)
            self.assertIn("不换脸", note)


if __name__ == "__main__":
    unittest.main()
