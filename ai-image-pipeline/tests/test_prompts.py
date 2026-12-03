import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import make_cfg
from test_oneshot import make_task

from app import api88
from app.prompts import append_feedback, generate_prompts, normalize_analysis

ANALYSIS = {
    "garment_keywords": {
        "top": {"category": "短款外套", "colors": ["黑色"], "length": "至臀下"},
        "bottom": {},
    },
    "length_hint": {"top": {"length": "至臀下", "confidence": "high"}, "bottom": {}},
    "risks": [],
}


class PromptsTest(unittest.TestCase):
    def test_normalize_analysis(self):
        self.assertIsNotNone(normalize_analysis(ANALYSIS))
        self.assertIsNone(normalize_analysis({"garment_keywords": []}))
        self.assertIsNone(normalize_analysis("bad"))

    def test_generate_prompts_uses_clothing_only(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            cfg.prompt_mode = "ai"
            task = make_task()
            captured = {}

            def fake(conn, cfg, **kwargs):
                captured.update(kwargs)
                return api88.ApiResult(state="succeeded", text=json.dumps(ANALYSIS, ensure_ascii=False))

            with patch("app.prompts.prepare_image", return_value=(b"x", "image/png")), \
                    patch("app.prompts.api88.paid_chat", side_effect=fake):
                payload, result = generate_prompts(None, cfg, task)

            self.assertEqual(result.state, "succeeded")
            self.assertIn("短款外套", payload["one_shot_prompt"])
            self.assertEqual(payload["garment_keywords"]["top"]["category"], "短款外套")
            self.assertTrue(payload["reference_plan"])
            content = captured["body"]["messages"][0]["content"]
            # 1 段文字 + 最多 9 张服装图；不应带模特/人脸
            self.assertEqual(len(content) - 1, 7)
            self.assertIn("[TASK:GARMENT_ANALYZE]", content[0]["text"])

    def test_append_feedback_writes_one_shot_prompt(self):
        prompt_json = {"one_shot_prompt": "BASE"}
        qc = {
            "items": {"garment_shape": {"verdict": "fail", "reason": "领口错误"}},
            "retry_advice": "修领口",
        }
        updated = append_feedback(prompt_json, qc, note="纽扣要 3 组")
        self.assertTrue(updated["one_shot_prompt"].startswith("BASE"))
        self.assertIn("领口错误", updated["one_shot_prompt"])
        self.assertIn("纽扣要 3 组", updated["one_shot_prompt"])
        # 再追加不会无限叠加旧 marker
        again = append_feedback(updated, qc)
        self.assertEqual(again["one_shot_prompt"].count("上一版被质检拒绝"), 1)


if __name__ == "__main__":
    unittest.main()
