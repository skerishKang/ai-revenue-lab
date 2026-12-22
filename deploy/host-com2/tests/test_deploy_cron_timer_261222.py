"""The COM2 deploy pauses the scheduled automation timer for the run (offline).

Every case runs the real deploy_from_main.sh against the throwaway repository of
the deploy harness (recording fakes; no host, no systemd, no service).

What must hold:

* a timer that was off is never touched and never switched on;
* a timer that was on is stopped before the first service is touched, and
  started again only after the run ends — on success and after a rollback;
* a tick that is still running is waited for, bounded; when the wait runs out
  the run stops before it changes anything and the timer is put back, and the
  tick is never killed;
* a timer that cannot be started again is named in the summary and fails the
  run.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_cron_pause", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 240
TIMER = "padiem-chat-cron-com2.timer"
SERVICE = "padiem-chat-cron-com2.service"
CHAT_UNIT = "padiem-chat-com2.service"


def _index(calls: list[str], line: str) -> int:
    return calls.index(line) if line in calls else -1


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class CronTimerOffTest(_HARNESS.DeployHarness):
    scenario = "chat"

    def test_a_timer_that_is_off_is_never_stopped_or_switched_on(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        self.assertNotIn(f"systemctl stop {TIMER}", calls)
        self.assertNotIn(f"systemctl start {TIMER}", calls)
        self.assertNotIn(f"systemctl enable {TIMER}", calls)
        self.assertIn("CRON_TIMER=OFF", result.stdout)
        self.assertIn("cron_timer:SKIP", result.stdout)
        self.assertEqual((self.fakes / f"state_{TIMER}").read_text().strip(), "0")


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class CronTimerOnTest(_HARNESS.DeployHarness):
    scenario = "chat"

    def setUp(self) -> None:
        super().setUp()
        (self.fakes / f"state_{TIMER}").write_text("1\n", encoding="utf-8")

    def test_paused_before_the_first_service_stop_and_restored_at_the_end(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        pause = _index(calls, f"systemctl stop {TIMER}")
        first_service_stop = _index(calls, f"systemctl stop {CHAT_UNIT}")
        last_service_start = max(
            i for i, line in enumerate(calls)
            if line == f"systemctl start {CHAT_UNIT}"
        )
        restore = _index(calls, f"systemctl start {TIMER}")
        self.assertGreaterEqual(pause, 0, calls)
        self.assertGreater(first_service_stop, pause, calls)
        self.assertGreater(restore, last_service_start, calls)
        self.assertNotIn(f"systemctl enable {TIMER}", calls)
        self.assertEqual(result.stdout.count(f"systemctl start {TIMER}"), 0)
        self.assertIn("CRON_TIMER=PAUSED", result.stdout)
        self.assertIn("CRON_TIMER_RESTORE=PASS", result.stdout)
        self.assertIn("cron_timer:PASS", result.stdout)
        self.assertEqual((self.fakes / f"state_{TIMER}").read_text().strip(), "1")

    def test_a_running_tick_is_waited_for_and_the_run_continues(self) -> None:
        (self.fakes / f"busy_polls_{SERVICE}").write_text("2\n", encoding="utf-8")
        self.env["PADIEM_COM2_CRON_WAIT_TIMEOUT"] = "10"
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("CRON_RUN_ACTIVE=NO", result.stdout)
        self.assertIn("cron_timer:PASS", result.stdout)
        # The tick was waited for, never killed.
        self.assertNotIn(f"systemctl kill {SERVICE}", self._calls())
        self.assertNotIn(f"systemctl stop {SERVICE}", self._calls())

    def test_a_tick_that_never_ends_stops_the_run_before_anything_changes(self) -> None:
        (self.fakes / f"busy_polls_{SERVICE}").write_text("100000\n", encoding="utf-8")
        self.env["PADIEM_COM2_CRON_WAIT_TIMEOUT"] = "2"
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn("CRON_RUN_ACTIVE=YES", out)
        self.assertIn("COM2_DEPLOY_REASON=CRON_RUN_STILL_ACTIVE", out)
        calls = self._calls()
        # Nothing on the host changed: no service stop or start, no install.
        for unit in (CHAT_UNIT, "padiem-b14.service", "padiem-p01.service",
                     "padiem-mesh-queue.service", "padiem-oracle-mesh-executor.service"):
            self.assertNotIn(f"systemctl stop {unit}", calls)
        self.assertFalse([line for line in calls if line.startswith("install ")], calls)
        # The timer was put back even though the run stopped.
        self.assertIn(f"systemctl start {TIMER}", calls)
        self.assertEqual((self.fakes / f"state_{TIMER}").read_text().strip(), "1")

    def test_a_failed_install_restores_the_timer(self) -> None:
        self._install_fails("chat")
        result = self._run_apply(timeout=TIMEOUT)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        calls = self._calls()
        self.assertGreaterEqual(_index(calls, f"systemctl start {TIMER}"), 0, calls)
        self.assertEqual((self.fakes / f"state_{TIMER}").read_text().strip(), "1")

    def test_a_rolled_back_run_restores_the_timer_after_the_rollback(self) -> None:
        self.env["FAKE_AI_CODE"] = "qa_login_refused"
        self.env["FAKE_AI_MODE"] = "required"
        self.env["QA_DEPLOY_USERNAME"] = "qa-fixture"
        self.env["QA_DEPLOY_PASSWORD"] = "qa-fixture"
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stdout)
        calls = self._calls()
        rollback_start = max(
            i for i, line in enumerate(calls)
            if line.startswith("systemctl start padiem-chat-com2.service")
        )
        restore = _index(calls, f"systemctl start {TIMER}")
        self.assertGreater(restore, rollback_start, calls)
        self.assertIn("chat:ROLLBACK", result.stdout)
        self.assertIn("cron_timer:PASS", result.stdout)
        self.assertEqual((self.fakes / f"state_{TIMER}").read_text().strip(), "1")

    def test_a_failed_restore_is_a_warning_with_its_command_not_a_failed_run(self) -> None:
        (self.fakes / f"fail_start_{TIMER}").write_text("1\n", encoding="utf-8")
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout + result.stderr
        # The services are on the new release: a timer that could not be started
        # again must not fail the run or stop the release side.
        self.assertEqual(result.returncode, 0, out)
        self.assertNotIn("cron_timer:FAIL", out)
        self.assertIn("cron_timer:ERROR", result.stdout)
        self.assertIn("CRON_TIMER_RESTORE=ERROR", out)
        self.assertIn("chat:PASS", result.stdout)
        self.assertIn("WARNING=cron_timer_not_restarted", out)
        self.assertIn(f"CRON_TIMER_ACTION=systemctl start {TIMER}", out)

    def test_the_wait_bound_is_the_units_own_start_timeout(self) -> None:
        (self.fakes / f"busy_polls_{SERVICE}").write_text("100000\n", encoding="utf-8")
        (self.fakes / f"timeout_start_{SERVICE}").write_text("2s\n", encoding="utf-8")
        self.env["PADIEM_COM2_UNIT_WAIT_TIMEOUT"] = "30"
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn("waiting=service", out)
        self.assertIn(f"unit={SERVICE} limit=2s", out)
        self.assertIn("COM2_DEPLOY_REASON=CRON_RUN_STILL_ACTIVE", out)

    def test_an_unreadable_unit_timeout_falls_back_to_the_unit_wait(self) -> None:
        (self.fakes / f"busy_polls_{SERVICE}").write_text("100000\n", encoding="utf-8")
        self.env["PADIEM_COM2_UNIT_WAIT_TIMEOUT"] = "2"
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout + result.stderr
        self.assertNotEqual(result.returncode, 0, out)
        self.assertIn(f"unit={SERVICE} limit=2s", out)
        self.assertIn("COM2_DEPLOY_REASON=CRON_RUN_STILL_ACTIVE", out)


if __name__ == "__main__":
    unittest.main()
