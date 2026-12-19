"""GitHub calls of the Chat release: transient errors are retried, writes are never re-sent blindly.

12-06: the Worker workflow had already finished when one run-status read failed and the
release stopped; the same SHA had to be released again. These tests stand a fake ``gh``
in for the real one and a fake PowerShell action for ``git fetch``: nothing here reaches
GitHub, Cloudflare, a server or a secret.
"""
import contextlib
import functools
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"
FAKE = HERE / "_fake_gh.py"
sys.path.insert(0, str(HERE.parent))
import release_workers as release

TARGET = "b" * 40
PIN = f"release-pin/{TARGET[:12]}"
SECRET = "ghp_" + "x" * 30
BODY = "private response body text"


def fail(status_text, code=1):
    return {"exit": code, "stderr": f"{status_text} {SECRET} {BODY}"}


BAD_GATEWAY = fail("gh: Bad Gateway (HTTP 502)")
UNAVAILABLE = fail("gh: Service Unavailable (HTTP 503)")
NOT_FOUND = fail("gh: Not Found (HTTP 404)")
RESET = fail('Post "https://api.github.com/x": read: connection reset by peer')
SECONDARY = fail("gh: You have exceeded a secondary rate limit. Please wait a few minutes. (HTTP 403)")


def ok(text):
    return {"exit": 0, "stdout": text}


class FakeGh(unittest.TestCase):
    """Fake gh on the release module, a recorded call log and a recorded pause list."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.plan_path, self.log_path = root / "plan.json", root / "log.jsonl"
        self.pauses = []
        for target, value in (("GH", (sys.executable, str(FAKE))), ("SLEEP", self.pauses.append)):
            patcher = patch.object(release, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = patch.dict(os.environ, {"FAKE_GH_PLAN": str(self.plan_path)})
        environment.start()
        self.addCleanup(environment.stop)
        self.release = release.Release(HERE, "npx", HERE, TARGET)

    def plan(self, *rules):
        self.plan_path.write_text(json.dumps({
            "state": str(Path(self.temp.name) / "state.json"), "log": str(self.log_path),
            "rules": [{"method": "GET", **rule} for rule in rules]}), encoding="utf-8")

    def calls(self, text="", method=None):
        if not self.log_path.exists():
            return []
        rows = [json.loads(line) for line in self.log_path.read_text(encoding="utf-8").splitlines()]
        return [row for row in rows if text in " ".join(row["argv"])
                and (method is None or row["method"] == method)]

    def capture(self, function, *args, **kwargs):
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            try:
                return function(*args, **kwargs), buffer.getvalue()
            except Exception as error:
                self.captured_error = error
                raise
            finally:
                self.stdout = buffer.getvalue()


class ReadsAreRetried(FakeGh):
    def test_one_transient_error_then_success_is_one_retry_line(self):
        self.plan({"match": "runs/123", "responses": [BAD_GATEWAY, ok('{"status": "completed"}')]})
        result, out = self.capture(self.release.github, "runs/123")
        self.assertEqual(result, '{"status": "completed"}')
        self.assertEqual(out.splitlines(), ["GITHUB_RETRY=run_status attempt=1 reason=http_502"])
        self.assertEqual(self.pauses, [2])
        self.assertEqual(len(self.calls("runs/123")), 2)

    def test_two_transient_errors_back_off_and_are_each_logged(self):
        self.plan({"match": "runs/123", "responses": [RESET, UNAVAILABLE, ok("{}")]})
        _, out = self.capture(self.release.github, "runs/123")
        self.assertEqual(out.splitlines(), [
            "GITHUB_RETRY=run_status attempt=1 reason=connection_error",
            "GITHUB_RETRY=run_status attempt=2 reason=http_503"])
        self.assertEqual(self.pauses, [2, 4])

    def test_secondary_rate_limit_and_429_are_retried(self):
        for response, reason in ((SECONDARY, "http_403_secondary_rate_limit"),
                                 (fail("gh: Too Many Requests (HTTP 429)"), "http_429")):
            with self.subTest(reason=reason):
                self.log_path.unlink(missing_ok=True)
                Path(self.temp.name, "state.json").unlink(missing_ok=True)
                self.plan({"match": "runs/9", "responses": [response, ok("{}")]})
                _, out = self.capture(self.release.github, "runs/9")
                self.assertEqual(out.strip(), f"GITHUB_RETRY=run_status attempt=1 reason={reason}")

    def test_definite_errors_stop_at_once_without_a_retry(self):
        for text, reason in (("gh: Bad credentials (HTTP 401)", "http_401"),
                             ("gh: Not Found (HTTP 404)", "http_404"),
                             ("gh: Unprocessable Entity (HTTP 422)", "http_422"),
                             ("gh: Forbidden (HTTP 403)", "http_403"),
                             ("gh: API rate limit exceeded for user ID 1. (HTTP 403)", "rate_limit_exhausted")):
            with self.subTest(reason=reason):
                self.log_path.unlink(missing_ok=True)
                Path(self.temp.name, "state.json").unlink(missing_ok=True)
                self.pauses.clear()
                self.plan({"match": "runs/9", "responses": [fail(text), ok("{}")]})
                with self.assertRaises(release.GithubError) as caught:
                    self.capture(self.release.github, "runs/9")
                self.assertFalse(caught.exception.transient)
                self.assertEqual(caught.exception.reason, reason)
                self.assertEqual(len(self.calls()), 1)
                self.assertNotIn("GITHUB_RETRY", self.stdout)
                self.assertEqual(self.pauses, [])

    def test_a_persistent_transient_error_gives_up_after_five_retries(self):
        self.plan({"match": "runs/123", "responses": [UNAVAILABLE]})
        with self.assertRaises(release.GithubError) as caught:
            self.capture(self.release.github, "runs/123")
        self.assertTrue(caught.exception.transient)
        self.assertEqual(self.stdout.splitlines(), [
            f"GITHUB_RETRY=run_status attempt={n} reason=http_503" for n in range(1, 6)])
        self.assertEqual(self.pauses, [2, 4, 8, 16, 30])
        self.assertEqual(len(self.calls("runs/123")), 6)

    def test_a_hung_command_counts_as_a_transient_timeout(self):
        self.plan({"match": "runs/5", "responses": [{"exit": 0, "stdout": "{}", "sleep": 4}, ok("{}")]})
        with patch.object(release, "COMMAND_TIMEOUT", 1):
            _, out = self.capture(self.release.github, "runs/5")
        self.assertEqual(out.strip(), "GITHUB_RETRY=run_status attempt=1 reason=timeout")

    def test_neither_token_nor_response_text_is_ever_printed(self):
        self.plan({"match": "runs/1", "responses": [BAD_GATEWAY, fail("gh: Not Found (HTTP 404)")]})
        with self.assertRaises(release.GithubError) as caught:
            self.capture(self.release.github, "runs/1")
        for text in (self.stdout, str(caught.exception)):
            self.assertNotIn(SECRET, text)
            self.assertNotIn(BODY, text)

    def test_the_status_read_after_a_finished_workflow_survives_one_failure(self):
        stage = release.VOICE_STAGE
        run_json = json.dumps({
            "head_sha": TARGET, "head_branch": PIN, "event": "workflow_dispatch",
            "path": f".github/workflows/{stage.workflow}", "status": "completed",
            "conclusion": "success", "run_attempt": 1})
        jobs = json.dumps({"jobs": [{"name": stage.job, "conclusion": "success", "id": 8}]})
        self.release._pin_branch = PIN
        self.plan({"match": "runs/123/attempts/1/jobs", "responses": [ok(jobs)]},
                  {"match": "runs/123", "responses": [BAD_GATEWAY, ok(run_json)]})
        self.capture(self.release.wait, stage, 123)
        self.assertIn("GITHUB_RETRY=run_status attempt=1 reason=http_502", self.stdout)
        self.assertEqual(len(self.calls("repos/" + release.REPO + "/actions/runs/123", "GET")), 3)

    def test_historical_log_and_remote_main_reads_are_retried_too(self):
        self.plan({"match": "run view", "responses": [BAD_GATEWAY, ok("log")]})
        result, out = self.capture(self.release.job_log, 5, 1, 9)
        self.assertEqual((result, out.strip()), ("log", "GITHUB_RETRY=run_log attempt=1 reason=http_502"))
        self.plan({"match": "ls-remote", "responses": [
            fail("fatal: unable to access 'x': The requested URL returned error: 503", 128),
            ok(f"{TARGET}\trefs/heads/main\n")]})
        self.log_path.unlink(missing_ok=True)
        result, out = self.capture(
            release.run, [sys.executable, str(FAKE), "ls-remote"], "refresh", github="git_ls_remote")
        self.assertEqual(result.split(), [TARGET, "refs/heads/main"])
        self.assertEqual(out.strip(), "GITHUB_RETRY=git_ls_remote attempt=1 reason=http_503")


def run_entry(run_id, *, when=None, sha=TARGET, workflow=None):
    stage = release.EDGE_STAGE
    created = when or datetime.now(timezone.utc)
    return {"id": run_id, "head_sha": sha, "head_branch": PIN, "event": "workflow_dispatch",
            "path": f".github/workflows/{workflow or stage.workflow}",
            "created_at": created.strftime("%Y-%m-%dT%H:%M:%SZ")}


class WritesAreNeverResentBlindly(FakeGh):
    def setUp(self):
        super().setUp()
        real_run = release.run

        def run_with_main(argv, label, **kwargs):
            if argv[0] == "git" and "ls-remote" in argv:
                return f"{TARGET}\trefs/heads/main\n"
            return real_run(argv, label, **kwargs)

        patcher = patch.object(release, "run", side_effect=run_with_main)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stage = release.EDGE_STAGE

    def dispatch_plan(self, post, runs):
        self.plan({"match": "/git/refs", "method": "POST",
                   "responses": [ok(json.dumps({"object": {"sha": TARGET}}))]},
                  {"match": "dispatches", "method": "POST", "responses": post},
                  {"match": "/runs?", "responses": runs})

    def runs(self, *entries):
        return ok(json.dumps({"workflow_runs": list(entries)}))

    def posts(self):
        return self.calls("dispatches", "POST")

    def test_a_lost_answer_resumes_the_run_that_was_already_started(self):
        self.dispatch_plan([BAD_GATEWAY], [self.runs(run_entry(321))])
        run_id, out = self.capture(self.release.dispatch, self.stage)
        self.assertEqual(run_id, 321)
        self.assertEqual(len(self.posts()), 1)
        self.assertNotIn("GITHUB_RETRY=workflow_dispatch", out)
        self.assertIn("GITHUB_RESUME=workflow_dispatch run=321", out)

    def test_with_no_run_started_the_request_is_sent_again_and_logged(self):
        self.dispatch_plan([UNAVAILABLE, ok('{"workflow_run_id": 777}')], [self.runs()])
        run_id, out = self.capture(self.release.dispatch, self.stage)
        self.assertEqual(run_id, 777)
        self.assertEqual(len(self.posts()), 2)
        self.assertIn("GITHUB_RETRY=workflow_dispatch attempt=1 reason=http_503", out)
        # One started_run round now polls the listing for the whole visibility
        # bound before anything is sent again.
        lookups = 1 + (release.RUN_LOOKUP_TIMEOUT_SECONDS - release.SETTLE_SECONDS) \
            // release.RUN_LOOKUP_INTERVAL_SECONDS
        self.assertEqual(len(self.calls("/runs?")), lookups)

    def test_the_lookup_comes_before_every_new_request(self):
        self.dispatch_plan([BAD_GATEWAY, BAD_GATEWAY, ok('{"workflow_run_id": 5}')], [self.runs()])
        self.capture(self.release.dispatch, self.stage)
        order = ["POST" if row["method"] == "POST" else "GET" for row in self.calls()]
        # The pin ref is created once up front, then each round polls the
        # listing for the whole visibility bound (404 or empty both mean
        # "not yet visible") before the next request is sent.
        lookups = 1 + (release.RUN_LOOKUP_TIMEOUT_SECONDS - release.SETTLE_SECONDS) \
            // release.RUN_LOOKUP_INTERVAL_SECONDS
        expected = ["POST", "POST"] + ["GET"] * lookups + ["POST"] + ["GET"] * lookups + ["POST"]
        self.assertEqual(order, expected)

    def test_an_accepted_request_with_an_unreadable_answer_is_never_repeated(self):
        self.dispatch_plan([ok("not json")], [self.runs(run_entry(444))])
        run_id, _ = self.capture(self.release.dispatch, self.stage)
        self.assertEqual((run_id, len(self.posts())), (444, 1))
        self.dispatch_plan([ok("not json")], [self.runs()])
        self.log_path.unlink()
        Path(self.temp.name, "state.json").unlink()
        with self.assertRaisesRegex(release.ReleaseError, "returned no run ID"):
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(len(self.posts()), 1)

    def test_a_definite_error_stops_without_lookup_or_resend(self):
        for text in ("gh: Not Found (HTTP 404)", "gh: Unprocessable Entity (HTTP 422)",
                     "gh: Bad credentials (HTTP 401)"):
            with self.subTest(text=text):
                self.log_path.unlink(missing_ok=True)
                Path(self.temp.name, "state.json").unlink(missing_ok=True)
                self.dispatch_plan([fail(text)], [self.runs(run_entry(1))])
                with self.assertRaises(release.GithubError):
                    self.capture(self.release.dispatch, self.stage)
                self.assertEqual([row["method"] for row in self.calls("dispatches")], ["POST"])
                self.assertEqual([row for row in self.calls() if row["method"] == "GET"], [])

    def test_a_run_that_appears_after_two_404s_is_resumed_not_resent(self):
        self.dispatch_plan([BAD_GATEWAY], [NOT_FOUND, NOT_FOUND, self.runs(run_entry(555))])
        run_id, out = self.capture(self.release.dispatch, self.stage)
        self.assertEqual(run_id, 555)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(len(self.calls("/runs?")), 3)
        self.assertIn("GITHUB_RESUME=workflow_dispatch run=555", out)
        self.assertEqual(self.pauses, [release.SETTLE_SECONDS,
                                       release.RUN_LOOKUP_INTERVAL_SECONDS,
                                       release.RUN_LOOKUP_INTERVAL_SECONDS])

    def test_a_run_that_never_appears_fails_with_the_404_after_the_bound(self):
        lookups = 1 + (release.RUN_LOOKUP_TIMEOUT_SECONDS - release.SETTLE_SECONDS) \
            // release.RUN_LOOKUP_INTERVAL_SECONDS
        self.dispatch_plan([BAD_GATEWAY], [NOT_FOUND])
        with self.assertRaises(release.GithubError) as caught:
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(caught.exception.reason, "http_404")
        self.assertFalse(caught.exception.transient)
        self.assertEqual(len(self.calls("/runs?")), lookups)
        self.assertEqual(len(self.posts()), 1)

    def test_a_401_from_the_listing_still_fails_at_once(self):
        self.dispatch_plan([BAD_GATEWAY],
                           [fail("gh: Bad credentials (HTTP 401)"), self.runs(run_entry(1))])
        with self.assertRaises(release.GithubError) as caught:
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(caught.exception.reason, "http_401")
        self.assertEqual(len(self.calls("/runs?")), 1)
        self.assertEqual(len(self.posts()), 1)
        self.assertEqual(self.pauses, [release.SETTLE_SECONDS])

    def test_several_candidate_runs_are_never_guessed_between(self):
        self.dispatch_plan([BAD_GATEWAY], [self.runs(run_entry(1), run_entry(2))])
        with self.assertRaisesRegex(release.ReleaseError, "several runs started"):
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(len(self.posts()), 1)

    def test_an_old_run_of_the_same_sha_or_another_workflow_is_not_adopted(self):
        old = run_entry(10, when=datetime.now(timezone.utc) - timedelta(hours=3))
        other_sha = run_entry(11, sha="c" * 40)
        other_flow = run_entry(12, workflow="padiem-voice-mode1-production-release.yml")
        self.dispatch_plan([BAD_GATEWAY, ok('{"workflow_run_id": 9}')],
                           [self.runs(old, other_sha, other_flow)])
        run_id, _ = self.capture(self.release.dispatch, self.stage)
        self.assertEqual((run_id, len(self.posts())), (9, 2))

    def test_a_failing_lookup_stops_instead_of_sending_again(self):
        self.dispatch_plan([BAD_GATEWAY], [UNAVAILABLE])
        with self.assertRaises(release.GithubError):
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(len(self.posts()), 1)

    def test_the_resend_budget_is_five_and_then_it_stops(self):
        self.dispatch_plan([UNAVAILABLE], [self.runs()])
        with self.assertRaisesRegex(release.ReleaseError, "still failing after 5 retries"):
            self.capture(self.release.dispatch, self.stage)
        self.assertEqual(len(self.posts()), 6)
        retries = [line for line in self.stdout.splitlines() if "workflow_dispatch" in line]
        self.assertEqual(len(retries), 5)

    def test_the_request_body_is_unchanged_and_the_log_has_no_secret(self):
        self.dispatch_plan([BAD_GATEWAY, ok('{"workflow_run_id": 3}')], [self.runs()])
        self.capture(self.release.dispatch, self.stage)
        body = json.loads(self.posts()[0]["stdin"])
        self.assertEqual(body, {"ref": PIN, "inputs": {
            "mode": self.stage.mode, "target_sha": TARGET, "confirmation": self.stage.confirmation}})
        self.assertNotIn(SECRET, self.stdout)
        self.assertNotIn(BODY, self.stdout)


@functools.lru_cache(maxsize=None)
def _hosts():
    found = []
    for name in ("pwsh", "powershell"):
        exe = shutil.which(name)
        if exe and exe not in found:
            found.append(exe)
    return tuple(found)


@functools.lru_cache(maxsize=None)
def _function_text(host, name):
    path = (str(SCRIPT) if Path(host).name.lower().startswith("powershell") else SCRIPT.as_posix()).replace("'", "''")
    probe = (
        "$t=$null;$e=$null;"
        f"$ast=[System.Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$t,[ref]$e);"
        f"$fn=$ast.Find({{param($a) $a -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $a.Name -eq '{name}'}},$true);"
        "if ($fn) { $fn.Extent.Text } else { exit 3 }"
    )
    result = subprocess.run([host, "-NoProfile", "-NonInteractive", "-Command", probe],
                            capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise AssertionError(f"could not extract {name}: {result.stdout}{result.stderr}")
    return result.stdout.strip()


def run_probe(host, scenario):
    functions = "\n".join(_function_text(host, name) for name in (
        "Write-Info", "Get-GithubFailureReason", "Invoke-GithubRead", "Stop-ReleaseShaNotMain"))
    file = Path(tempfile.gettempdir()) / f"github_retry_probe_{uuid.uuid4().hex[:8]}.ps1"
    file.write_text(functions + "\n$Script:GithubRetryDelays = @(2, 4, 8, 16, 30)\n" + scenario,
                    encoding="ascii")
    try:
        return subprocess.run([host, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                               "-File", str(file)], capture_output=True, text=True, timeout=120)
    finally:
        file.unlink(missing_ok=True)


FETCH_SCENARIO = """
$script:calls = 0
$script:paused = @()
$r = Invoke-GithubRead "git_fetch" {
    $script:calls++
    if ($script:calls -le %(fail)d) { $global:LASTEXITCODE = %(code)d; "%(text)s %(secret)s" }
    else { $global:LASTEXITCODE = 0; "fetched" }
} { param($Seconds) $script:paused += $Seconds }
"RESULT code=$($r.Code) calls=$script:calls pauses=$($script:paused -join ',')"
"""


@unittest.skipUnless(_hosts(), "no PowerShell runtime on this runner")
class RunDetailVisibility(FakeGh):
    """The detail read right after dispatch can 404 briefly (release 555)."""

    def setUp(self):
        super().setUp()
        self.release._pin_branch = PIN

    def not_found_error(self):
        return release.GithubError("run status: command failed (exit 1, http_404)",
                                   transient=False, reason="http_404")

    def not_found(self, *args):
        raise self.not_found_error()

    def completed_run(self):
        return json.dumps({
            "head_sha": TARGET, "head_branch": PIN, "event": "workflow_dispatch",
            "path": f".github/workflows/{release.EDGE_STAGE.workflow}",
            "status": "completed", "conclusion": "success", "run_attempt": 1})

    def test_detail_404s_then_found_waits_on_the_lookup_cadence(self):
        with patch.object(self.release, "production_job", return_value={"conclusion": "success"}) as job, \
                patch.object(self.release, "github",
                             side_effect=[self.not_found_error(), self.not_found_error(),
                                          self.completed_run()]) as github:
            self.capture(self.release.wait, release.EDGE_STAGE, 123)
        self.assertEqual(github.call_count, 3)
        self.assertEqual(self.pauses, [release.RUN_LOOKUP_INTERVAL_SECONDS] * 2)
        job.assert_called_once_with(release.EDGE_STAGE, 123, 1)

    def test_detail_that_never_becomes_readable_fails_with_the_404_after_the_bound(self):
        bound = release.RUN_LOOKUP_TIMEOUT_SECONDS // release.RUN_LOOKUP_INTERVAL_SECONDS
        with patch.object(self.release, "github", side_effect=self.not_found) as github:
            with self.assertRaises(release.GithubError) as caught:
                self.capture(self.release.wait, release.EDGE_STAGE, 123)
        self.assertEqual(caught.exception.reason, "http_404")
        self.assertEqual(github.call_count, bound + 1)
        self.assertEqual(self.pauses, [release.RUN_LOOKUP_INTERVAL_SECONDS] * bound)

    def test_detail_other_errors_still_stop_at_once(self):
        denied = release.GithubError("run status: command failed (exit 1, http_401)",
                                     transient=False, reason="http_401")
        with patch.object(self.release, "github", side_effect=denied) as github:
            with self.assertRaises(release.GithubError) as caught:
                self.capture(self.release.wait, release.EDGE_STAGE, 123)
        self.assertEqual(caught.exception.reason, "http_401")
        self.assertEqual(github.call_count, 1)
        self.assertEqual(self.pauses, [])


class PowerShellFetchReads(unittest.TestCase):
    def probe(self, host, **values):
        values = {"fail": 1, "code": 128, "text": "x", "secret": SECRET, **values}
        result = run_probe(host, FETCH_SCENARIO % values)
        self.assertNotIn(SECRET, result.stdout + result.stderr)
        return result.stdout.splitlines()

    def test_one_and_two_transient_errors_then_success(self):
        for host in _hosts():
            with self.subTest(host=Path(host).name):
                one = self.probe(host, fail=1, text="fatal: The requested URL returned error: 503")
                self.assertEqual(one, ["  GITHUB_RETRY=git_fetch attempt=1 reason=http_503",
                                       "RESULT code=0 calls=2 pauses=2"])
                two = self.probe(host, fail=2, text="fatal: Could not resolve host: github.com")
                self.assertEqual(two, ["  GITHUB_RETRY=git_fetch attempt=1 reason=connection_error",
                                       "  GITHUB_RETRY=git_fetch attempt=2 reason=connection_error",
                                       "RESULT code=0 calls=3 pauses=2,4"])

    def test_definite_failures_stop_at_once(self):
        for host in _hosts():
            for text in ("fatal: Authentication failed for x", "fatal: Repository not found.",
                         "fatal: The requested URL returned error: 404",
                         "Permission denied (publickey)."):
                with self.subTest(host=Path(host).name, text=text):
                    lines = self.probe(host, fail=9, text=text)
                    self.assertEqual(lines, ["RESULT code=128 calls=1 pauses="])

    def test_persistent_transient_failure_stops_after_five_retries(self):
        for host in _hosts():
            with self.subTest(host=Path(host).name):
                lines = self.probe(host, fail=99, text="fatal: The requested URL returned error: 502")
                self.assertEqual(lines[:5], [
                    f"  GITHUB_RETRY=git_fetch attempt={n} reason=http_502" for n in range(1, 6)])
                self.assertEqual(lines[5], "RESULT code=128 calls=6 pauses=2,4,8,16,30")

    def test_a_dry_run_does_not_wait_for_retries(self):
        scenario = FETCH_SCENARIO % {"fail": 99, "code": 128, "secret": SECRET,
                                     "text": "fatal: The requested URL returned error: 503"}
        scenario = scenario.replace("} { param($Seconds) $script:paused += $Seconds }",
                                    "} { param($Seconds) $script:paused += $Seconds } -MaxRetries 0")
        for host in _hosts():
            with self.subTest(host=Path(host).name):
                lines = run_probe(host, scenario).stdout.splitlines()
                self.assertEqual(lines, ["RESULT code=128 calls=1 pauses="])

    def test_reasons_name_the_kind_and_never_the_text(self):
        scenario = "\n".join(
            f'"{label}=" + (Get-GithubFailureReason "{text}" 1)' for label, text in (
                ("a", "HTTP 502 Bad Gateway"), ("b", "error: RPC failed; curl 56 Recv failure"),
                ("c", "ssh: connect to host x port 22: Connection timed out"),
                ("d", "(HTTP 403) You have exceeded a secondary rate limit"),
                ("e", "(HTTP 429)"), ("f", "(HTTP 403) forbidden"), ("g", "HTTP 422"),
                ("h", "something unexpected")))
        for host in _hosts():
            with self.subTest(host=Path(host).name):
                lines = run_probe(host, scenario).stdout.splitlines()
                self.assertEqual(lines, [
                    "a=http_502", "b=connection_error", "c=connection_error",
                    "d=http_403_secondary_rate_limit", "e=http_429", "f=", "g=", "h=exit_1"])


@unittest.skipUnless(_hosts(), "no PowerShell runtime on this runner")
class PowerShellShaMismatch(unittest.TestCase):
    def test_a_sha_that_is_not_main_prints_one_abort_line_and_exits_non_zero(self):
        for host in _hosts():
            with self.subTest(host=Path(host).name):
                result = run_probe(host, f'Stop-ReleaseShaNotMain "feature" "{"a" * 40}" "{"b" * 40}"\n"NOT REACHED"')
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                lines = result.stdout.splitlines()
                self.assertEqual(lines[0], f"RELEASE_ABORT=sha_not_main sha={'a' * 40} main={'b' * 40}")
                self.assertTrue(lines[1].startswith("STEP1_FAIL: feature ("))
                self.assertNotIn("NOT REACHED", result.stdout)


class ScriptWiring(unittest.TestCase):
    def setUp(self):
        self.text = SCRIPT.read_text(encoding="utf-8")

    def test_step_one_calls_the_abort_helper_instead_of_a_bare_throw(self):
        self.assertIn("Stop-ReleaseShaNotMain $Sha $shaCommit $mainCommit", self.text)
        self.assertNotIn('throw "STEP1_FAIL: $Sha ($shaCommit) is not main', self.text)

    def test_both_git_fetches_go_through_the_retrying_read(self):
        self.assertIn('Invoke-GithubRead "git_fetch" { & git -C $RepoRoot fetch -q origin }', self.text)
        self.assertIn("-MaxRetries $(if ($DryRun) { 0 } else { -1 })", self.text)
        self.assertIn('Invoke-GithubRead "com2_git_fetch"', self.text)
        self.assertIn('git -C "$OPS" fetch -q origin', self.text)
        self.assertIn("GITHUB_RETRY=com2_launcher_git_fetch", self.text)

    def test_the_retry_pauses_are_the_five_short_growing_ones(self):
        self.assertIn("$Script:GithubRetryDelays = @(2, 4, 8, 16, 30)", self.text)
        self.assertEqual(release.RETRY_DELAYS, (2, 4, 8, 16, 30))

    def test_the_worker_step_keeps_calling_the_python_planner(self):
        step = self.text.split('Write-Step "2b/6 ', 1)[1].split('Write-Step "3/6 ', 1)[0]
        self.assertIn("& python -B -u $workerScript @workerArgs", step)
        self.assertIn("Add-Summary $_", step)


if __name__ == "__main__":
    unittest.main()
