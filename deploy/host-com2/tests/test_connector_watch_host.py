"""#82 connector watch: the host probe reads the health the deploy already reads.

The installed watch read the public hostname, which sits behind the edge in front of
Chat. That edge answered the non-browser probe 403 and the verdict said "unknown".
deploy_from_main.sh has always judged Chat from this host's loopback instead, and the
COM2 middleware exempts GET /health from the proof check. These cases keep the probe
on that loopback and keep a quiet lane from reading as a lost counter.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import os
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
WATCH_DIR = HERE.parent / "connector-watch"
MODULE = WATCH_DIR / "connector_watch_host.py"
EXAMPLE = WATCH_DIR / "connector-watch.env.example"
DEPLOY = HERE.parent / "deploy_from_main.sh"
EXECUTOR = HERE.parents[2] / "apps" / "korean-ai-code-agent" / "src" / "kagent" / "local_agent_mesh_concurrency.py"


def _load():
    clean = {key: value for key, value in os.environ.items()
             if not key.startswith("CONNECTOR_WATCH_") and key != "PC_QUEUE_BACKEND"}
    with patch.dict(os.environ, clean, clear=True):
        spec = importlib.util.spec_from_file_location("connector_watch_host_under_test", MODULE)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class TestTheChatProbeIsTheHostLoopback(unittest.TestCase):
    def test_default_probe_is_the_loopback_the_deploy_reads(self):
        self.assertEqual(_load().CHAT_HEALTH_URL, "http://127.0.0.1:8798/health")
        self.assertIn("http://127.0.0.1:8798/health", DEPLOY.read_text(encoding="utf-8"))

    def test_env_example_offers_the_same_probe(self):
        self.assertIn("CONNECTOR_WATCH_CHAT_HEALTH_URL=http://127.0.0.1:8798/health",
                      EXAMPLE.read_text(encoding="utf-8"))


class TestAQuietLaneIsNotALostCounter(unittest.TestCase):
    def setUp(self):
        self.module = _load()

    def test_absent_counters_with_the_idle_heartbeat_are_ok(self):
        self.assertEqual(self.module.counters_verdict(
            {"line_blocked_total": None, "line_cleared_total": None}, idle_seen=True),
            ("ok", "idle_no_work_seen"))

    def test_absent_counters_without_any_poll_stay_unknown(self):
        self.assertEqual(self.module.counters_verdict(
            {"line_blocked_total": None, "line_cleared_total": None}),
            ("unknown", "counters_not_seen"))

    def test_seen_counters_keep_reporting_their_numbers(self):
        self.assertEqual(self.module.counters_verdict(
            {"line_blocked_total": 2, "line_cleared_total": 1}, idle_seen=True),
            ("ok", "line_blocked=2,line_cleared=1"))

    def test_an_edge_refusal_is_unknown_not_a_chat_stall(self):
        self.assertEqual(self.module.health_verdict(403), ("unknown", "chat_health_403"))
        self.assertEqual(self.module.health_verdict(200), ("ok", "chat_health_200"))
        self.assertEqual(self.module.health_verdict(503), ("stall", "chat_health_503"))

    def test_the_watch_reads_the_line_the_executor_prints(self):
        self.assertIn('print("oracle-mesh-executor poll idle", flush=True)',
                      EXECUTOR.read_text(encoding="utf-8"))


class TestUnknownRenotify(unittest.TestCase):
    def setUp(self):
        self.module = _load()

    def _sequence(self, runs=42):
        from datetime import datetime, timedelta, timezone

        start = datetime(2026, 12, 10, tzinfo=timezone.utc)
        previous = None
        fires = []
        for index in range(runs):
            now = start + timedelta(minutes=10 * index)
            fire, tracking = self.module.notification_decision("unknown", previous, now=now)
            fires.append(fire)
            previous = {"state": "unknown", **tracking}
        return fires

    def test_sixth_unknown_run_renotifies(self):
        fires = self._sequence()
        self.assertTrue(fires[0])   # first unknown: the state change itself
        self.assertTrue(fires[5])   # sixth consecutive unknown run

    def test_runs_7_to_35_stay_silent(self):
        fires = self._sequence()
        self.assertFalse(any(fires[6:35]))

    def test_six_hours_after_the_renotify_it_notifies_again(self):
        fires = self._sequence()
        self.assertFalse(any(fires[6:41]))
        self.assertTrue(fires[41])  # run 42: six hours after run 6

    def test_status_change_still_notifies_immediately(self):
        module = self.module
        self.assertTrue(module.should_notify("stall", {"state": "ok"}))
        self.assertTrue(module.should_notify("ok", {"state": "stall"}))
        self.assertFalse(module.should_notify("ok", {"state": "ok"}))
        self.assertTrue(module.should_notify("unknown", {"state": "ok"}))

    def test_streak_resets_when_the_state_recovers(self):
        from datetime import datetime, timedelta, timezone

        module = self.module
        start = datetime(2026, 12, 10, tzinfo=timezone.utc)
        previous = None
        for index in range(3):
            _fire, tracking = module.notification_decision(
                "unknown", previous, now=start + timedelta(minutes=10 * index))
            previous = {"state": "unknown", **tracking}
        fire, tracking = module.notification_decision(
            "ok", previous, now=start + timedelta(minutes=30))
        self.assertTrue(fire)
        self.assertEqual(tracking["unknown_streak"], 0)
        fire, tracking = module.notification_decision(
            "unknown", {"state": "ok", **tracking}, now=start + timedelta(minutes=40))
        self.assertTrue(fire)
        self.assertEqual(tracking["unknown_streak"], 1)


class TestChatHealthLoopbackWarning(unittest.TestCase):
    def setUp(self):
        self.module = _load()

    def test_loopback_urls_need_no_warning(self):
        self.assertIsNone(self.module.chat_health_url_warning("http://127.0.0.1:8798/health"))
        self.assertIsNone(self.module.chat_health_url_warning("http://localhost:8798/health"))
        self.assertIsNone(self.module.chat_health_url_warning("http://[::1]:8798/health"))

    def test_non_loopback_urls_warn(self):
        self.assertIsNotNone(self.module.chat_health_url_warning("https://example.com/health"))
        self.assertIsNotNone(self.module.chat_health_url_warning("http://192.168.1.20:8798/health"))
        self.assertIsNotNone(self.module.chat_health_url_warning("not-a-url"))

    def test_run_prints_the_warning_only_for_non_loopback(self):
        module = self.module
        with patch.object(module, "read_properties", return_value={}),                 patch.object(module, "read_journal", return_value=""),                 patch.object(module, "read_health", return_value=200),                 patch.object(module, "_notify", return_value="sent"),                 patch.object(module, "_previous", return_value={"state": "ok"}),                 patch.object(module, "_remember", return_value=None):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.run(health_url="https://example.com/health")
            self.assertIn("HOST_WATCH_WARN", out.getvalue())
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.run(health_url="http://127.0.0.1:8798/health")
            self.assertNotIn("HOST_WATCH_WARN", out.getvalue())


class _FakeClock:
    def __init__(self):
        self.t = 0
        self.sleeps = []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class TestChatHealthRecheck(unittest.TestCase):
    def setUp(self):
        self.module = _load()

    def test_first_answer_is_read_once(self):
        module = self.module
        clock = _FakeClock()
        calls = []

        def reader(url):
            calls.append(url)
            return 200

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = module.read_chat_health(
                "http://127.0.0.1:8798/health", reader=reader, sleep=clock.sleep)
        self.assertEqual(result, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(clock.sleeps, [])
        self.assertNotIn("recheck_ok", out.getvalue())

    def test_first_none_second_ok_rechecks_and_records(self):
        module = self.module
        clock = _FakeClock()
        answers = iter([None, 200])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = module.read_chat_health(
                "http://127.0.0.1:8798/health",
                reader=lambda url: next(answers), sleep=clock.sleep)
        self.assertEqual(result, 200)
        self.assertEqual(module.health_verdict(result), ("ok", "chat_health_200"))
        self.assertEqual(clock.sleeps, [20])
        self.assertIn("recheck_ok", out.getvalue())

    def test_both_none_keeps_the_existing_judgement(self):
        module = self.module
        clock = _FakeClock()
        answers = iter([None, None])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = module.read_chat_health(
                "http://127.0.0.1:8798/health",
                reader=lambda url: next(answers), sleep=clock.sleep)
        self.assertIsNone(result)
        self.assertEqual(module.health_verdict(result), ("unknown", "chat_health_none"))
        self.assertEqual(clock.sleeps, [20])
        self.assertNotIn("recheck_ok", out.getvalue())

    def test_second_error_status_keeps_the_existing_judgement(self):
        module = self.module
        clock = _FakeClock()
        answers = iter([None, 500])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = module.read_chat_health(
                "http://127.0.0.1:8798/health",
                reader=lambda url: next(answers), sleep=clock.sleep)
        self.assertEqual(result, 500)
        self.assertEqual(module.health_verdict(result), ("stall", "chat_health_500"))
        self.assertNotIn("recheck_ok", out.getvalue())

    def _run_with_chat_answers(self, answers):
        module = self.module
        clock = _FakeClock()
        notify = Mock(return_value="sent")
        with patch.object(module, "read_properties",
                          return_value={"ActiveState": "active", "NRestarts": 0,
                                        "ExecMainStatus": 0}),                 patch.object(module, "read_journal",
                             return_value="line_blocked_total=1 line_cleared_total=1"),                 patch.object(module, "read_health", side_effect=list(answers)) as reads,                 patch.object(module.time, "sleep", clock.sleep),                 patch.object(module, "_notify", notify),                 patch.object(module, "_previous",
                             return_value={"state": "ok", "restarts": 0}),                 patch.object(module, "_remember", return_value=None):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                module.run(health_url="http://127.0.0.1:8798/health")
        return out.getvalue(), reads, notify, clock

    def test_run_rechecks_after_no_answer_and_stays_ok_without_notify(self):
        text, reads, notify, clock = self._run_with_chat_answers([None, 200])
        self.assertIn("HOST_WATCH=ok", text)
        self.assertIn("HOST_WATCH_CHECK chat=ok", text)
        self.assertIn("recheck_ok", text)
        self.assertEqual(reads.call_count, 2)
        self.assertEqual(clock.sleeps, [20])
        notify.assert_not_called()

    def test_run_with_two_no_answers_judges_as_before(self):
        text, reads, notify, clock = self._run_with_chat_answers([None, None])
        self.assertIn("HOST_WATCH=unknown", text)
        self.assertIn("HOST_WATCH_CHECK chat=unknown reason=chat_health_none", text)
        self.assertNotIn("recheck_ok", text)
        self.assertEqual(reads.call_count, 2)
        notify.assert_called_once()


if __name__ == "__main__":
    unittest.main()
