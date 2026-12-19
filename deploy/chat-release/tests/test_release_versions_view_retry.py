"""The read-only Wrangler versions view is tried once more after a failure.

12-19: the Worker workflow succeeded, then the post-release versions view read
failed once and the release stopped, spending one of two allowed runs of the
same SHA. Only that read retries after a 15 second pause; a deploy command or
any other Cloudflare read never does. Nothing here reaches Cloudflare.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
import release_workers as release

TARGET_SHA = "b" * 40
PREVIOUS_VERSION = "11111111-1111-1111-1111-111111111111"
NEW_VERSION = "22222222-2222-2222-2222-222222222222"

FAKE_WRANGLER = """\
import json, os, sys
plan = json.loads(open(os.environ["FAKE_WRANGLER_PLAN"], encoding="utf-8").read())
state = plan["state"]
count = int(open(state, encoding="utf-8").read()) if os.path.exists(state) else 0
count += 1
open(state, "w", encoding="utf-8").write(str(count))
with open(plan["log"], "a", encoding="utf-8") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
response = plan["responses"][min(count - 1, len(plan["responses"]) - 1)]
sys.stdout.write(response.get("stdout", ""))
sys.stderr.write(response.get("stderr", ""))
sys.exit(response["exit"])
"""

FAILED = {"exit": 1, "stderr": "temporary upstream failure"}


def version_ok(version=NEW_VERSION, sha=TARGET_SHA):
    return {"exit": 0, "stdout": json.dumps({
        "id": version,
        "annotations": {"workers/tag": f"git-{sha}"},
    })}


class VersionsViewRetry(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.plan_path = root / "plan.json"
        self.log_path = root / "calls.log"
        self.state_path = root / "state.txt"
        fake = root / "fake_wrangler.py"
        fake.write_text(FAKE_WRANGLER, encoding="utf-8")
        self.pauses = []
        for target, value in (("SLEEP", self.pauses.append),):
            patcher = patch.object(release, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = patch.dict(os.environ, {"FAKE_WRANGLER_PLAN": str(self.plan_path)})
        environment.start()
        self.addCleanup(environment.stop)
        self.release = release.Release(REPO, "npx", REPO, TARGET_SHA)
        self.release.wrangler = [sys.executable, str(fake)]

    def plan(self, *responses):
        self.plan_path.write_text(json.dumps({
            "state": str(self.state_path),
            "log": str(self.log_path),
            "responses": list(responses),
        }), encoding="utf-8")

    def calls(self):
        if not self.log_path.exists():
            return []
        return self.log_path.read_text(encoding="utf-8").splitlines()

    def capture(self, function, *args, **kwargs):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            try:
                return function(*args, **kwargs)
            finally:
                self.output = buffer.getvalue()

    def test_first_failure_retries_once_then_verify_continues(self):
        self.plan(FAILED, version_ok())
        with patch.object(self.release, "active_version", return_value=NEW_VERSION):
            self.capture(self.release.verify, release.EDGE, PREVIOUS_VERSION)
        self.assertEqual(self.output.splitlines(),
                         ["WORKER_VERSIONS_VIEW_RETRY=1",
                          f"WORKER_VERIFIED=padiem-chat version={NEW_VERSION} sha={TARGET_SHA}"])
        self.assertEqual(self.pauses, [15])
        self.assertEqual(len(self.calls()), 2)
        for line in self.calls():
            self.assertIn("versions view", line)

    def test_two_failures_stop_with_release_error(self):
        self.plan(FAILED, FAILED)
        with patch.object(self.release, "active_version", return_value=NEW_VERSION):
            with self.assertRaisesRegex(release.ReleaseError,
                                        r"padiem-chat: Wrangler versions view: command failed \(exit 1\)"):
                self.capture(self.release.verify, release.EDGE, PREVIOUS_VERSION)
        self.assertEqual(self.output.splitlines(), ["WORKER_VERSIONS_VIEW_RETRY=1"])
        self.assertEqual(self.pauses, [15])
        self.assertEqual(len(self.calls()), 2)

    def test_first_success_does_not_retry(self):
        self.plan(version_ok())
        data = self.capture(self.release.read_version, release.EDGE, NEW_VERSION)
        self.assertEqual(data["id"], NEW_VERSION)
        self.assertEqual(self.pauses, [])
        self.assertNotIn("WORKER_VERSIONS_VIEW_RETRY", self.output)
        self.assertEqual(len(self.calls()), 1)

    def test_other_cloudflare_read_is_not_retried(self):
        self.plan(FAILED)
        with self.assertRaisesRegex(release.ReleaseError,
                                    r"padiem-chat: Wrangler deployments status: command failed \(exit 1\)"):
            self.capture(self.release.active_version, release.EDGE)
        self.assertEqual(self.pauses, [])
        self.assertNotIn("WORKER_VERSIONS_VIEW_RETRY", self.output)
        self.assertEqual(len(self.calls()), 1)


if __name__ == "__main__":
    unittest.main()
