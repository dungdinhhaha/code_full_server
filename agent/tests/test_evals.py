"""Kiểm chính cổng đánh giá: cố ý làm hỏng thì cổng phải báo trượt."""
import contextlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import verify
from agent.evals import run as evals


def run_all():
    with tempfile.TemporaryDirectory() as tmp:
        return [evals.grade(code, evals.run_case(code, evals.OfflineProvider(), Path(tmp))) for code in evals.CASES]


class Gate(unittest.TestCase):
    def test_healthy_harness_passes_all_cases(self):
        self.assertEqual(evals.gate(run_all(), None), [])

    def test_weakened_verifier_is_caught(self):
        with mock.patch.object(verify, "service_proven", lambda evidence: True):
            problems = evals.gate(run_all(), None)
        for code in ("E8", "E-stale", "E-http"):
            self.assertTrue(any(p.startswith(code + ":") for p in problems), code)

    def test_removed_warnings_are_caught(self):
        with mock.patch.object(verify, "harness_warnings", lambda evidence: []):
            self.assertTrue(any("E1:" in p for p in evals.gate(run_all(), None)))

    def test_soft_score_drop_is_caught(self):
        results = run_all()
        baseline = evals.aggregate(results)
        for result in results:
            result["soft"]["accept_rate"] = 0.0
        self.assertTrue(any("accept_rate" in p for p in evals.gate(results, baseline)))

    def test_cli_exit_code(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(evals.main(["--baseline", "khong-ton-tai.json"]), 0)


if __name__ == "__main__":
    unittest.main()
