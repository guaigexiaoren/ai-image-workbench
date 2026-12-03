import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import build_role_tree, make_cfg

from app import api88, db
from app.generate import run_generate
from app.prompts import generate_prompts
from app.scanner import scan_once
from app.util import make_solid_png


class GenerateTest(unittest.TestCase):
    def _setup(self, td):
        base = Path(td)
        root = base / "素材"
        build_role_tree(root)
        cfg = make_cfg(base, root)
        db.init_db(cfg)
        conn = db.connect(cfg)
        scan_once(cfg, conn)
        task = conn.execute("SELECT * FROM tasks ORDER BY id LIMIT 1").fetchone()
        payload, _ = generate_prompts(conn, cfg, task)
        conn.execute(
            "UPDATE tasks SET prompt_json=? WHERE id=?",
            (json.dumps(payload, ensure_ascii=False), task["id"]),
        )
        conn.commit()
        task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
        return cfg, conn, task, payload

    def test_generate_once_with_selected_face(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task, payload = self._setup(td)
            captured = {}

            def fake(conn, cfg, **kwargs):
                captured.update(kwargs)
                return api88.ApiResult(
                    state="succeeded", image=make_solid_png(64, 64), ext="png"
                )

            try:
                with patch("app.generate.api88.paid_chat", side_effect=fake):
                    ok, result, path = run_generate(conn, cfg, task)
                self.assertTrue(ok, result.error)
                self.assertTrue(path and path.exists())
                self.assertEqual(captured["stage"], "generate")
                content = captured["body"]["messages"][0]["content"]
                self.assertEqual(len(content) - 1, len(payload["reference_plan"]))
                config = captured["body"]["extra_body"]["google"]["image_config"]
                self.assertEqual(config["aspect_ratio"], "1:1")
            finally:
                conn.close()

    def test_generate_fails_without_faces(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task, _ = self._setup(td)
            conn.execute("UPDATE tasks SET face_paths='[]', face_path=NULL WHERE id=?", (task["id"],))
            conn.commit()
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            called = []
            try:
                with patch("app.generate.api88.paid_chat", side_effect=lambda *a, **k: called.append(1)):
                    ok, result, path = run_generate(conn, cfg, task)
                self.assertFalse(ok)
                self.assertEqual(called, [])
                self.assertIn("人脸", result.error)
            finally:
                conn.close()

    def test_generate_without_faces_when_skip_face(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task, _ = self._setup(td)
            conn.execute("UPDATE tasks SET face_paths='[]', face_path=NULL WHERE id=?", (task["id"],))
            conn.commit()
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            payload, _ = generate_prompts(conn, cfg, task, skip_face=True)
            conn.execute(
                "UPDATE tasks SET prompt_json=? WHERE id=?",
                (json.dumps(payload, ensure_ascii=False), task["id"]),
            )
            conn.commit()
            task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
            try:
                with patch(
                    "app.generate.api88.paid_chat",
                    return_value=api88.ApiResult(
                        state="succeeded", image=make_solid_png(64, 64), ext="png"
                    ),
                ):
                    ok, result, path = run_generate(conn, cfg, task)
                self.assertTrue(ok, result.error)
                self.assertTrue(path and path.exists())
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
