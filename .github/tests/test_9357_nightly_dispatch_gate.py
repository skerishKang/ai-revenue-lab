"""#9357 contract: a manual dispatch never opens the nightly QA issue, and a
dispatch from a branch that the grade-smoke environment does not deploy from is
recorded as skipped rather than failed. A smoke that really runs and fails stays
a failure.
"""

import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CHAT_CI = ROOT / ".github/workflows/b62-padiem-chat-ci.yml"
NIGHTLY_ISSUE = ROOT / ".github/workflows/nightly-qa-failure-issue.yml"

GRADE_IF = ("${{ github.event_name == 'schedule' || "
            "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/main') }}")


def _load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class GradeSmokeBranchGateTest(unittest.TestCase):
    def setUp(self):
        self.job = _load(CHAT_CI)["jobs"]["grade-live-smoke"]

    def test_dispatch_from_a_branch_outside_main_skips_the_grade_smoke(self):
        self.assertEqual(self.job["if"], GRADE_IF)

    def test_a_real_smoke_failure_is_not_tolerated(self):
        self.assertNotIn("continue-on-error", self.job)
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step, step.get("name"))


class NightlyIssueDispatchTest(unittest.TestCase):
    def setUp(self):
        self.condition = _load(NIGHTLY_ISSUE)["jobs"]["file"]["if"]

    def test_manual_dispatch_never_opens_the_issue(self):
        self.assertNotIn("workflow_dispatch", self.condition)

    def test_scheduled_failure_still_opens_the_issue(self):
        self.assertIn("github.event.workflow_run.event == 'schedule'", self.condition)
        self.assertIn("github.event.workflow_run.conclusion == 'failure'", self.condition)


if __name__ == "__main__":
    unittest.main()
