import json
import tempfile
import unittest
from pathlib import Path

from helpers import build_demo_tree, build_role_tree, build_set_tree, make_cfg, write_png

from app import db
from app.roles import BOTTOM, ITEM, SET, TOP
from app.scanner import scan_once


class ScannerTest(unittest.TestCase):
    def _setup(self, td):
        base = Path(td)
        root = base / "素材"
        build_demo_tree(root)
        cfg = make_cfg(base, root)
        db.init_db(cfg)
        conn = db.connect(cfg)
        return cfg, conn, root

    def test_scan_creates_tasks_and_dedupes(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, root = self._setup(td)
            try:
                first = scan_once(cfg, conn)
                self.assertEqual(first["created"], 2)  # 两张模特图
                second = scan_once(cfg, conn)
                self.assertEqual(second["created"], 0)
                count = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
                self.assertEqual(count, 2)
            finally:
                conn.close()

    def test_ai_output_dir_is_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, root = self._setup(td)
            try:
                scan_once(cfg, conn)
                write_png(root / "项目A" / TOP / "货号1" / "AI成品" / "old.png")
                scan_once(cfg, conn)
                count = conn.execute("SELECT COUNT(*) AS n FROM tasks").fetchone()["n"]
                self.assertEqual(count, 2)
            finally:
                conn.close()

    def test_face_missing_alert(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, root = self._setup(td)
            try:
                for p in (root / "项目A" / "人脸图").iterdir():
                    p.unlink()
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 0)
                alerts = conn.execute(
                    "SELECT * FROM alerts WHERE kind='face_missing'"
                ).fetchall()
                self.assertEqual(len(alerts), 1)
            finally:
                conn.close()

    def test_detail_too_few_does_not_create(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            build_role_tree(root, details=3)
            cfg = make_cfg(base, root)
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 0)
                alerts = conn.execute(
                    "SELECT * FROM alerts WHERE kind='detail_too_few'"
                ).fetchall()
                self.assertEqual(len(alerts), 1)
            finally:
                conn.close()

    def test_records_roles_and_type(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, root = self._setup(td)
            try:
                scan_once(cfg, conn)
                row = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                self.assertEqual(row["task_type"], TOP)
                self.assertEqual(len(json.loads(row["clothing_roles"])), 7)
                self.assertEqual(len(json.loads(row["face_paths"])), 4)
                self.assertEqual(row["generation_mode"], "one_shot")
            finally:
                conn.close()

    def test_top_bottom_set_are_separate_task_groups(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            build_role_tree(root, TOP, "货号1", model_count=2)
            build_role_tree(root, BOTTOM, "货号1", model_count=2)
            build_set_tree(root, "货号1", model_count=1)
            cfg = make_cfg(base, root)
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 5)
                types = {
                    r["task_type"]: r["n"]
                    for r in conn.execute(
                        "SELECT task_type, COUNT(*) AS n FROM tasks GROUP BY task_type"
                    )
                }
                self.assertEqual(types[TOP], 2)
                self.assertEqual(types[BOTTOM], 2)
                self.assertEqual(types[SET], 1)
            finally:
                conn.close()

    def test_pause_file_skips_group(self):
        with tempfile.TemporaryDirectory() as td:
            cfg, conn, root = self._setup(td)
            try:
                (root / "项目A" / TOP / "货号1" / "_暂缓.txt").write_text("暂缓", encoding="utf-8")
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 0)
            finally:
                conn.close()

    def test_flat_clothing_only_without_faces(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            sku_dir = root / "丽霞" / "11.25" / "D27711"
            write_png(sku_dir / "衣服图" / "整体" / "01.png")
            write_png(sku_dir / "模特图" / "01.png")
            cfg = make_cfg(
                base, root, layout="flat", clothing_only=True,
                min_detail_images=0, min_clothing_images=1,
            )
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 1)
                row = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                self.assertEqual(row["task_type"], ITEM)
                self.assertEqual(json.loads(row["face_paths"]), [])
                self.assertIsNone(row["face_path"])
            finally:
                conn.close()

    def test_flat_accepts_garment_files_without_role_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            sku_dir = root / "丽霞" / "11.25" / "D27711"
            write_png(sku_dir / "衣服图" / "衣服.png")
            write_png(sku_dir / "模特图" / "01.png")
            cfg = make_cfg(
                base, root, layout="flat", clothing_only=True,
                min_detail_images=0, min_clothing_images=1,
            )
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                summary = scan_once(cfg, conn)
                self.assertEqual(summary["created"], 1)
                row = conn.execute("SELECT * FROM tasks LIMIT 1").fetchone()
                roles = json.loads(row["clothing_roles"])
                self.assertEqual(len(roles), 1)
                self.assertEqual(roles[0]["group"], "整体")
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
