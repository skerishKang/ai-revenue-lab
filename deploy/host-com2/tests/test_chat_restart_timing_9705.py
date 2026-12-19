"""#9705: every service restart of a deploy leaves one timing line, and the line changes nothing.

Each case runs deploy_from_main.sh --apply through the harness of test_deploy_from_main
(a throwaway repository, recording fakes, no host, no service). The arithmetic case sources the
script and drives `timed_restart` with a function that moves bash's own SECONDS counter, so
no case waits for real time.
"""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("_harness_for_timing_9705", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 180  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)
PREFIX = "COM2_DEPLOY_RESTART_TIMING="
PHASES = re.compile(
    r"COM2_DEPLOY_RESTART_TIMING=(?P<label>[a-z-]+) total=(?P<total>\d+)(?: prepare=(?P<prepare>\d+))? "
    r"down=(?P<down>\d+) stop=(?P<stop>\d+) "
    r"install=(?P<install>\d+) start_to_ready=(?P<ready>\d+) status=(?P<status>\d+)")
TOTAL_ONLY = re.compile(
    r"COM2_DEPLOY_RESTART_TIMING=(?P<label>[a-z-]+) total=(?P<total>\d+) status=(?P<status>\d+)")

FAKE_LOGGER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_ROOT/logger_calls"
exit "${FAKE_LOGGER_RC:-0}"
"""

ARITHMETIC = """set -euo pipefail
source "$1"
slow() {
  SECONDS=$((SECONDS + 5)); restart_prepared_at=$SECONDS
  SECONDS=$((SECONDS + 9)); restart_stopped_at=$SECONDS
  SECONDS=$((SECONDS + 4)); restart_installed_at=$SECONDS
  SECONDS=$((SECONDS + 10))
  return "${FAKE_RC:-0}"
}
no_prepare() {
  SECONDS=$((SECONDS + 9)); restart_stopped_at=$SECONDS
  SECONDS=$((SECONDS + 4)); restart_installed_at=$SECONDS
  SECONDS=$((SECONDS + 10))
}
plain() { SECONDS=$((SECONDS + 7)); }
timed_restart chat slow || echo "RC=$?"
timed_restart queue plain
timed_restart chat plain
timed_restart chat-rollback no_prepare
"""


def timing_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith(PREFIX)]


class ChatRestartTimingTest(_HARNESS.DeployHarness):
    scenario = "chat"

    def _logger(self, rc: int = 0) -> Path:
        fake = self.tmp / "fake-logger"
        fake.write_text(FAKE_LOGGER, encoding="utf-8")
        fake.chmod(0o755)
        self.env["PADIEM_COM2_LOGGER"] = fake.as_posix()
        self.env["FAKE_LOGGER_RC"] = str(rc)
        return self.fakes / "logger_calls"

    def test_a_chat_deploy_leaves_one_line_with_the_three_phases(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = timing_lines(result.stdout)
        chat = [line for line in lines if " " in line and line.split(" ")[0].endswith("=chat")]
        self.assertEqual(len(chat), 1, lines)
        match = PHASES.fullmatch(chat[0])
        self.assertIsNotNone(match, chat[0])
        self.assertEqual(match["status"], "0")
        # The preparation is beside the running unit; only the rest is the time it was away.
        self.assertIsNotNone(match["prepare"], chat[0])
        self.assertEqual(
            int(match["stop"]) + int(match["install"]) + int(match["ready"]), int(match["down"]))
        self.assertEqual(int(match["prepare"]) + int(match["down"]), int(match["total"]))
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:PASS", result.stdout)

    def test_a_failed_start_records_the_failure_and_the_rollback_apart(self) -> None:
        self._fail_service("chat", 999)
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stderr)
        lines = timing_lines(result.stdout)
        self.assertEqual(len(lines), 2, lines)
        forward, rollback = (PHASES.fullmatch(line) for line in lines)
        self.assertEqual((forward["label"], forward["status"]), ("chat", "1"))
        self.assertEqual((rollback["label"], rollback["status"]), ("chat-rollback", "0"))
        # A rollback has no preparation of its own: everything it does is the stop window.
        self.assertIsNone(rollback["prepare"])
        self.assertEqual(int(rollback["down"]), int(rollback["total"]))

    def test_the_same_line_reaches_the_journal_under_its_own_tag(self) -> None:
        calls = self._logger()
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        sent = calls.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(sent), 1, sent)
        self.assertTrue(sent[0].startswith("-t padiem-restart -- RESTART_TIMING=chat total="), sent[0])
        printed = [line for line in timing_lines(result.stdout) if line.endswith("status=0")][0]
        self.assertEqual(sent[0].split(" -- ", 1)[1], printed[len("COM2_DEPLOY_"):])

    def test_a_logger_that_fails_changes_no_result(self) -> None:
        self._logger(rc=1)
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:PASS", result.stdout)

    def test_a_host_without_a_logger_deploys_as_before(self) -> None:
        self.env["PADIEM_COM2_LOGGER"] = (self.tmp / "no-such-logger").as_posix()
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(timing_lines(result.stdout)), 1)
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:PASS", result.stdout)


class QueueRestartTimingTest(_HARNESS.DeployHarness):
    scenario = "queue"

    def test_a_service_that_marks_no_phases_reports_its_total_only(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        queue = [line for line in timing_lines(result.stdout) if "=queue " in line]
        self.assertEqual(len(queue), 1, result.stdout)
        self.assertIsNotNone(TOTAL_ONLY.fullmatch(queue[0]), queue[0])


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class TimedRestartArithmeticTest(unittest.TestCase):
    def _run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {**os.environ, **extra}
        script = (HERE.parent / "deploy_from_main.sh").as_posix()
        return subprocess.run(
            [_HARNESS.BASH_BIN, "-c", ARITHMETIC, "bash", script],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
            check=False, timeout=TIMEOUT)

    def test_the_phases_are_the_gaps_between_the_marks(self) -> None:
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stderr)
        first, second, third, fourth = timing_lines(result.stdout)
        match = PHASES.fullmatch(first)
        self.assertIsNotNone(match, first)
        # Bash's SECONDS truncates, so one phase may read a second more than its jump.
        self.assertIn(int(match["prepare"]), (5, 6))
        self.assertIn(int(match["stop"]), (9, 10))
        self.assertIn(int(match["install"]), (4, 5))
        self.assertIn(int(match["ready"]), (10, 11))
        self.assertEqual(
            int(match["stop"]) + int(match["install"]) + int(match["ready"]), int(match["down"]))
        self.assertEqual(int(match["prepare"]) + int(match["down"]), int(match["total"]))
        self.assertIn(int(match["down"]), (23, 24))
        self.assertIn(int(match["total"]), (28, 29))
        self.assertEqual(match["status"], "0")

    def test_a_step_without_a_preparation_reports_its_whole_time_as_the_window(self) -> None:
        result = self._run()
        match = PHASES.fullmatch(timing_lines(result.stdout)[3])
        self.assertIsNotNone(match)
        self.assertEqual(match["label"], "chat-rollback")
        self.assertIsNone(match["prepare"])
        self.assertEqual(int(match["down"]), int(match["total"]))
        self.assertIn(int(match["total"]), (23, 24))

    def test_marks_left_by_one_service_never_leak_into_the_next(self) -> None:
        result = self._run()
        _, second, third, _ = timing_lines(result.stdout)
        for line in (second, third):
            self.assertIsNotNone(TOTAL_ONLY.fullmatch(line), line)
        self.assertIn(int(TOTAL_ONLY.fullmatch(second)["total"]), (7, 8))

    def test_a_failing_service_keeps_its_exit_status(self) -> None:
        result = self._run(FAKE_RC="3")
        self.assertIn("RC=3", result.stdout)
        self.assertIn(" status=3", timing_lines(result.stdout)[0])


if __name__ == "__main__":
    unittest.main()
