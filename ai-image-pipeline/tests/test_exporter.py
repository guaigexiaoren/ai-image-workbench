import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import make_cfg, write_png

from app import db, exporter
from app.scanner import scan_once


class ExporterTest(unittest.TestCase):
    def _setup(self, td, status="NEEDS_REVIEW"):
        base = Path(td)
        root = base / "素材"
        sku_dir = root / "丽霞" / "11.25" / "D1"
        write_png(sku_dir / "衣服图" / "整体" / "01.png", 120, 160)
        write_png(sku_dir / "模特图" / "01.png", 120, 160)
        cfg = make_cfg(
            base, root, layout="flat", clothing_only=True,
            min_detail_images=0, min_clothing_images=1,
            local_export=True,
        )
        db.init_db(cfg)
        conn = db.connect(cfg)
        scan_once(cfg, conn)
        task = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
        task_id = task["id"]
        final = cfg.artifacts_dir / str(task_id) / "final_a0.jpg"
        write_png(final, 120, 160)
        published = sku_dir / "AI成品" / "01_AI.jpg"
        write_png(published, 120, 160)
        qc = json.dumps({
            "items": {
                "garment_details": {
                    "verdict": "fail", "severity": 2,
                    "reason": "鞋子换款", "evidence": "",
                }
            },
            "overall": "fail",
            "blocking_issues": [],
            "retry_advice": "保留鞋款",
        }, ensure_ascii=False)
        conn.execute(
            "UPDATE tasks SET status=?, final_path=?, published_path=?, qc_json=? WHERE id=?",
            (status, str(final), str(published) if status == "DONE" else None, qc, task_id),
        )
        conn.commit()
        return cfg, conn, task_id, sku_dir

    def test_review_exports_ai_and_annotated_compare(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td)
            try:
                result = exporter.export_task_by_id(cfg, task_id, conn=conn)
                self.assertEqual(result, "review")
                review = sku_dir / "AI成品" / "人工审核"
                self.assertTrue((review / "01_AI.jpg").exists())
                self.assertTrue((review / "01_对比.jpg").exists())
                self.assertFalse((sku_dir / "AI成品" / "成功对比图" / "01_对比.jpg").exists())
            finally:
                conn.close()

    def test_done_exports_success_compare_and_cleans_review(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td, status="DONE")
            try:
                review = sku_dir / "AI成品" / "人工审核"
                write_png(review / "01_AI.jpg")
                write_png(review / "01_对比.jpg")
                result = exporter.export_task_by_id(cfg, task_id, conn=conn)
                self.assertEqual(result, "done")
                self.assertTrue((sku_dir / "AI成品" / "成功对比图" / "01_AI.jpg").exists())
                self.assertTrue((sku_dir / "AI成品" / "成功对比图" / "01_对比.jpg").exists())
                self.assertFalse((review / "01_AI.jpg").exists())
                self.assertFalse((review / "01_对比.jpg").exists())
            finally:
                conn.close()

    def test_qc_running_is_saved(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td, status="QC_RUNNING")
            try:
                conn.execute("UPDATE tasks SET qc_json=NULL WHERE id=?", (task_id,))
                conn.commit()
                result = exporter.export_task_by_id(cfg, task_id, conn=conn)
                self.assertEqual(result, "review")
                self.assertTrue((sku_dir / "AI成品" / "人工审核" / "01_AI.jpg").exists())
            finally:
                conn.close()

    def test_redo_uses_historical_artifact(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td, status="REDO_QUEUED")
            try:
                conn.execute("UPDATE tasks SET final_path=NULL WHERE id=?", (task_id,))
                conn.commit()
                history = cfg.artifacts_dir / str(task_id) / "final_a1.jpg"
                write_png(history)
                result = exporter.export_task_by_id(cfg, task_id, conn=conn)
                self.assertEqual(result, "review")
                self.assertTrue((sku_dir / "AI成品" / "人工审核" / "01_AI.jpg").exists())
            finally:
                conn.close()

    def test_missing_image_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, _ = self._setup(td, status="REDO_QUEUED")
            try:
                conn.execute("UPDATE tasks SET final_path=NULL WHERE id=?", (task_id,))
                conn.commit()
                for path in (cfg.artifacts_dir / str(task_id)).glob("final_a*.*"):
                    path.unlink()
                self.assertEqual(exporter.export_task_by_id(cfg, task_id, conn=conn), "no_image")
            finally:
                conn.close()

    def test_auto_export_switch_off(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td)
            try:
                cfg.local_export = False
                self.assertIsNone(exporter.export_after_commit(cfg, conn, task_id))
                self.assertFalse((sku_dir / "AI成品" / "人工审核").exists())
            finally:
                conn.close()

    def test_generated_image_is_saved_immediately(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, task_id, sku_dir = self._setup(td)
            try:
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
                image = cfg.artifacts_dir / str(task_id) / "final_a0.jpg"
                self.assertEqual(
                    exporter.save_generated_image(cfg, task, image, conn), "saved"
                )
                review = sku_dir / "AI成品" / "人工审核"
                self.assertTrue((review / "01_AI.jpg").exists())
                self.assertFalse((review / "01_对比.jpg").exists())
            finally:
                conn.close()


class PipelineExportHookTest(unittest.TestCase):
    def test_trans_to_final_status_calls_export(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            sku = root / "丽霞" / "D1"
            write_png(sku / "衣服图" / "整体" / "01.png")
            write_png(sku / "模特图" / "01.png")
            cfg = make_cfg(
                base, root, layout="flat", clothing_only=True,
                min_detail_images=0, min_clothing_images=1, local_export=True,
            )
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                scan_once(cfg, conn)
                task = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                conn.execute(
                    "UPDATE tasks SET status='QC_RUNNING', final_path=? WHERE id=?",
                    (str(cfg.artifacts_dir / str(task["id"]) / "final_a0.jpg"), task["id"]),
                )
                conn.commit()
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
                from app.pipeline import Pipeline
                with patch("app.pipeline.exporter.export_after_commit") as mocked:
                    self.assertTrue(Pipeline(cfg)._trans(conn, task, "DONE", published_path="x"))
                    mocked.assert_called_once()
            finally:
                conn.close()

    def test_trans_to_running_does_not_export(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            sku = root / "丽霞" / "D1"
            write_png(sku / "衣服图" / "整体" / "01.png")
            write_png(sku / "模特图" / "01.png")
            cfg = make_cfg(
                base, root, layout="flat", clothing_only=True,
                min_detail_images=0, min_clothing_images=1, local_export=True,
            )
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                scan_once(cfg, conn)
                task = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                conn.execute("UPDATE tasks SET status='QC_RUNNING' WHERE id=?", (task["id"],))
                conn.commit()
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
                from app.pipeline import Pipeline
                with patch("app.pipeline.exporter.export_after_commit") as mocked:
                    self.assertTrue(Pipeline(cfg)._trans(conn, task, "GENERATE_RUNNING"))
                    mocked.assert_not_called()
            finally:
                conn.close()

    def test_export_exception_does_not_break_transition(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            sku = root / "丽霞" / "D1"
            write_png(sku / "衣服图" / "整体" / "01.png")
            write_png(sku / "模特图" / "01.png")
            cfg = make_cfg(
                base, root, layout="flat", clothing_only=True,
                min_detail_images=0, min_clothing_images=1, local_export=True,
            )
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                scan_once(cfg, conn)
                task = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                conn.execute("UPDATE tasks SET status='QC_RUNNING' WHERE id=?", (task["id"],))
                conn.commit()
                task = conn.execute("SELECT * FROM tasks WHERE id=?", (task["id"],)).fetchone()
                from app.pipeline import Pipeline
                with patch("app.pipeline.exporter.export_after_commit", side_effect=RuntimeError("x")):
                    self.assertTrue(Pipeline(cfg)._trans(conn, task, "DONE", published_path="x"))
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
