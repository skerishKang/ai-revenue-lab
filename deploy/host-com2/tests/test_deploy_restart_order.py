"""#10002/#9998: the COM2 deploy restarts in dependency order and rolls back in reverse.

Every case runs the real deploy_from_main.sh against the throwaway repository of
the deploy harness (recording fakes; no host, no systemd, no service). One restart
writes one COM2_DEPLOY_RESTART_TIMING=<label> line, so those labels are the order
the host actually saw, and the recorded calls show which unit was touched first.

What must hold:
* forward: b14 -> p01 -> chat -> queue. A Chat release can need the contract only
  the new B14 speaks (default model from the registry, admin grade), while the new
  B14 still takes the old Chat's explicit model requests - so Chat never goes up
  before B14 and the engine;
* rollback: queue -> chat -> p01 -> b14, the exact reverse, so the new Chat is
  taken down before the B14 contract it needs goes back;
* the mesh maintenance marker still begins before the first of chat/queue/executor
  (docs/operations/9422-failover/ROLLOUT_PLAN.md, 3b.2) - with this order that is
  Chat, after B14 and p01 are already up.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_restart_order", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 240  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)

UNITS = {
    "chat": "padiem-chat-com2.service",
    "p01": "padiem-p01.service",
    "b14": "padiem-b14.service",
    "queue": "padiem-mesh-queue.service",
}

MAINTENANCE_MARKER = """#!/usr/bin/env bash
set -euo pipefail
printf 'maintenance %s\\n' "$*" >> "$FAKE_LOG"
"""


def _restart_labels(stdout: str) -> list[str]:
    """The label of every restart the run reported, in the order it reported them."""
    labels = []
    for line in stdout.splitlines():
        if line.startswith("COM2_DEPLOY_RESTART_TIMING="):
            labels.append(line.split("RESTART_TIMING=", 1)[1].split(" ", 1)[0])
    return labels


def _first_stop_order(calls: list[str]) -> list[str]:
    """Services in the order their unit was first stopped, or a failure if one never was."""
    stops = {name: f"systemctl stop {unit}" for name, unit in UNITS.items()}
    return sorted(stops, key=lambda name: calls.index(stops[name]))


class _OrderHarness(_HARNESS.DeployHarness):
    # The restart-policy file selects all four services in one run, which is the
    # only way the order between them is observable.
    scenario = "common_unit_policy"

    def setUp(self) -> None:
        super().setUp()
        self.state.mkdir(exist_ok=True)
        marker = self.state / "mesh-maintenance"
        marker.write_text(MAINTENANCE_MARKER, encoding="utf-8")
        marker.chmod(0o755)

    def _maintenance_index(self) -> int:
        for index, line in enumerate(self._calls()):
            if line.startswith("maintenance begin "):
                return index
        self.fail(f"no maintenance begin in {self._calls()}")


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class ForwardRestartOrderTest(_OrderHarness):
    def test_the_services_restart_b14_then_p01_then_chat_then_queue(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "COM2_DEPLOY_SUMMARY=chat:PASS p01:PASS b14:PASS queue:PASS", result.stdout
        )
        self.assertEqual(_restart_labels(result.stdout), ["b14", "p01", "chat", "queue"])
        self.assertEqual(_first_stop_order(self._calls()), ["b14", "p01", "chat", "queue"])

    def test_the_maintenance_marker_begins_at_chat_after_b14_and_p01(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        begin = self._maintenance_index()
        p01_install = next(i for i, c in enumerate(calls) if c.startswith("install p01 --apply"))
        self.assertLess(p01_install, begin, calls)
        self.assertLess(begin, calls.index("systemctl stop " + UNITS["chat"]), calls)
        # B14 is the first service of this run and stays outside the marker, as before.
        self.assertLess(calls.index("systemctl stop " + UNITS["b14"]), begin)


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class RollbackRestartOrderTest(_OrderHarness):
    def test_a_failed_post_deploy_check_rolls_back_in_the_reverse_order(self) -> None:
        self.env["FAKE_AI_CODE"] = "qa_login_refused"
        self.env["FAKE_AI_MODE"] = "required"
        self.env["QA_DEPLOY_USERNAME"] = "qa-fixture"
        self.env["QA_DEPLOY_PASSWORD"] = "qa-fixture"
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn(
            "COM2_DEPLOY_SUMMARY=chat:ROLLBACK p01:ROLLBACK b14:ROLLBACK queue:ROLLBACK",
            result.stdout,
        )
        self.assertEqual(
            _restart_labels(result.stdout),
            [
                "b14", "p01", "chat", "queue",
                "queue-rollback", "chat-rollback", "p01-rollback", "b14-rollback",
            ],
        )


if __name__ == "__main__":
    unittest.main()
