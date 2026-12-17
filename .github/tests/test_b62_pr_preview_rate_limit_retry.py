"""Contract: the B62 PR preview deploy retries exactly once, only on 8000072.

Several PRs updated together can hit Cloudflare's account-level deployment
rate limit ("creating deployments too quickly", code 8000072). The deploy step
waits briefly and retries once for that code only; every other failure, and a
second refusal, still fails the step. The test runs the workflow's own step
script with a stand-in `npx` and `sleep`, so no network and no real wait.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "b62-pr-preview.yml"
STEP = "Deploy exact-head static visual preview"
PROJECT = "padiem-chat-pr-preview"
RATE_LIMITED = (
    "✘ [ERROR] A request to the Cloudflare API (/accounts/x/pages/projects/p/deployments) failed.\n"
    "  You are creating deployments too quickly. Please wait and try again. [code: 8000072]\n"
)
OTHER_ERROR = "✘ [ERROR] Authentication error [code: 10000]\n"
SUCCESS = f"✨ Deployment complete! Take a peek over at https://0123abcd.{PROJECT}.pages.dev\n"


def _job() -> dict:
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["deploy-preview"]


def _step_script() -> str:
    step = next(s for s in _job()["steps"] if s.get("name") == STEP)
    return step["run"]


class DeployRetryTest(unittest.TestCase):
    def setUp(self):
        self.bash = shutil.which("bash")
        if self.bash is None:
            self.skipTest("bash is not available")

    def _run(self, *attempts: tuple[int, str]):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            for index, (code, text) in enumerate(attempts, start=1):
                (tmp_path / f"attempt{index}.out").write_text(text, encoding="utf-8")
                (tmp_path / f"attempt{index}.code").write_text(str(code), encoding="utf-8")
            calls = tmp_path / "calls"
            npx = bin_dir / "npx"
            npx.write_text(
                "#!/usr/bin/env bash\n"
                f'state="{tmp_path.as_posix()}"\n'
                'echo "$*" >> "$state/calls"\n'
                'n=$(wc -l < "$state/calls" | tr -d " ")\n'
                'if [ ! -f "$state/attempt$n.out" ]; then echo "unexpected attempt $n" >&2; exit 99; fi\n'
                'cat "$state/attempt$n.out"\n'
                'exit "$(cat "$state/attempt$n.code")"\n',
                encoding="utf-8",
            )
            sleep = bin_dir / "sleep"
            sleep.write_text(
                "#!/usr/bin/env bash\n"
                f'echo "$1" >> "{tmp_path.as_posix()}/slept"\n',
                encoding="utf-8",
            )
            for tool in (npx, sleep):
                tool.chmod(0o755)
            log = tmp_path / "pages-deploy.log"
            script = (_step_script()
                      .replace("/tmp/pages-deploy.log", log.as_posix())
                      .replace("${{ github.event.pull_request.number }}", "4242"))
            output = tmp_path / "github_output"
            env = dict(
                os.environ,
                PATH=bin_dir.as_posix() + os.pathsep + os.environ.get("PATH", ""),
                PROJECT_NAME=PROJECT,
                PREVIEW_BRANCH="pr-4242",
                HEAD_SHA="a" * 40,
                PAGES_RATE_LIMIT_WAIT_SECONDS="30",
                GITHUB_OUTPUT=output.as_posix(),
            )
            result = subprocess.run(
                [self.bash, "-c", script], env=env, capture_output=True, text=True, timeout=60,
            )
            count = len(calls.read_text(encoding="utf-8").splitlines()) if calls.exists() else 0
            slept = (tmp_path / "slept").read_text(encoding="utf-8").split() if (tmp_path / "slept").exists() else []
            written = output.read_text(encoding="utf-8") if output.exists() else ""
            return result, count, slept, written

    def test_success_deploys_once_without_waiting(self):
        result, calls, slept, written = self._run((0, SUCCESS))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, 1)
        self.assertEqual(slept, [])
        self.assertIn(f"immutable_url=https://0123abcd.{PROJECT}.pages.dev", written)

    def test_8000072_waits_briefly_and_retries_once(self):
        result, calls, slept, written = self._run((1, RATE_LIMITED), (0, SUCCESS))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(calls, 2)
        self.assertEqual(len(slept), 1)
        self.assertTrue(30 <= int(slept[0]) <= 45, slept)
        self.assertIn("PAGES_DEPLOY_RATE_LIMITED=8000072", result.stdout)
        self.assertIn(f"immutable_url=https://0123abcd.{PROJECT}.pages.dev", written)

    def test_a_second_8000072_fails_without_a_third_attempt(self):
        result, calls, slept, _ = self._run((1, RATE_LIMITED), (1, RATE_LIMITED))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, 2)
        self.assertEqual(len(slept), 1)

    def test_any_other_error_fails_at_once_with_its_exit_code(self):
        result, calls, slept, written = self._run((7, OTHER_ERROR))
        self.assertEqual(result.returncode, 7)
        self.assertEqual(calls, 1)
        self.assertEqual(slept, [])
        self.assertNotIn("immutable_url=", written)

    def test_a_longer_code_containing_the_digits_is_not_retried(self):
        result, calls, slept, _ = self._run((1, "✘ [ERROR] something else [code: 80000721]\n"))
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, 1)
        self.assertEqual(slept, [])


class DeployRetryWiringTest(unittest.TestCase):
    def test_wait_is_short_and_the_preview_stays_advisory(self):
        job = _job()
        self.assertEqual(job["env"]["PAGES_RATE_LIMIT_WAIT_SECONDS"], "30")
        self.assertIs(job["continue-on-error"], True)
        script = _step_script()
        self.assertIn("set -euo pipefail", script)
        self.assertEqual(script.count("deploy_once"), 3)  # definition, first try, one retry
        self.assertNotIn("|| true", script)


if __name__ == "__main__":
    unittest.main()
