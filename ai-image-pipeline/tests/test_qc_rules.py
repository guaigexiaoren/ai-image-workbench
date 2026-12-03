import json
import tempfile
import unittest
from pathlib import Path

from helpers import PROJECT_ROOT, write_png  # noqa: F401
from app.qc import QC_ITEMS, aggregate, apply_hard_checks, parse_qc_json


def make_qc(verdicts=None, blocking=None) -> dict:
    verdicts = verdicts or {}
    return {
        "items": {
            name: {
                "verdict": verdicts.get(name, "pass"),
                "severity": 1, "reason": "", "evidence": "",
            }
            for name in QC_ITEMS
        },
        "overall": "pass",
        "blocking_issues": blocking or [],
        "retry_advice": "",
    }


class QcRulesTest(unittest.TestCase):
    def test_parse_valid(self):
        qc = parse_qc_json(json.dumps(make_qc()))
        self.assertIsNotNone(qc)

    def test_parse_missing_item(self):
        data = make_qc()
        data["items"].pop("lighting")
        self.assertIsNone(parse_qc_json(json.dumps(data)))

    def test_parse_invalid_verdict(self):
        data = make_qc()
        data["items"]["background"]["verdict"] = "maybe"
        self.assertIsNone(parse_qc_json(json.dumps(data)))

    def test_aggregate(self):
        self.assertEqual(aggregate(make_qc()), "pass")
        self.assertEqual(aggregate(make_qc({"garment_details": "fail"})), "fail")
        self.assertEqual(aggregate(make_qc({"lighting": "uncertain"})), "uncertain")
        self.assertEqual(
            aggregate(make_qc({"lighting": "uncertain", "background": "fail"})), "fail"
        )

    def test_blocking_issue_forces_fail(self):
        qc = make_qc(blocking=[{"item": "garment_details", "detail": "纽扣数量不对", "severity": 3}])
        checked = apply_hard_checks(qc, None, None)
        self.assertEqual(checked["items"]["garment_details"]["verdict"], "fail")
        self.assertEqual(aggregate(checked), "fail")

    def test_aspect_uses_nearest_standard_ratio(self):
        with tempfile.TemporaryDirectory() as td:
            model = Path(td) / "model.png"
            out_ok = Path(td) / "ok.png"
            out_bad = Path(td) / "bad.png"
            write_png(model, 750, 1070)       # 0.701，最接近 2:3
            write_png(out_ok, 1696, 2528)     # 0.671，就是 2:3
            write_png(out_bad, 1000, 750)     # 4:3
            ok = apply_hard_checks(make_qc(), str(out_ok), str(model))
            self.assertEqual(ok["items"]["person_identity_pose"]["verdict"], "pass")
            bad = apply_hard_checks(make_qc(), str(out_bad), str(model))
            self.assertEqual(bad["items"]["person_identity_pose"]["verdict"], "fail")


if __name__ == "__main__":
    unittest.main()
