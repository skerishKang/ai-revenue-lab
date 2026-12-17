"""Contract for the split KAgent CI jobs.

The Windows job used to approach the 10 minute timeout. The workflow now
splits the unittest suite and the pytest-style suite into separate matrix
jobs on the same OS list, and a dedicated proof job checks the combined
exact-once coverage. These assertions keep every execution phase behind
exactly one suite branch and keep the timeout limits from being raised.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "validate-b54-kagent.yml"


def _text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def _step_block(text: str, step_name: str) -> str:
    marker = f"      - name: {step_name}\n"
    if text.count(marker) != 1:
        raise AssertionError(f"expected exactly one step named {step_name!r}")
    start = text.index(marker)
    rest = text[start + len(marker):]
    end = rest.find("\n      - name:")
    return rest if end == -1 else rest[:end]


class KAgentWorkflowSplitTests(unittest.TestCase):
    def test_matrix_splits_both_os_jobs_into_two_named_suites(self):
        text = _text()
        self.assertIn(
            "    name: KAgent ${{ matrix.os }} (${{ matrix.suite }})",
            text,
        )
        self.assertIn(
            "        os: [ubuntu-latest, windows-latest]\n"
            "        suite: [unittest, pytest-style]\n",
            text,
        )

    def test_each_test_runner_executes_in_exactly_one_suite_branch(self):
        text = _text()
        unittest_step = _step_block(text, "Run KAgent contract tests")
        self.assertIn("if: ${{ matrix.suite == 'unittest' }}", unittest_step)
        pytest_step = _step_block(text, "Run KAgent pytest-style contract tests")
        self.assertIn("if: ${{ matrix.suite == 'pytest-style' }}", pytest_step)
        self.assertEqual(
            text.count("kagent_parallel_contract_tests.py\""), 1
        )
        self.assertEqual(
            text.count("kagent_pytest_style_contract_tests.py\""), 1
        )

    def test_unittest_only_steps_do_not_run_in_both_suites(self):
        text = _text()
        for step_name in (
            "Run focused Core receipt and image-helper tests",
            "Compile source and tests",
            "Run KAgent contract tests",
        ):
            self.assertIn(
                "if: ${{ matrix.suite == 'unittest' }}",
                _step_block(text, step_name),
                step_name,
            )
        for step_name in (
            "Test the reverse-dependency trigger contract",
            "Warm Node runtime for Node-backed contract tests",
            "Run KAgent pytest-style contract tests",
        ):
            self.assertIn(
                "if: ${{ matrix.suite == 'pytest-style' }}",
                _step_block(text, step_name),
                step_name,
            )

    def test_node_warmup_precedes_the_pytest_style_suite(self):
        text = _text()
        warmup = _step_block(
            text,
            "Warm Node runtime for Node-backed contract tests",
        )
        self.assertIn(
            "node -e \"require('node:fs'); require('node:path'); "
            "require('node:crypto'); require('node:module'); "
            "require('node:events');\"",
            warmup,
        )
        self.assertLess(
            text.index("      - name: Warm Node runtime for Node-backed contract tests"),
            text.index("      - name: Run KAgent pytest-style contract tests"),
        )

    def test_partition_proof_runs_as_its_own_job(self):
        text = _text()
        self.assertIn("  test-partition-proof:\n", text)
        self.assertIn("    name: KAgent test partition proof\n", text)
        proof_step = _step_block(
            text,
            "Prove the split suites cover every test exactly once",
        )
        self.assertIn(
            "python \"$GITHUB_WORKSPACE/.github/scripts/"
            "kagent_test_partition_proof.py\"",
            proof_step,
        )
        self.assertIn(
            "python -I .github/tests/test_kagent_workflow_split.py",
            proof_step,
        )
        proof_job = text[text.index("  test-partition-proof:\n"):]
        proof_job = proof_job[:proof_job.index("  file-size-guard:\n")]
        self.assertIn("          kagent_pytest: 'true'", proof_job)

    def test_timeouts_were_not_raised_and_new_files_trigger_the_workflow(self):
        text = _text()
        timeouts = [int(value) for value in re.findall(r"timeout-minutes: (\d+)", text)]
        self.assertTrue(timeouts)
        self.assertLessEqual(max(timeouts), 10)
        self.assertIn("      - '.github/scripts/kagent_test_partition_proof.py'", text)
        self.assertIn("      - '.github/tests/test_kagent_workflow_split.py'", text)


if __name__ == "__main__":
    unittest.main()
