"""#9797 contract: the nightly Chat browser-test workflow runs every
Playwright browser test in apps/padiem-chat/tests once a night on main only,
sharded four ways on GitHub-hosted runners, exactly once (no retries, no
skipping), and reports onto one reused fixed-title issue.
"""
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/b62-chat-browser-nightly.yml"
TITLE = "[CI] 야간 Chat 브라우저 시험 실패"


def _load():
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def _triggers(data):
    return data.get("on", data.get(True))


class NightlyChatBrowserTriggerTest(unittest.TestCase):
    def setUp(self):
        self.data = _load()
        self.triggers = _triggers(self.data)

    def test_runs_once_a_night_in_the_kst_small_hours(self):
        self.assertEqual(self.triggers["schedule"], [{"cron": "0 19 * * *"}])

    def test_manual_dispatch_only_no_pr_or_push_trigger(self):
        self.assertIn("workflow_dispatch", self.triggers)
        self.assertNotIn("pull_request", self.triggers)
        self.assertNotIn("push", self.triggers)

    def test_nightly_runs_never_cancel_each_other(self):
        concurrency = self.data["concurrency"]
        self.assertEqual(concurrency["group"], "b62-chat-browser-nightly")
        self.assertIs(concurrency["cancel-in-progress"], False)


class NightlyChatBrowserShardTest(unittest.TestCase):
    def setUp(self):
        self.data = _load()
        self.job = self.data["jobs"]["browser-tests"]
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_main_only_on_github_hosted_runners(self):
        self.assertIn("refs/heads/main", self.job["if"])
        self.assertEqual(self.job["runs-on"], "ubuntu-24.04")
        self.assertNotIn("self-hosted", self.text)

    def test_four_shards_fail_fast_off(self):
        matrix = self.job["strategy"]["matrix"]
        self.assertEqual(matrix["shard"], [0, 1, 2, 3])
        self.assertIs(self.job["strategy"]["fail-fast"], False)

    def test_playwright_and_chromium_are_installed(self):
        self.assertIn("playwright==1.55.0", self.text)
        self.assertIn("install-deps chromium", self.text)
        self.assertIn("install --only-shell chromium", self.text)

    def test_uv_env_is_isolated_before_the_install_step(self):
        steps = self.job["steps"]
        names = [s.get("name", "") for s in steps]
        prep = names.index("Prepare isolated job directories")
        install = names.index("Locked test dependencies and Playwright Chromium")
        self.assertLess(prep, install)
        prep_run = steps[prep]["run"]
        for var in ("UV_PROJECT_ENVIRONMENT", "UV_CACHE_DIR", "PLAYWRIGHT_BROWSERS_PATH"):
            self.assertIn(f'>> "$GITHUB_ENV"', prep_run)
            self.assertIn(var + "=", prep_run)

    def test_every_playwright_test_file_is_selected_and_sharded(self):
        self.assertIn("sync_playwright", self.text)
        self.assertIn("tests/test_*.py", self.text)
        self.assertIn('SHARDS: "4"', self.text)

    def test_tests_run_once_with_failures_visible(self):
        self.assertIn("--tb=short", self.text)
        runs = [step.get("run", "") for step in self.job["steps"]]
        pytest_steps = [run for run in runs if "pytest" in run]
        self.assertTrue(pytest_steps)
        for run in pytest_steps:
            self.assertNotIn("|| true", run)
            self.assertNotIn("--reruns", run)
        self.assertNotIn("continue-on-error", self.job)
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step, step.get("name"))


class NightlyChatBrowserReportTest(unittest.TestCase):
    def setUp(self):
        self.data = _load()
        self.job = self.data["jobs"]["nightly-report-issue"]
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_report_runs_after_shards_even_on_failure(self):
        self.assertEqual(self.job["needs"], ["browser-tests"])
        self.assertIn("always()", self.job["if"])
        self.assertIn("refs/heads/main", self.job["if"])
        self.assertEqual(self.job["permissions"]["issues"], "write")

    def test_one_fixed_title_issue_is_reused(self):
        self.assertIn(TITLE, self.text)
        self.assertIn('in:title', self.text)
        self.assertIn("gh issue list", self.text)
        self.assertIn("gh issue create", self.text)
        self.assertIn("gh issue comment", self.text)

    def test_failure_body_carries_names_first_lines_and_run_link(self):
        self.assertIn("FAILED", self.text)
        self.assertIn("run_url", self.text.lower())
        self.assertIn("actions/runs/", self.text)


if __name__ == "__main__":
    unittest.main()
