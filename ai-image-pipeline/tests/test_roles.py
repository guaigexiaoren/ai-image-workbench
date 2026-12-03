import tempfile
import unittest
from pathlib import Path

from helpers import build_role_tree, build_set_tree, make_cfg, write_png

from app.roles import (
    BOTTOM, SET, TOP, check_counts, counts, scan_roles,
)


class RolesTest(unittest.TestCase):
    def test_top_roles(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "素材"
            build_role_tree(root)
            sku = root / "项目A" / TOP / "货号1"
            roles, unknown = scan_roles(sku, TOP)
            self.assertEqual(counts(roles), {"whole": 2, "detail": 5, "total": 7})
            self.assertEqual(unknown, [])
            self.assertTrue(all(r.part == TOP for r in roles))

    def test_set_roles_split_parts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "素材"
            build_set_tree(root)
            sku = root / "项目A" / SET / "货号1"
            roles, unknown = scan_roles(sku, SET)
            self.assertEqual(counts(roles)["whole"], 4)
            self.assertEqual(counts(roles)["detail"], 6)
            self.assertEqual({r.part for r in roles}, {TOP, BOTTOM})
            self.assertEqual(unknown, [])

    def test_unknown_detail_role_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "素材"
            build_role_tree(root)
            sku = root / "项目A" / TOP / "货号1"
            write_png(sku / "衣服图" / "细节" / "奇怪" / "01.png")
            _, unknown = scan_roles(sku, TOP)
            self.assertIn("奇怪", unknown)

    def test_count_gate(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            root = base / "素材"
            build_role_tree(root, details=3)
            cfg = make_cfg(base, root)
            roles, _ = scan_roles(root / "项目A" / TOP / "货号1", TOP)
            errors = check_counts(cfg, roles, model_count=2, face_count=4)
            self.assertIn("detail_too_few", errors)
            self.assertIn("clothing_too_few", errors)


if __name__ == "__main__":
    unittest.main()
