from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from app.pipeline import evaluate_test_delta
from app.sandbox import TestRunResult, check_deterministic_guardrails


class TestDeltaEvaluation(unittest.TestCase):
    def test_regression_rejected(self):
        before = TestRunResult(passed=False, failing_tests={"test_a (T)"}, output="")
        after = TestRunResult(passed=False, failing_tests={"test_a (T)", "test_b (T)"}, output="")
        ok, msg = evaluate_test_delta(before, after)
        self.assertFalse(ok)
        self.assertIn("Regression", msg)

    def test_baseline_fix_accepted(self):
        before = TestRunResult(passed=False, failing_tests={"test_a (T)", "test_b (T)"}, output="")
        after = TestRunResult(passed=False, failing_tests={"test_b (T)"}, output="")
        ok, msg = evaluate_test_delta(before, after)
        self.assertTrue(ok)
        self.assertIn("Fixed 1 baseline", msg)

    def test_clean_pass_accepted(self):
        before = TestRunResult(passed=True, failing_tests=set(), output="")
        after = TestRunResult(passed=True, failing_tests=set(), output="")
        ok, _ = evaluate_test_delta(before, after)
        self.assertTrue(ok)


class TestDeterministicGuardrails(unittest.TestCase):
    def _init_repo(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="test_guard_"))
        subprocess.run(["git", "init"], cwd=tmp, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "t"], cwd=tmp, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=tmp, check=True, capture_output=True)
        (tmp / "splitbill").mkdir()
        (tmp / "tests").mkdir()
        (tmp / "splitbill" / "core.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        (tmp / "tests" / "test_core.py").write_text(
            "def test_add():\n    assert True\n", encoding="utf-8"
        )
        subprocess.run(["git", "add", "."], cwd=tmp, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "init"], cwd=tmp, check=True, capture_output=True)
        return tmp

    def test_disallowed_path_rejected(self):
        repo = self._init_repo()
        (repo / "README.md").write_text("hacked\n", encoding="utf-8")
        res = check_deterministic_guardrails(repo, allowed_prefixes=("splitbill/", "tests/"), max_diff_lines=60)
        self.assertFalse(res.passed)
        self.assertTrue(any("Disallowed file paths" in r for r in res.reasons))

    def test_deleted_test_rejected(self):
        repo = self._init_repo()
        (repo / "tests" / "test_core.py").write_text("# empty\n", encoding="utf-8")
        res = check_deterministic_guardrails(repo, allowed_prefixes=("splitbill/", "tests/"), max_diff_lines=60)
        self.assertFalse(res.passed)
        self.assertTrue(any("test code removed" in r for r in res.reasons))

    def test_valid_small_fix_accepted(self):
        repo = self._init_repo()
        (repo / "splitbill" / "core.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
        res = check_deterministic_guardrails(repo, allowed_prefixes=("splitbill/", "tests/"), max_diff_lines=60)
        self.assertTrue(res.passed, res.reasons)

    def test_feature_requires_new_test(self):
        repo = self._init_repo()
        (repo / "splitbill" / "core.py").write_text("def add(a, b):\n    return int(a) + int(b)\n", encoding="utf-8")
        res = check_deterministic_guardrails(
            repo,
            allowed_prefixes=("splitbill/", "tests/"),
            max_diff_lines=60,
            require_test_addition=True,
        )
        self.assertFalse(res.passed)
        self.assertTrue(any("must add at least one unit test" in r for r in res.reasons))


if __name__ == "__main__":
    unittest.main()
