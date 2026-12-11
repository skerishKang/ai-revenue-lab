"""CGI-first runner assignment contracts (ci_pick_runners.mjs + workflows).

The heavy Chat jobs (full pytest shards, browser observation shards) used
to queue on GitHub-hosted runners while the Chat CGI self-hosted runners
sat idle. The assignment mirrors the lovetree picker: count online CGI
runners, subtract what is already queued there, send this run's shards to
CGI first and overflow to the hosted runner. A failed pick falls back to
the hosted label; fork PRs never reach self-hosted runners.
"""

from pathlib import Path
import json
import shutil
import subprocess
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
PICKER = REPO / ".github" / "scripts" / "ci_pick_runners.mjs"
CHAT_CI = REPO / ".github" / "workflows" / "b62-padiem-chat-ci.yml"
BROWSER_CI = REPO / ".github" / "workflows" / "b62-chat-browser-nightly.yml"


def _node():
    exe = shutil.which("node")
    if exe is None:
        raise unittest.SkipTest("no node runtime on this runner")
    return exe


class PickerFunctionTest(unittest.TestCase):
    def _probe(self, body):
        node = _node()
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.mjs"
            probe.write_text(
                f"import {{ onlineCGIRunners, countLabelBacklog, cgiAllowance, compareQueues }} "
                f"from '{PICKER.as_uri()}';\n{body}\n",
                encoding="utf-8",
            )
            proc = subprocess.run([node, str(probe)], capture_output=True, text=True, timeout=120)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout

    def test_online_count_uses_name_prefix(self):
        out = self._probe(
            "const r = {runners: ["
            " {name: 'CGI-PADIEM-CI', status: 'online'},"
            " {name: 'CGI-PADIEM-CI-2', status: 'online'},"
            " {name: 'CGI-PADIEM-CI-5', status: 'offline'},"
            " {name: 'other', status: 'online'}]};"
            "console.log(onlineCGIRunners(r));"
        )
        self.assertEqual(out.strip(), "2")

    def test_backlog_counts_only_active_matching_label(self):
        out = self._probe(
            "const jobs = ["
            " {status: 'queued', labels: ['self-hosted', 'padiem-com2-ci']},"
            " {status: 'in_progress', labels: ['ubuntu-latest']},"
            " {status: 'completed', labels: ['padiem-com2-ci']}];"
            "console.log(countLabelBacklog(jobs, 'padiem-com2-ci'));"
        )
        self.assertEqual(out.strip(), "1")

    def test_allowance_is_online_times_two_minus_backlog(self):
        out = self._probe(
            "console.log(cgiAllowance(4, 0), cgiAllowance(4, 6), cgiAllowance(4, 99), cgiAllowance(0, 0));"
        )
        self.assertEqual(out.strip(), "8 2 0 0")

    def test_compare_queues_grows_allowance_when_hosted_waits_longer(self):
        out = self._probe(
            "const p = compareQueues({cgiBacklog: 0, githubBacklog: 40, cgiAvgSeconds: 400, githubAvgSeconds: 400});"
            "console.log(p.extra > 0 ? 'grows' : 'same');"
        )
        self.assertEqual(out.strip(), "grows")


class WorkflowContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chat = CHAT_CI.read_text(encoding="utf-8")
        cls.browser = BROWSER_CI.read_text(encoding="utf-8")

    def test_full_pytest_stays_on_hosted_runner(self):
        # The full suite embeds Windows-PowerShell-bound tests, so its shards
        # stay on the hosted runner; only the browser observation shards
        # go CGI-first. No picker job lives in this workflow.
        self.assertNotIn("chat-pytest-runner", self.chat)
        self.assertIn("needs: registry-ci-plan\n", self.chat)
        self.assertIn("runs-on: ubuntu-latest", self.chat)

    def test_browser_pick_job_and_fallback(self):
        self.assertIn("browser-tests-runner:", self.browser)
        self.assertIn("ci_pick_runners.mjs", self.browser)
        self.assertIn("needs: browser-tests-runner", self.browser)
        self.assertIn("fromJSON(needs.browser-tests-runner.outputs.labels || '[\"ubuntu-24.04\"]')",
                      self.browser)

    def test_required_job_names_kept(self):
        self.assertIn("name: B62 Chat full pytest (app change) ${{ matrix.shard }}/4", self.chat)
        self.assertIn("name: chat browser tests ${{ matrix.shard }}/4", self.browser)

    def test_pick_is_gated_by_repo_var_and_token(self):
        self.assertIn("vars.USE_CGI_RUNNER", self.browser)
        self.assertIn("secrets.RUNNER_PICKER_TOKEN", self.browser)
        self.assertIn("continue-on-error: true", self.browser)

    def test_fork_gate_lives_in_picker(self):
        picker = PICKER.read_text(encoding="utf-8")
        self.assertIn("HEAD_REPO !== env.GITHUB_REPOSITORY", picker)
        self.assertIn("USE_CGI_RUNNER !== '1'", picker)
        self.assertIn("RUNNER_PICKER_TOKEN", picker)


if __name__ == "__main__":
    unittest.main()
