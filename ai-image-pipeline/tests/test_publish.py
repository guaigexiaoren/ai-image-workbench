import json
import tempfile
import unittest
from pathlib import Path

from helpers import make_cfg, write_png

from app import db
from app.pipeline import publish


class PublishTest(unittest.TestCase):
    def test_publish_to_sku_ai_dir_and_sidecar_qc(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            model = root / "项目A" / "上装" / "货号1" / "模特图" / "01.png"
            write_png(model)
            cfg = make_cfg(base, root)
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                row = db.insert_task(
                    conn, task_key="k1", project="项目A", sku="货号1",
                    model_path=str(model), model_hash="m",
                    face_path=None, face_hash=None,
                    clothing_paths=[], clothing_hashes=[], task_type="上装", clothing_roles=[],
                )
                final = cfg.artifacts_dir / str(row["id"]) / "final_a0.png"
                write_png(final, 64, 64)
                conn.execute(
                    "UPDATE tasks SET final_path=?, qc_json=?, qc_overall='pass' WHERE id=?",
                    (str(final), json.dumps({"overall": "pass"}), row["id"]),
                )
                conn.commit()
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()

                out = publish(cfg, task)
                self.assertIsNotNone(out)
                self.assertEqual(
                    out.parent,
                    root / "项目A" / "上装" / "货号1" / "AI成品" / "成功对比图",
                )
                self.assertEqual(out.name, "01_AI.png")

                sidecar = cfg.run_dir / "published" / "项目A" / "上装" / "货号1" / "01_AI.json"
                self.assertTrue(sidecar.exists())
                self.assertFalse(out.with_suffix(".json").exists())
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                self.assertEqual(meta["qc_overall"], "pass")
                self.assertEqual(meta["sku"], "货号1")
            finally:
                conn.close()

    def test_publish_uses_fresh_qc_override(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            model = root / "项目A" / "上装" / "货号1" / "模特图" / "01.png"
            write_png(model)
            cfg = make_cfg(base, root)
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                row = db.insert_task(
                    conn, task_key="k2", project="项目A", sku="货号1",
                    model_path=str(model), model_hash="m",
                    face_path=None, face_hash=None,
                    clothing_paths=[], clothing_hashes=[], task_type="上装", clothing_roles=[],
                )
                final = cfg.artifacts_dir / str(row["id"]) / "final_a0.png"
                write_png(final, 64, 64)
                conn.execute("UPDATE tasks SET final_path=? WHERE id=?", (str(final), row["id"]))
                conn.commit()
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()

                out = publish(cfg, task, qc_json=json.dumps({"overall": "pass"}), qc_overall="pass")
                meta = json.loads(
                    (cfg.run_dir / "published" / "项目A" / "上装" / "货号1" / "01_AI.json").read_text(encoding="utf-8")
                )
                self.assertEqual(meta["qc_overall"], "pass")
                self.assertEqual(meta["qc"]["overall"], "pass")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
