"""#9797 contract: the nightly Chat browser-test workflow runs every
Playwright browser test in apps/padiem-chat/tests with four hosted shards.
Nightly retains its failure verdict and fixed issue; a relevant main push
observes the same tests once (PR updates no longer start the four shards,
which held the hosted concurrency the PR checks wait for).
"""
import os
import subprocess
import sys
import tempfile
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

    def test_manual_baseline_and_main_push_triggers_without_pull_request(self):
        self.assertIn("workflow_dispatch", self.triggers)
        baseline = self.triggers["workflow_dispatch"]["inputs"]["baseline_main_sha"]
        self.assertEqual(baseline["type"], "string")
        self.assertNotIn("pull_request", self.triggers)
        self.assertNotIn("pull_request_target", self.triggers)
        push = self.triggers["push"]
        self.assertEqual(push["branches"], ["main"])
        self.assertEqual(push["paths"], [
            "apps/padiem-chat/**",
            "packages/padiem-ai-core/**",
            "packages/padiem-ai-engine-client/**",
            "packages/padiem-control-plane/**",
            ".github/workflows/b62-chat-browser-nightly.yml",
            ".github/scripts/playwright_apt_disable_microsoft_prod.sh",
        ])

    def test_nightly_runs_never_cancel_each_other(self):
        # main pushes share one group (the newest replaces a running one);
        # the nightly and each baseline run stay in groups a push never joins.
        concurrency = self.data["concurrency"]
        group = concurrency["group"]
        self.assertIn("'nightly'", group)
        self.assertIn("github.event_name == 'push' && 'main-push'", group)
        self.assertIn("format('baseline-{0}', github.run_id)", group)
        self.assertNotIn("pull_request", group)
        self.assertEqual(concurrency["cancel-in-progress"], "${{ github.event_name == 'push' }}")


class NightlyChatBrowserShardTest(unittest.TestCase):
    def setUp(self):
        self.data = _load()
        self.job = self.data["jobs"]["browser-tests"]
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_main_runs_pick_the_runner_first(self):
        # CGI-first assignment: the pick job decides hosted vs CGI labels,
        # and a failed pick falls back to ubuntu-24.04 instead of skipping.
        self.assertIn("refs/heads/main", self.job["if"])
        self.assertIn("inputs.baseline_main_sha != ''", self.job["if"])
        self.assertNotIn("pull_request", self.job["if"])
        self.assertEqual(
            self.job["runs-on"],
            "${{ fromJSON(needs.browser-tests-runner.outputs.labels || '[\"ubuntu-24.04\"]') }}",
        )
        self.assertIn("browser-tests-runner", self.job["needs"])

    def test_self_hosted_skips_apt_and_checks_libraries(self):
        # Self-hosted runners get no apt rights: the deps step verifies the
        # required libraries instead of installing, and fails closed when
        # one is missing. Hosted runners keep installing via apt.
        text = self.text
        self.assertIn("grep -q 'self-hosted'", text)
        self.assertIn("LIB_CHECK=PASS", text)
        self.assertIn("MISSING_LIB=", text)
        self.assertIn("playwright install-deps chromium", text)

    def test_four_shards_fail_fast_off(self):
        matrix = self.job["strategy"]["matrix"]
        self.assertEqual(matrix["shard"], [0, 1, 2, 3])
        self.assertIs(self.job["strategy"]["fail-fast"], False)

    def test_playwright_and_chromium_are_installed(self):
        self.assertIn("playwright==1.55.0", self.text)
        self.assertIn("install-deps chromium", self.text)
        self.assertIn("install --only-shell chromium", self.text)
        self.assertIn("playwright_apt_disable_microsoft_prod.sh", self.text)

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
        # A main push only observes; the nightly and baseline runs keep the verdict.
        self.assertEqual(self.job["continue-on-error"], "${{ github.event_name == 'push' }}")
        self.assertIn("github.event_name == 'push' && ' (observation)'", self.job["name"])
        summary = next(s for s in self.job["steps"] if s.get("name") == "Summarize browser results")
        self.assertEqual(summary["env"]["MODE"], "${{ github.event_name == 'push' && 'observation' || 'main validation' }}")
        for step in self.job["steps"]:
            self.assertNotIn("continue-on-error", step, step.get("name"))

    def test_summary_lists_escaped_failures_and_discloses_setup_errors(self):
        step = next(s for s in self.job["steps"] if s.get("name") == "Summarize browser results")
        self.assertEqual(step["if"], "always()")
        self.assertEqual(step["env"]["TEST_OUTCOME"], "${{ steps.pytest.outcome }}")
        script = step["run"].splitlines()[1:-1]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, SHARD="0", MODE="observation", TEST_OUTCOME="skipped", RUNNER_TEMP=tmp)
            def summary():
                return subprocess.check_output(
                    [sys.executable, "-c", "\n".join(script)], cwd=ROOT, env=env,
                    text=True, timeout=10,
                )

            self.assertIn("Pytest did not complete", summary())
            log = Path(tmp) / "browser-nightly-shard-0.log"
            log.write_text(
                "FAILED tests/test_ui.py::test_click[wide <x>] - private traceback\n"
                "ERROR tests/test_setup.py - private setup detail\n",
                encoding="utf-8",
            )
            env["TEST_OUTCOME"] = "failure"
            report = summary()
            self.assertIn("tests/test_ui.py::test_click[wide &lt;x&gt;]", report)
            self.assertIn("tests/test_setup.py", report)
            self.assertIn("Pytest failed", report)
            self.assertNotIn("private", report)


class NightlyChatBrowserReportTest(unittest.TestCase):
    def setUp(self):
        self.data = _load()
        self.job = self.data["jobs"]["nightly-report-issue"]
        self.text = WORKFLOW.read_text(encoding="utf-8")

    def test_report_runs_after_shards_even_on_failure(self):
        self.assertEqual(self.job["needs"], ["browser-tests"])
        self.assertIn("always()", self.job["if"])
        self.assertIn("refs/heads/main", self.job["if"])
        self.assertIn("github.event_name != 'pull_request'", self.job["if"])
        # A main push observes only; it never comments on the nightly issue.
        self.assertIn("github.event_name != 'push'", self.job["if"])
        self.assertIn("inputs.baseline_main_sha == ''", self.job["if"])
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
