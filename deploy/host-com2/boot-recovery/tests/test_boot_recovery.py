"""#4953 verdict units: all normal, one unit inactive, health failure, tunnel down."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("boot_recovery", HERE.parent / "wsl" / "boot_recovery.py")
boot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(boot)


def _unit(name="padiem-mesh-queue.service", *, enabled=True, active=True, required=True):
    return {"unit": name, "kind": "service", "required": required,
            "enabled": enabled, "active": active}


def _health(name="queue", ok=True, required=True):
    return {"name": name, "required": required, "ok": ok, "detail": "ok" if ok else "http_503"}


def _tunnel(name="chat-public", ok=True, required=True):
    return {"name": name, "required": required, "ok": ok, "detail": "ok" if ok else "unreachable"}


class Verdicts(unittest.TestCase):
    def test_all_normal_is_pass(self):
        report = boot.evaluate([_unit(), _unit("meshcentral.service")], [_health()], [_tunnel()])
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["failures"], [])

    def test_one_inactive_unit_fails_and_is_named(self):
        report = boot.evaluate(
            [_unit(), _unit("padiem-broker.service", active=False)], [_health()], [_tunnel()],
        )
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("unit:padiem-broker.service", report["failures"][0])

    def test_a_disabled_or_unknown_unit_never_passes(self):
        for state in ({"enabled": False}, {"active": None}, {"enabled": None}):
            unit = _unit("padiem-chat-com2.service")
            unit.update(state)
            report = boot.evaluate([unit], [], [])
            self.assertEqual(report["status"], "FAIL", state)

    def test_health_failure_fails(self):
        report = boot.evaluate([_unit()], [_health("chat", ok=False)], [_tunnel()])
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("health:chat", report["failures"][0])

    def test_tunnel_down_fails(self):
        report = boot.evaluate([_unit()], [_health()], [_tunnel(ok=False)])
        self.assertEqual(report["status"], "FAIL")
        self.assertIn("tunnel:chat-public", report["failures"][0])

    def test_optional_entries_are_reported_not_failing(self):
        report = boot.evaluate(
            [_unit("external.service", active=False, required=False)],
            [_health("extra", ok=False, required=False)],
            [_tunnel("extra", ok=False, required=False)],
        )
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(len(report["skipped"]), 3)

    def test_default_units_split_required_from_reported_only(self):
        self.assertTrue(boot.DEFAULT_UNITS)
        for entry in boot.DEFAULT_UNITS:
            self.assertIn(entry["kind"], {"service", "timer"})
        names = {entry["unit"]: entry for entry in boot.DEFAULT_UNITS}
        # The always-on core: required on every boot.
        for expected in (
            "padiem-mesh-queue.service", "padiem-file-lane.service",
            "padiem-oracle-mesh-executor.service", "cloudflared-padiem.service",
            "cloudflared-chat-com2.service", "padiem-meshcentral.service",
            "padiem-chat-com2.service", "padiem-p01.service",
            "padiem-offsite-backup.timer",
        ):
            self.assertIn(expected, names)
            self.assertTrue(names[expected]["required"], expected)
        # Reported-only lanes (#6895 patrol): connector-watch.service is a
        # Type=oneshot unit fired by its timer, so it is inactive between runs
        # and must never fail a boot check; broker/B14 are staged lanes.
        for reported in (
            "padiem-connector-watch.service", "padiem-broker.service",
            "padiem-b14.service",
        ):
            self.assertIn(reported, names)
            self.assertFalse(names[reported]["required"], reported)
        self.assertTrue(names["padiem-connector-watch.timer"]["required"])


class ConfigAndNotify(unittest.TestCase):
    def test_config_override_is_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "units.json"
            path.write_text(json.dumps({"units": [_unit("custom.service")], "health": [], "tunnel": []}))
            config = boot.load_config(path)
            self.assertEqual(config["units"][0]["unit"], "custom.service")

    def test_missing_config_falls_back_to_defaults(self):
        config = boot.load_config(Path("/nonexistent/units.json"))
        self.assertEqual(config["units"], boot.DEFAULT_UNITS)

    def test_notify_is_honest_without_channels(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(boot.notify("x"), "not_configured")

    def test_report_file_is_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(boot, "STATE_DIR", Path(tmp)):
                path = boot._write_state({"status": "PASS"})
                self.assertEqual(path.name, "last.json")
                if os.name != "nt":  # chmod is a no-op on the Windows test host
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["status"], "PASS")


class _FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class HealthPolling(unittest.TestCase):
    def test_queue_answering_after_60_seconds_passes(self):
        clock = _FakeClock()
        calls = []

        def reader(config):
            calls.append(clock.t)
            return [_health("queue", ok=clock.t >= 60)]

        results = boot.collect_health_until(
            {}, deadline_seconds=180, interval_seconds=5,
            monotonic=clock.monotonic, sleep=clock.sleep, reader=reader)
        self.assertTrue(results[0]["ok"])
        self.assertGreater(len(calls), 1)

    def test_no_answer_by_deadline_fails(self):
        clock = _FakeClock()
        calls = []

        def reader(config):
            calls.append(clock.t)
            return [_health("queue", ok=False)]

        results = boot.collect_health_until(
            {}, deadline_seconds=20, interval_seconds=5,
            monotonic=clock.monotonic, sleep=clock.sleep, reader=reader)
        self.assertFalse(results[0]["ok"])
        self.assertGreaterEqual(clock.t, 20)
        self.assertEqual(len(calls), 5)

    def test_healthy_immediately_reads_once(self):
        clock = _FakeClock()
        calls = []

        def reader(config):
            calls.append(1)
            return [_health("queue", ok=True)]

        results = boot.collect_health_until(
            {}, deadline_seconds=180, interval_seconds=5,
            monotonic=clock.monotonic, sleep=clock.sleep, reader=reader)
        self.assertTrue(results[0]["ok"])
        self.assertEqual(len(calls), 1)


class NotifyResults(unittest.TestCase):
    _ENV = {"B66_ALERT_TELEGRAM_BOT_TOKEN": "SECRETTOKEN123",
            "B66_ALERT_TELEGRAM_CHAT_ID": "42"}

    def test_send_failed_names_only_the_exception_type(self):
        with mock.patch.dict(os.environ, self._ENV, clear=True),                 mock.patch.object(boot.urllib.request, "urlopen",
                                  side_effect=boot.urllib.error.URLError("boom-SECRETTOKEN123")):
            result = boot.notify("x")
        self.assertEqual(result, "send_failed:URLError")
        self.assertNotIn("SECRETTOKEN123", result)
        self.assertNotIn("boom", result)

    def test_sent_when_a_channel_answers(self):
        fake_response = mock.MagicMock()
        fake_response.__enter__.return_value = fake_response
        with mock.patch.dict(os.environ, self._ENV, clear=True),                 mock.patch.object(boot.urllib.request, "urlopen", return_value=fake_response):
            self.assertEqual(boot.notify("x"), "sent")

    def test_run_check_records_send_failed_in_the_state_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config_path = tmp_path / "units.json"
            config_path.write_text(json.dumps(
                {"units": [_unit()], "health": [_health("queue", ok=False)], "tunnel": []}))
            with mock.patch.object(boot, "STATE_DIR", tmp_path),                     mock.patch.object(boot, "CONFIG_PATH", config_path),                     mock.patch.object(boot, "collect_units", return_value=[_unit()]),                     mock.patch.object(boot, "collect_health",
                                      return_value=[_health("queue", ok=False)]),                     mock.patch.object(boot, "collect_tunnel", return_value=[]),                     mock.patch.dict(os.environ, self._ENV, clear=True),                     mock.patch.object(boot.urllib.request, "urlopen",
                                      side_effect=boot.urllib.error.URLError("down")):
                rc = boot.run_check(wait_seconds=0, health_wait_seconds=0)
            self.assertEqual(rc, 1)
            report = json.loads((tmp_path / "last.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "FAIL")
            self.assertEqual(report["notify"], "send_failed:URLError")

    def test_run_check_passes_when_queue_answers_at_60_seconds(self):
        clock = _FakeClock()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            config_path = tmp_path / "units.json"
            config_path.write_text(json.dumps(
                {"units": [_unit()], "health": [_health("queue")], "tunnel": []}))

            def late_health(config):
                return [_health("queue", ok=clock.t >= 60)]

            with mock.patch.object(boot, "STATE_DIR", tmp_path),                     mock.patch.object(boot, "CONFIG_PATH", config_path),                     mock.patch.object(boot, "collect_units", return_value=[_unit()]),                     mock.patch.object(boot, "collect_health", side_effect=late_health),                     mock.patch.object(boot, "collect_tunnel", return_value=[]),                     mock.patch.object(boot.time, "monotonic", clock.monotonic),                     mock.patch.object(boot.time, "sleep", clock.sleep):
                rc = boot.run_check(wait_seconds=0, health_wait_seconds=180, interval=5)
            self.assertEqual(rc, 0)
            report = json.loads((tmp_path / "last.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "PASS")
            self.assertTrue(report["health"][0]["ok"])
            self.assertIsNone(report["notify"])

    def test_notify_test_prints_only_the_result_word(self):
        out = io.StringIO()
        with mock.patch.dict(os.environ, self._ENV, clear=True),                 mock.patch.object(boot.urllib.request, "urlopen",
                                  side_effect=RuntimeError("SECRETTOKEN123 boom")),                 contextlib.redirect_stdout(out):
            rc = boot.main(["notify-test"])
        self.assertEqual(rc, 1)
        text = out.getvalue()
        self.assertIn("BOOT_RECOVERY_NOTIFY_TEST=send_failed:RuntimeError", text)
        self.assertNotIn("SECRETTOKEN123", text)


if __name__ == "__main__":
    unittest.main()
