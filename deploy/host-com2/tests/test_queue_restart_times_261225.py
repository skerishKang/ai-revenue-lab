"""A queue restart says how long each part took, and what can be checked first is checked first.

2026-12-25: a queue restart took 23 seconds and the journal had one number for all of it. The real
deploy_from_main.sh runs here against the deploy harness's throwaway repository and recording fakes.
"""
from __future__ import annotations

import os
import re
import unittest

from deploy_harness import CHANGES, EXTRA_CHANGES, DeployHarness

QUEUE_UNIT = "padiem-mesh-queue.service"
QUEUE_LINE = re.compile(
    r"COM2_DEPLOY_RESTART_TIMING=queue total=(?P<total>\d+) prepare=(?P<prepare>\d+) down=(?P<down>\d+) "
    r"stop=(?P<stop>\d+) install=(?P<install>\d+) start_to_ready=(?P<ready>\d+) check=(?P<check>\d+) "
    r"start=(?P<start>\d+) health=(?P<health>\d+) status=(?P<status>\d+)")
BACK_LINE = re.compile(
    r"COM2_DEPLOY_RESTART_TIMING=queue-rollback total=(?P<total>\d+) down=(?P<down>\d+) stop=\d+ "
    r"install=\d+ start_to_ready=(?P<ready>\d+) start=(?P<start>\d+) health=(?P<health>\d+) status=0")

CHANGES["chat_then_queue_261225"] = CHANGES["chat"]
EXTRA_CHANGES["chat_then_queue_261225"] = [CHANGES["queue"]]


def timing(result, label):
    found = [line for line in result.stdout.splitlines()
             if line.startswith(f"COM2_DEPLOY_RESTART_TIMING={label} ")]
    if len(found) != 1:
        raise AssertionError(result.stdout + result.stderr)
    return found[0]


class QueueRestartTimesTest(DeployHarness):
    scenario = "queue"

    def test_one_line_names_every_part_and_the_parts_add_up(self) -> None:
        result = self._run_apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        line = timing(result, "queue")
        match = QUEUE_LINE.fullmatch(line)
        self.assertIsNotNone(match, line)
        part = {name: int(value) for name, value in match.groupdict().items()}
        self.assertEqual(part["prepare"] + part["down"], part["total"])
        self.assertEqual(part["stop"] + part["install"] + part["ready"], part["down"])
        self.assertEqual(part["start"] + part["health"], part["ready"])
        self.assertLessEqual(part["check"], part["prepare"])
        self.assertEqual(part["status"], 0)

    def test_the_permissions_are_checked_while_the_old_queue_still_runs(self) -> None:
        result = self._run_apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        order = [result.stdout.index(word) for word in (
            "COM2_DEPLOY_READABLE_QUEUE_SOURCE_USER=", "COM2_DEPLOY_QUEUE_PRECHECK=PASS",
            "COM2_DEPLOY_MAINPID_QUEUE_GONE", "COM2_DEPLOY_QUEUE_STAGED=")]
        self.assertEqual(order, sorted(order), result.stdout)

    def test_a_rollback_has_its_own_line_with_the_same_parts(self) -> None:
        (self.fakes / "queue_health_output").write_text("MESH_QUEUE_HEALTH=UNREACHABLE curl=7\n", encoding="utf-8")
        result = self._run_apply()
        self.assertIn("queue:ROLLBACK", result.stdout, result.stderr)
        self.assertIn(" status=1", timing(result, "queue"))
        line = timing(result, "queue-rollback")
        match = BACK_LINE.fullmatch(line)
        self.assertIsNotNone(match, line)
        self.assertEqual(match["total"], match["down"])


@unittest.skipIf(os.name == "nt", "file permissions decide this one")
class UnreadableQueueTreeTest(DeployHarness):
    """The mirror is proven readable once for every service. This file goes bad after that."""

    scenario = "chat_then_queue_261225"

    def test_a_file_the_queue_cannot_read_stops_the_run_with_the_old_queue_running(self) -> None:
        before = (self.queue / "service.py")
        before.write_text("# the running queue\n", encoding="utf-8")
        bad = self.previous.parent / "src" / self.second / "apps/padiem-mesh-queue/service.py"
        (self.fakes / "hook_chat").write_text(f'chmod 0600 "{bad.as_posix()}"\n', encoding="utf-8")
        result = self._run_apply()
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertRegex(out, r"COM2_DEPLOY_READABLE_QUEUE_SOURCE_USER=\S+ METHOD=\S+ FILES=1 DIRS=0")
        self.assertIn("COM2_DEPLOY_QUEUE_PRECHECK=FAILED SERVICE_UNTOUCHED=YES", out)
        self.assertIn("queue:PREPARE_FAILED", out)
        self.assertNotIn(f"systemctl stop {QUEUE_UNIT}", self._calls())
        self.assertEqual(self._started(QUEUE_UNIT), 0, self._calls())
        self.assertEqual(before.read_text(encoding="utf-8"), "# the running queue\n")


if __name__ == "__main__":
    unittest.main()
