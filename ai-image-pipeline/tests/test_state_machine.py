import tempfile
import unittest
from pathlib import Path

from helpers import make_cfg

from app import db
from app.models import (
    DONE, GENERATE_RUNNING, PENDING, PROMPT_RUNNING, QC_RUNNING,
    can_transition, make_task_key, transition,
)


def role(part: str, group: str, name: str, digest: str) -> dict:
    return {"part": part, "group": group, "role": name, "sha256": digest}


class StateMachineTest(unittest.TestCase):
    def test_allowed_transitions(self):
        self.assertTrue(can_transition(PENDING, PROMPT_RUNNING))
        self.assertTrue(can_transition(PROMPT_RUNNING, GENERATE_RUNNING))
        self.assertTrue(can_transition(GENERATE_RUNNING, QC_RUNNING))
        self.assertTrue(can_transition(QC_RUNNING, DONE))
        self.assertFalse(can_transition(DONE, PENDING))
        self.assertFalse(can_transition("ABANDONED", "DONE"))

    def test_task_key_is_order_independent(self):
        r1 = role("上装", "整体", "正面", "h1")
        r2 = role("上装", "细节", "领口", "h2")
        a = make_task_key("项目A", "货号1", "上装", "face", "model", [r2, r1])
        b = make_task_key("项目A", "货号1", "上装", "face", "model", [r1, r2])
        self.assertEqual(a, b)
        c = make_task_key("项目A", "货号1", "上装", "face", "model2", [r1, r2])
        self.assertNotEqual(a, c)
        # 把同一张图从领口移到袖口 -> 新 key
        moved = role("上装", "细节", "袖口", "h2")
        d = make_task_key("项目A", "货号1", "上装", "face", "model", [r1, moved])
        self.assertNotEqual(a, d)
        # 上装 -> 套装 -> 新 key
        e = make_task_key("项目A", "货号1", "套装", "face", "model", [r1, r2])
        self.assertNotEqual(a, e)

    def test_optimistic_lock(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = make_cfg(Path(td))
            db.init_db(cfg)
            conn = db.connect(cfg)
            try:
                row = db.insert_task(
                    conn, task_key="k1", project="p", sku="s",
                    model_path="/x/m.png", model_hash="m",
                    face_path=None, face_hash=None,
                    clothing_paths=["/x/c.png"], clothing_hashes=["c"],
                    task_type="上装", clothing_roles=[],
                )
                conn.commit()
                self.assertTrue(transition(conn, row["id"], PENDING, PROMPT_RUNNING, row["version"]))
                conn.commit()
                self.assertFalse(transition(conn, row["id"], PENDING, PROMPT_RUNNING, row["version"]))
                current = conn.execute("SELECT * FROM tasks WHERE id=?", (row["id"],)).fetchone()
                self.assertEqual(current["status"], PROMPT_RUNNING)
                self.assertEqual(current["version"], 1)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
