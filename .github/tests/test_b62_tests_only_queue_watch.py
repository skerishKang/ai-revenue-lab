import datetime as dt
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from b62_tests_only_queue_watch import TARGETS, browser_failure, eligible, recover


class QueueWatchTests(unittest.TestCase):
    def setUp(self):
        self.repo = "owner/repo"
        self.now = dt.datetime(2026, 11, 22, tzinfo=dt.timezone.utc)
        self.run = {"event": "pull_request", "run_attempt": 1,
                    "status": "in_progress", "head_repository": {"full_name": self.repo},
                    "head_sha": "a" * 40, "id": 42, "pull_requests": [{"number": 3}]}
        self.pr = {"state": "open", "head": {"sha": "a" * 40,
                                             "repo": {"full_name": self.repo}}}
        self.job = {"name": "B62 tests-only changed pytest", "status": "queued",
                    "labels": ["self-hosted", "padiem-com2-ci"],
                    "created_at": "2026-11-21T23:54:00Z"}
        self.static_job = {"name": "B62 static UI contract pytest", "status": "queued",
                           "labels": ["self-hosted", "Linux", "X64", "padiem-com2-ci", "cgi"],
                           "created_at": "2026-11-21T23:54:00Z"}

    def check(self):
        return eligible(self.run, self.pr, [self.job], self.repo, self.now)

    def test_only_expired_queued_exact_head(self):
        self.assertTrue(self.check())
        for key, value in (("status", "in_progress"), ("labels", ["ubuntu-24.04"]),
                           ("created_at", "2026-11-21T23:59:00Z"), ("name", "other")):
            with self.subTest(key=key):
                old = self.job[key]
                self.job[key] = value
                self.assertFalse(self.check())
                self.job[key] = old
        self.run["run_attempt"] = 2
        self.assertFalse(self.check())
        self.run["run_attempt"] = 1
        self.pr["head"]["sha"] = "b" * 40
        self.assertFalse(self.check())

    def test_cancel_then_hosted_rerun(self):
        cancelled = {**self.run, "status": "completed", "conclusion": "cancelled"}
        request = Mock(side_effect=[self.pr, {"jobs": [self.job]}, self.run,
                                    {"jobs": [self.job]}, self.pr, None,
                                    cancelled, self.pr, None])
        self.assertTrue(recover(self.repo, self.run, self.now, request, lambda _: None))
        posts = [c.args[0] for c in request.call_args_list if len(c.args) == 2]
        self.assertEqual(posts, ["/repos/owner/repo/actions/runs/42/cancel",
                                 "/repos/owner/repo/actions/runs/42/rerun"])

    def test_static_ui_contract_is_a_queue_fallback_target(self):
        self.assertEqual(set(TARGETS), {"B62 tests-only changed pytest",
                                        "B62 static UI contract pytest"})
        self.assertTrue(eligible(self.run, self.pr, [self.static_job], self.repo, self.now))
        for key, value in (("status", "in_progress"), ("labels", ["ubuntu-24.04"]),
                           ("created_at", "2026-11-21T23:59:00Z"), ("name", "other")):
            with self.subTest(key=key):
                old = self.static_job[key]
                self.static_job[key] = value
                self.assertFalse(eligible(self.run, self.pr, [self.static_job],
                                          self.repo, self.now))
                self.static_job[key] = old
        self.run["run_attempt"] = 2
        self.assertFalse(eligible(self.run, self.pr, [self.static_job], self.repo, self.now))
        self.run["run_attempt"] = 1
        fork_pr = {"state": "open", "head": {"sha": "a" * 40,
                                             "repo": {"full_name": "fork/repo"}}}
        self.assertFalse(eligible(self.run, fork_pr, [self.static_job], self.repo, self.now))

    def test_queue_fallback_checks_every_target(self):
        fresh = {**self.job, "created_at": "2026-11-21T23:59:00Z"}
        self.assertFalse(eligible(self.run, self.pr, [fresh], self.repo, self.now))
        self.assertTrue(eligible(self.run, self.pr, [fresh, self.static_job],
                                 self.repo, self.now))
        self.assertTrue(eligible(self.run, self.pr, [self.static_job, fresh],
                                 self.repo, self.now))

    def test_static_ui_contract_queue_cancel_then_hosted_rerun(self):
        cancelled = {**self.run, "status": "completed", "conclusion": "cancelled"}
        request = Mock(side_effect=[self.pr, {"jobs": [self.static_job]}, self.run,
                                    {"jobs": [self.static_job]}, self.pr, None,
                                    cancelled, self.pr, None])
        self.assertTrue(recover(self.repo, self.run, self.now, request, lambda _: None))
        posts = [c.args[0] for c in request.call_args_list if len(c.args) == 2]
        self.assertEqual(posts, ["/repos/owner/repo/actions/runs/42/cancel",
                                 "/repos/owner/repo/actions/runs/42/rerun"])

    def test_static_ui_contract_is_not_a_browser_prep_fallback_target(self):
        run = {**self.run, "status": "completed", "conclusion": "failure"}
        static_failed = {**self.static_job, "status": "completed", "conclusion": "failure",
                         "steps": [{"name": "Prepare self-hosted Chromium and pwsh",
                                    "conclusion": "failure"}]}
        jobs = [static_failed, {"name": "b62-test", "conclusion": "failure"}]
        self.assertFalse(browser_failure(run, self.pr, jobs, self.repo))

    def test_chromium_preparation_failure_reruns_only_failed_jobs(self):
        run = {**self.run, "status": "completed", "conclusion": "failure"}
        target = {**self.job, "status": "completed", "conclusion": "failure",
                  "steps": [{"name": "Prepare Chromium headless shell", "conclusion": "failure"},
                            {"name": "Run every changed tests-only module (bounded, fail closed)",
                             "conclusion": "skipped"}]}
        jobs = [target, {"name": "b62-test", "conclusion": "failure"}]
        self.assertTrue(browser_failure(run, self.pr, jobs, self.repo))
        request = Mock(side_effect=[self.pr, {"jobs": jobs}, run, {"jobs": jobs}, self.pr, None])
        self.assertTrue(recover(self.repo, run, self.now, request))
        posts = [c.args for c in request.call_args_list if len(c.args) == 2]
        self.assertEqual(posts, [("/repos/owner/repo/actions/runs/42/rerun-failed-jobs", "POST")])
        for change in ({"labels": ["ubuntu-24.04"]},
                       {"steps": [{"name": "Run every changed tests-only module (bounded, fail closed)",
                                   "conclusion": "failure"}]},
                       {"steps": target["steps"] + [{"name": "Cleanup", "conclusion": "failure"}]}):
            self.assertFalse(browser_failure(run, self.pr, [{**target, **change}], self.repo))
        self.assertFalse(browser_failure(run, self.pr, jobs + [{"name": "other", "conclusion": "failure"}], self.repo))
        self.assertFalse(browser_failure({**run, "run_attempt": 2}, self.pr, jobs, self.repo))
        self.assertFalse(browser_failure(run, {"state": "open", "head": {"sha": "b" * 40,
                                     "repo": {"full_name": self.repo}}}, jobs, self.repo))
        self.assertFalse(browser_failure(run, {"state": "open", "head": {"sha": "a" * 40,
                                     "repo": {"full_name": "fork/repo"}}}, jobs, self.repo))
