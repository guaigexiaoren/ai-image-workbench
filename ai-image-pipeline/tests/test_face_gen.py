import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import make_cfg, write_png

from app import api88
from app.face_gen import (
    build_variant_plan, clean_pass, describe_face, face_passed,
    generate_synthetic_face, pick_face_inputs, synth_face_ok,
)


def make_task(model_path):
    return {"id": 1, "model_path": str(model_path), "face_paths": "[]"}


class FaceGenTest(unittest.TestCase):
    def test_pick_face_inputs_side(self):
        faces = [
            "/x/1_正面_a.png", "/x/2_左30_a.png", "/x/3_左45_a.png",
            "/x/4_左60_a.png", "/x/6_右30_a.png", "/x/7_右45_a.png",
            "/x/8_右60_a.png",
        ]
        picked = pick_face_inputs(faces, "/x/7_右45_a.png", "右侧45")
        self.assertEqual(picked[0], "/x/7_右45_a.png")
        self.assertIn("/x/1_正面_a.png", picked)
        self.assertIn("/x/6_右30_a.png", picked)
        self.assertLessEqual(len(picked), 4)
        self.assertEqual(len(set(picked)), len(picked))

    def test_pick_face_inputs_uses_described_angle(self):
        faces = [
            "/x/1_正面_a.png", "/x/2_左30_a.png", "/x/3_左45_a.png",
            "/x/8_右60_a.png",
        ]
        picked = pick_face_inputs(faces, "/x/8_右60_a.png", "左侧30")
        self.assertEqual(picked[0], "/x/2_左30_a.png")
        self.assertIn("/x/8_右60_a.png", picked)
        self.assertIn("/x/1_正面_a.png", picked)

    def test_pick_face_inputs_front(self):
        faces = [
            "/x/1_正面_a.png", "/x/3_左45_a.png", "/x/7_右45_a.png",
        ]
        picked = pick_face_inputs(faces, "/x/1_正面_a.png", "正面")
        self.assertEqual(picked[0], "/x/1_正面_a.png")
        self.assertIn("/x/3_左45_a.png", picked)
        self.assertIn("/x/7_右45_a.png", picked)

    def test_build_variant_plan(self):
        plan = [
            {"path": "/x/model.png", "kind": "model", "label": "底图"},
            {"path": "/x/face.png", "kind": "face", "label": "目标人脸"},
            {"path": "/x/top.png", "kind": "overall", "label": "上装"},
        ]
        out = build_variant_plan(plan, "/x/synth.png", "右侧45", base_path="/x/swap.png")
        self.assertEqual(out[0]["path"], "/x/swap.png")
        self.assertEqual(out[1]["path"], "/x/synth.png")
        self.assertIn("合成", out[1]["label"])
        self.assertEqual(len(out), 3)
        self.assertEqual(plan[1]["path"], "/x/face.png")  # 原 plan 不被修改

    def test_build_variant_plan_rejects_bad_plan(self):
        self.assertEqual(build_variant_plan([], "/x/s.png"), [])

    def test_describe_face_parses_json(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            model = Path(td) / "model.png"
            write_png(model)
            task = make_task(model)
            result = api88.ApiResult(
                state="succeeded",
                text='{"head_angle": "右侧45", "expression": "微笑"}',
            )
            with patch("app.face_gen.api88.paid_chat", return_value=result) as paid:
                desc, call = describe_face(None, cfg, task)
            self.assertEqual(desc["head_angle"], "右侧45")
            self.assertEqual(call.state, "succeeded")
            self.assertEqual(paid.call_args.kwargs["stage"], "pilot_face_describe")
            self.assertEqual(paid.call_args.kwargs["expect"], "text")

    def test_generate_synthetic_face_saves_image(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            model = Path(td) / "model.png"
            ref1 = Path(td) / "1_正面_a.png"
            ref2 = Path(td) / "7_右45_a.png"
            for path in (model, ref1, ref2):
                write_png(path)
            task = make_task(model)
            out = Path(td) / "synth.png"
            result = api88.ApiResult(
                state="succeeded", image=ref1.read_bytes(), ext="png",
            )
            with patch("app.face_gen.api88.paid_chat", return_value=result) as paid:
                path, call = generate_synthetic_face(
                    None, cfg, task, {"head_angle": "右侧45"},
                    [str(ref1), str(ref2)], out,
                )
            self.assertTrue(path.is_file())
            self.assertEqual(call.state, "succeeded")
            self.assertEqual(paid.call_args.kwargs["stage"], "pilot_face_generate")
            self.assertEqual(paid.call_args.kwargs["expect"], "image")

    def test_face_passed(self):
        self.assertTrue(face_passed({"items": {"face_identity": {"verdict": "pass"}}}))
        self.assertFalse(face_passed({"items": {"face_identity": {"verdict": "fail"}}}))
        self.assertFalse(face_passed(None))

    def test_synth_face_ok_strict(self):
        good = {
            "identity_gate": "pass", "overall": "pass",
            "identity_score": 9, "identity_confidence": "high",
            "critical_issues": [], "feature_check": {"face_shape": "same"},
        }
        self.assertTrue(synth_face_ok(good))
        self.assertTrue(synth_face_ok({**good, "identity_score": 7}))
        self.assertFalse(synth_face_ok({**good, "identity_score": 6}))
        self.assertFalse(synth_face_ok({**good, "critical_issues": ["脸型变窄"]}))
        self.assertFalse(synth_face_ok({**good, "feature_check": {"face_shape": "different"}}))
        self.assertFalse(synth_face_ok({**good, "identity_confidence": "low"}))
        self.assertFalse(synth_face_ok(None))

    def test_clean_pass_excludes_pose(self):
        qc = {"items": {
            "face_identity": {"verdict": "pass"},
            "person_identity_pose": {"verdict": "fail"},
            "garment_shape": {"verdict": "pass"},
        }}
        self.assertTrue(clean_pass(qc))
        qc["items"]["garment_shape"]["verdict"] = "fail"
        self.assertFalse(clean_pass(qc))


if __name__ == "__main__":
    unittest.main()
