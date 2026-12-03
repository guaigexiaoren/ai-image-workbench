import json
import tempfile
import unittest
from pathlib import Path

from helpers import make_cfg

from app.oneshot import build_one_shot_prompt, build_reference_plan
from app.roles import BOTTOM, ITEM, SET, TOP


def make_task(task_type=TOP, faces=4, details=5):
    roles = [
        {"task_type": task_type, "part": TOP, "group": "整体", "role": "正面", "path": "/x/top-front.png", "sha256": "h1"},
        {"task_type": task_type, "part": TOP, "group": "整体", "role": "背面", "path": "/x/top-back.png", "sha256": "h2"},
    ]
    for name in ("领口", "袖口", "口袋", "拉链", "图案", "面料")[:details]:
        roles.append({
            "task_type": task_type, "part": TOP, "group": "细节", "role": name,
            "path": f"/x/{name}.png", "sha256": f"d{name}",
        })
    if task_type == SET:
        roles.extend([
            {"task_type": task_type, "part": BOTTOM, "group": "整体", "role": "正面", "path": "/x/bot-front.png", "sha256": "b1"},
            {"task_type": task_type, "part": BOTTOM, "group": "整体", "role": "背面", "path": "/x/bot-back.png", "sha256": "b2"},
        ])
    face_paths = [f"/x/face{i}.png" for i in range(1, faces + 1)]
    return {
        "id": 1, "attempt": 0, "task_type": task_type,
        "model_path": "/x/model.png",
        "clothing_roles": json.dumps(roles, ensure_ascii=False),
        "face_paths": json.dumps(face_paths),
        "face_path": face_paths[0] if face_paths else "",
    }


class OneShotTest(unittest.TestCase):
    def test_plan_order_model_face_clothing(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task()
            plan = build_reference_plan(cfg, task)
            self.assertTrue(plan)
            kinds = [x["kind"] for x in plan]
            self.assertEqual(kinds[:2], ["model", "face"])
            self.assertEqual(kinds[2:4], ["overall", "overall"])
            self.assertEqual([x for x in kinds if x == "face"], ["face"])
            self.assertEqual(plan[1]["path"], "/x/face1.png")
            self.assertLessEqual(len(plan), cfg.max_one_shot_refs)

    def test_plan_uses_selected_face(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task(faces=7)
            plan = build_reference_plan(cfg, task, generation_face="/x/face4.png", face_view="左侧")
            faces = [x for x in plan if x["kind"] == "face"]
            self.assertEqual(len(faces), 1)
            self.assertEqual(faces[0]["path"], "/x/face4.png")
            self.assertIn("左侧", faces[0]["label"])
            self.assertLessEqual(len(plan), 14)

    def test_prompt_contains_task_keywords_and_length(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task()
            plan = build_reference_plan(cfg, task)
            analysis = {
                "garment_keywords": {
                    "top": {"category": "短款外套", "colors": ["黑色"], "collar": "圆领包边"},
                    "bottom": {},
                },
                "length_hint": {"top": {"length": "至臀下"}, "bottom": {}},
            }
            prompt = build_one_shot_prompt(task, plan, analysis)
            self.assertIn("上装", prompt)
            self.assertIn("短款外套", prompt)
            self.assertIn("至臀下", prompt)
            self.assertIn("图1 = 底图", prompt)
            self.assertIn("图2 = 目标人脸", prompt)
            self.assertIn("图3 = 上装正面整体图", prompt)

    def test_set_prompt_mentions_both_parts(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task(task_type=SET)
            plan = build_reference_plan(cfg, task)
            prompt = build_one_shot_prompt(task, plan, {"garment_keywords": {}, "length_hint": {}})
            self.assertIn("上装和下装", prompt)

    def test_plan_and_prompt_skip_face(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task(faces=0)
            plan = build_reference_plan(cfg, task, skip_face=True)
            self.assertTrue(plan)
            self.assertEqual(plan[0]["kind"], "model")
            self.assertFalse(any(x["kind"] == "face" for x in plan))
            prompt = build_one_shot_prompt(
                task, plan, {"garment_keywords": {}, "length_hint": {}}, skip_face=True
            )
            self.assertIn("不需要换脸", prompt)
            self.assertIn("图2 及之后", prompt)
            self.assertNotIn("图2 = 目标人脸", prompt)
            self.assertNotIn("把图2 的人脸身份", prompt)

    def test_item_prompt_replaces_only_one_garment(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            task = make_task(faces=0)
            task["task_type"] = ITEM
            task["clothing_roles"] = json.dumps([
                {"task_type": ITEM, "part": ITEM, "group": "整体", "role": "正面",
                 "path": "/x/item-front.png", "sha256": "i1"},
                {"task_type": ITEM, "part": ITEM, "group": "细节", "role": "纽扣",
                 "path": "/x/item-button.png", "sha256": "i2"},
            ], ensure_ascii=False)
            plan = build_reference_plan(cfg, task, skip_face=True)
            self.assertEqual([x["kind"] for x in plan], ["model", "overall", "detail"])
            prompt = build_one_shot_prompt(
                task, plan, {"garment_keywords": {}, "length_hint": {}}, skip_face=True
            )
            self.assertIn("那一件衣服", prompt)
            self.assertIn("图2 = 整体图", prompt)
            self.assertIn("图3 = 纽扣细节图", prompt)


if __name__ == "__main__":
    unittest.main()
