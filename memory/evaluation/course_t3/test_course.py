"""Regression tests for fixed-candidate scoring and trace validation."""
from __future__ import annotations

import unittest

from course import ROOT, comparison, load, report, score
from verify import compare_trace


class ScoringTest(unittest.TestCase):
    def setUp(self):
        self.config = load(ROOT / "config.json")
        self.direct = [
            {"case_id": case, "experience_id": "E01", "relation": relation,
             "filter_ns": 0, "retrieval_ns": 1, "status": "OK", "provided": True,
             "reason": "direct_top1"}
            for case, relation in (("P01", "same_family_cross_design"),
                                   ("P02", "cross_family"), ("B01", "unknown_family"))
        ]
        self.labels = {
            (case, "E01"): {"label": label, "reason": "fixture"}
            for case, label in (("P01", "APPLICABLE"), ("P02", "INAPPLICABLE"), ("B01", "UNKNOWN"))
        }
        self.before = report(score(self.direct, self.direct, self.labels))

    def evaluate(self, **updates):
        rows = [{**row, **updates.get(row["case_id"], {})} for row in self.direct]
        return report(score(rows, self.direct, self.labels))

    def test_preserve_correct_and_reduce_false(self):
        method = self.evaluate(P02={"provided": False}, B01={"provided": False})
        self.assertTrue(comparison(self.before, method, self.config)["passes_benefit_rule"])
        self.assertEqual(2, method["metrics"]["judged_cases"])
        self.assertEqual(1, method["metrics"]["unknown_pairs"])

    def test_reject_all_cannot_win(self):
        method = self.evaluate(**{row["case_id"]: {"provided": False} for row in self.direct})
        self.assertFalse(comparison(self.before, method, self.config)["passes_benefit_rule"])
        self.assertEqual(1, method["metrics"]["missed_applicable"])

    def test_timeout_and_over_budget_cannot_win(self):
        method = self.evaluate(P02={"provided": False, "status": "TIMEOUT"})
        self.assertFalse(comparison(self.before, method, self.config)["passes_benefit_rule"])
        excess = self.config["filter_budget_ms_per_case"] * 10**6 + 1
        method = self.evaluate(P02={"provided": False, "filter_ns": excess})
        self.assertFalse(comparison(self.before, method, self.config)["passes_benefit_rule"])

    def test_cannot_change_top1_or_drop_cases(self):
        with self.assertRaisesRegex(ValueError, "Top-1"):
            self.evaluate(P02={"experience_id": "E02"})
        with self.assertRaisesRegex(ValueError, "cover exactly"):
            score(self.direct[:-1], self.direct, self.labels)


class TraceTest(unittest.TestCase):
    def test_short_trace_is_never_a_pass(self):
        result = compare_trace([["time", "q"], ["1", "0"], ["2", "x"]],
                               b"time,q\n1,0\n", allow_extra=True)
        self.assertEqual("TRACE_ERROR", result["status"])

    def test_wildcard_and_divergence(self):
        result = compare_trace([["time", "q"], ["1", "x"], ["2", "0"]],
                               b"time,q\n1,x\n2,z\n", allow_extra=False)
        self.assertEqual("FUNCTIONAL_FAIL", result["status"])
        self.assertEqual({"signal": "q", "expected": "0", "observed": "z"},
                         result["first_divergence"]["differences"][0])


if __name__ == "__main__":
    unittest.main()
