"""A criterion's key is the same in the engine and on the task page (FOR-140 item 5).

The cases, with the key expected of each, are in
``frontend/src/testing/criterionKeys.json``; the frontend's
``PlanBulletedCriterion.test.jsx`` checks ``criterionKey`` in ``Plan.jsx``
on the same table, so the two cannot drift apart.
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from foreman.engine.plan import _norm, check_plan

TABLE = Path(__file__).resolve().parents[1] / "frontend" / "src" / "testing" / "criterionKeys.json"


class CriterionKeyTableTests(unittest.TestCase):
    def test_the_engine_makes_each_key_of_the_table(self) -> None:
        cases = json.loads(TABLE.read_text(encoding="utf-8"))["cases"]
        self.assertGreater(len(cases), 10)
        for case in cases:
            with self.subTest(text=case["text"]):
                self.assertEqual(_norm(case["text"]), case["key"])

    def test_the_table_has_bulleted_and_numbered_criteria(self) -> None:
        texts = [case["text"] for case in json.loads(TABLE.read_text(encoding="utf-8"))["cases"]]
        for start in ("- ", "* ", "1. "):
            self.assertTrue(any(text.startswith(start) for text in texts), start)

    def test_a_bulleted_criterion_is_the_filed_one(self) -> None:
        fields = {
            "summary": "s",
            "criteria": [{"criterion": "1. A blank title is refused", "added": False, "check": "test", "how": "t"}],
            "expected_files": [],
        }
        self.assertEqual(check_plan(fields, filed=["A blank title is refused"]), [])


if __name__ == "__main__":
    unittest.main()
