"""#10022: a service that fails ends the COM2 deploy, and a failed rollback stops the walk back.

The restart order b14 -> p01 -> chat -> queue -> executor (#10016) is a dependency order:
a new B14 under the old Chat is the safe mix, a new Chat on the old B14 is the one the
order exists to prevent. So the services on the new release must always be a front part
of that order. Every case runs the real deploy_from_main.sh against the throwaway
repository of the deploy harness (recording fakes; no host, no systemd, no service).

What must hold:
* forward: the first service that fails is rolled back and the run ends there. Every
  service behind it is NOT_ATTEMPTED and never stopped or installed; the services in
  front of it keep the new release. One per service, b14 to executor;
* back (a failed post-deploy check): the services of the run go back in the exact
  reverse order, the executor first. A rollback that fails ends the walk: the services
  in front of it are HELD on the new release and a person is asked for;
* the decision is in SUMMARY (NOT_ATTEMPTED / HELD and "halt:<service>") and in the
  journal (HALT, ROLLBACK_ACTION and FINAL_STATE through the logger), and FINAL_STATE
  names, on one line, which release each service runs when the run ends.
"""
from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_halt_10022", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 240  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)
NEVER_HEALTHY = "999\n"  # tier-limit-keep: 4 시험 값: 끝까지 실패하는 헬스 횟수

ORDER = ["b14", "p01", "chat", "queue", "executor"]
UNITS = {
    "chat": "padiem-chat-com2.service",
    "p01": "padiem-p01.service",
    "b14": "padiem-b14.service",
    "queue": "padiem-mesh-queue.service",
    "executor": "padiem-oracle-mesh-executor.service",
}
# What a forward step of each service leaves in the recorded calls besides the stop.
INSTALL_MARK = {
    "b14": "install b14 ",
    "p01": "install p01 ",
    "chat": "install chat ",
    "queue": "install mesh-queue-backup ",
}

# The restart policy selects chat, p01, b14 and the queue; a kagent change adds the
# executor. Together they are the one run in which all five services restart.
SCENARIO = "all_services_10022"
_HARNESS.CHANGES[SCENARIO] = (
    "deploy/host-com2/restart-policy/10-padiem-restart.conf",
    "[Service] changed\n",
)
_HARNESS.EXTRA_CHANGES[SCENARIO] = [
    ("apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py",
     "import padiem_ai_core\n\n# executor 2\n"),
]

FAKE_LOGGER = """#!/usr/bin/env bash
printf '%s\\n' "$*" >> "$FAKE_ROOT/logger_calls"
"""

QUEUE_OK = "MESH_QUEUE_HEALTH=OK pending_unclaimed=0 pending_claimed=0 received=0\n"


def _restart_labels(stdout: str) -> list[str]:
    labels = []
    for line in stdout.splitlines():
        if line.startswith("COM2_DEPLOY_RESTART_TIMING="):
            labels.append(line.split("RESTART_TIMING=", 1)[1].split(" ", 1)[0])
    return labels


def _line(stdout: str, prefix: str) -> str:
    found = [line for line in stdout.splitlines() if line.startswith(prefix)]
    if len(found) != 1:
        raise AssertionError(f"expected one {prefix} line, got {found}")
    return found[0]


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class _AllServicesHarness(_HARNESS.DeployHarness):
    scenario = SCENARIO
    base_extra = {
        # The unit source the executor's sync step reads, as the executor scenario has it.
        "deploy/host-com2/oracle-mesh/padiem-oracle-mesh-executor.service.example": (
            (_HARNESS.REPO / "deploy/host-com2/oracle-mesh/"
             "padiem-oracle-mesh-executor.service.example").read_text(encoding="utf-8")
        ),
    }

    def setUp(self) -> None:
        super().setUp()
        # The executor tree the unit runs today: the deploy displaces it, and the
        # displaced copy is the executor's rollback.
        live = self.tmp / "oracle-mesh" / "kagent-src" / "padiem_agent"
        live.mkdir(parents=True)
        (live / "marker.py").write_text("AGENT = 1\n", encoding="utf-8")
        self.state.mkdir(exist_ok=True)
        logger = self.tmp / "fake-logger"
        logger.write_text(FAKE_LOGGER, encoding="utf-8")
        logger.chmod(0o755)
        self.env["PADIEM_COM2_LOGGER"] = logger.as_posix()

    # --- failure knobs ------------------------------------------------------

    def _queue_health_on_first_start(self, text: str) -> None:
        (self.fakes / "queue_health_output").write_text(text, encoding="utf-8")

    def _fail(self, service: str) -> None:
        """The forward step of one service fails; its rollback succeeds."""
        if service in ("b14", "p01"):
            self._install_fails(service)
        elif service == "chat":
            (self.fakes / "fail_chat").write_text(NEVER_HEALTHY, encoding="utf-8")
        elif service == "queue":
            self._queue_health_on_first_start("MESH_QUEUE_HEALTH=UNREACHABLE curl=7\n")
        elif service == "executor":
            (self.fakes / "journal_traceback").write_text("1\n", encoding="utf-8")
        else:
            raise AssertionError(service)

    def _fail_post_deploy_check(self) -> None:
        self.env["FAKE_AI_CODE"] = "qa_login_refused"
        self.env["FAKE_AI_MODE"] = "required"
        self.env["QA_DEPLOY_USERNAME"] = "qa-fixture"
        self.env["QA_DEPLOY_PASSWORD"] = "qa-fixture"

    # --- reading the run ----------------------------------------------------

    def _journal(self) -> list[str]:
        calls = self.fakes / "logger_calls"
        if not calls.exists():
            return []
        return calls.read_text(encoding="utf-8").splitlines()

    def _journal_has(self, record: str) -> None:
        self.assertIn("-t padiem-restart -- " + record, self._journal())

    def _final_state(self, **words: str) -> str:
        body = " ".join(f"{name}:{words[name]}" for name in ORDER)
        return f"FINAL_STATE={body} new={self.second} previous={self.first}"

    def _stops(self, service: str) -> int:
        return self._calls().count("systemctl stop " + UNITS[service])

    def _assert_untouched(self, service: str) -> None:
        calls = self._calls()
        self.assertEqual(self._stops(service), 0, (service, calls))
        mark = INSTALL_MARK.get(service)
        if mark:
            self.assertFalse([call for call in calls if call.startswith(mark)], (service, calls))


class NormalRunTest(_AllServicesHarness):
    def test_all_five_pass_in_order_and_nothing_halts(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(_restart_labels(result.stdout), ORDER)
        summary = _line(result.stdout, "COM2_DEPLOY_SUMMARY=")
        self.assertTrue(summary.startswith(
            "COM2_DEPLOY_SUMMARY=chat:PASS p01:PASS b14:PASS queue:PASS executor:PASS "), summary)
        self.assertNotIn("halt:", summary)
        self.assertNotIn("COM2_DEPLOY_HALT=", result.stdout)
        self.assertNotIn("ROLLBACK", result.stdout)
        self.assertIn("COM2_DEPLOY_" + self._final_state(
            b14="new", p01="new", chat="new", queue="new", executor="new"), result.stdout.splitlines())
        # A clean run sends only its restart records to the journal, as before.
        self.assertEqual(len(self._journal()), len(ORDER), self._journal())
        self.assertTrue(all(" -- RESTART_TIMING=" in line for line in self._journal()), self._journal())


class ForwardFailureHaltsTest(_AllServicesHarness):
    """One case per service: it fails, it goes back, nothing behind it starts."""

    def _check(self, failing: str) -> None:
        self._fail(failing)
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)

        position = ORDER.index(failing)
        ahead, behind = ORDER[:position], ORDER[position + 1:]
        # The order up to the failing one, its rollback, and nothing else.
        self.assertEqual(_restart_labels(out), ahead + [failing, failing + "-rollback"])
        self.assertIn(f"ROLLBACK=done service={failing} reason=deploy_failed", out)
        for service in behind:
            self._assert_untouched(service)
        for service in ahead:
            # Started once on the new release and left there: the safe mix.
            self.assertEqual(self._stops(service), 1, (service, self._calls()))

        expected = {name: "PASS" for name in ahead}
        expected[failing] = "ROLLBACK"
        expected.update({name: "NOT_ATTEMPTED" for name in behind})
        summary = _line(out, "COM2_DEPLOY_SUMMARY=")
        self.assertTrue(summary.startswith(
            "COM2_DEPLOY_SUMMARY=chat:{chat} p01:{p01} b14:{b14} queue:{queue} executor:{executor} "
            .format(**expected)), summary)
        self.assertTrue(summary.endswith(f" halt:{failing}"), summary)

        halt = f"HALT={failing} result=ROLLBACK stage=deploy not_attempted={','.join(behind) or 'none'}"
        self.assertEqual(_line(out, "COM2_DEPLOY_HALT="), "COM2_DEPLOY_" + halt)
        final = self._final_state(**{
            name: ("new" if name in ahead else "previous") for name in ORDER
        })
        self.assertEqual(_line(out, "COM2_DEPLOY_FINAL_STATE="), "COM2_DEPLOY_" + final)
        self._journal_has(halt)
        self._journal_has(final)
        # Every rollback here succeeded: nobody has to be called.
        self.assertNotIn("ROLLBACK_ACTION=", out)

    def test_b14_fails_first_and_nothing_else_is_restarted(self) -> None:
        self._check("b14")

    def test_p01_fails_and_chat_queue_executor_stay_on_the_previous_release(self) -> None:
        self._check("p01")

    def test_chat_fails_and_the_queue_and_executor_are_not_attempted(self) -> None:
        self._check("chat")

    def test_the_queue_fails_and_the_executor_is_not_attempted(self) -> None:
        self._check("queue")

    def test_the_executor_fails_last_and_only_it_goes_back(self) -> None:
        self._check("executor")


class RollbackFailureCallsAPersonTest(_AllServicesHarness):
    def test_a_forward_rollback_that_fails_halts_and_asks_for_a_person(self) -> None:
        # Chat's previous process never lets go: the stop fails forward and back.
        (self.fakes / ("mainpid_" + UNITS["chat"])).write_text("12345\n", encoding="utf-8")
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertEqual(_restart_labels(out), ["b14", "p01", "chat", "chat-rollback"])
        self.assertIn("ROLLBACK=failed service=chat reason=deploy_failed", out)
        for service in ("queue", "executor"):
            self._assert_untouched(service)
        summary = _line(out, "COM2_DEPLOY_SUMMARY=")
        self.assertTrue(summary.startswith(
            "COM2_DEPLOY_SUMMARY=chat:ROLLBACK_FAILED p01:PASS b14:PASS "
            "queue:NOT_ATTEMPTED executor:NOT_ATTEMPTED "), summary)
        self.assertTrue(summary.endswith(" halt:chat"), summary)
        halt = "HALT=chat result=ROLLBACK_FAILED stage=deploy not_attempted=queue,executor"
        action = "ROLLBACK_ACTION=OPERATOR_REQUIRED services=chat:ROLLBACK_FAILED"
        final = self._final_state(
            b14="new", p01="new", chat="unknown", queue="previous", executor="previous")
        for record in (halt, action, final):
            self.assertEqual(_line(out, "COM2_DEPLOY_" + record.split("=", 1)[0] + "="),
                             "COM2_DEPLOY_" + record)
            self._journal_has(record)

    def test_a_failed_rollback_after_the_check_holds_the_services_in_front(self) -> None:
        self._fail_post_deploy_check()
        # The queue starts healthy on the new release; the previous release never does.
        self._queue_health_on_first_start(QUEUE_OK)
        (self.fakes / "fail_queue").write_text(NEVER_HEALTHY, encoding="utf-8")
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        # executor goes back, the queue's rollback fails, and the walk stops there:
        # chat, p01 and b14 are not put back under a queue whose state is unknown.
        self.assertEqual(
            _restart_labels(out), ORDER + ["executor-rollback", "queue-rollback"])
        for service in ("chat", "p01", "b14"):
            self.assertEqual(self._stops(service), 1, (service, self._calls()))
        self.assertIn("ROLLBACK=done service=executor reason=ai_check_failed", out)
        self.assertIn("ROLLBACK=failed service=queue reason=ai_check_failed", out)
        summary = _line(out, "COM2_DEPLOY_SUMMARY=")
        self.assertTrue(summary.startswith(
            "COM2_DEPLOY_SUMMARY=chat:HELD p01:HELD b14:HELD queue:ROLLBACK_FAILED "
            "executor:ROLLBACK "), summary)
        self.assertTrue(summary.endswith(" halt:queue"), summary)
        halt = "HALT=queue result=ROLLBACK_FAILED stage=rollback held=chat,p01,b14"
        action = "ROLLBACK_ACTION=OPERATOR_REQUIRED services=queue:ROLLBACK_FAILED"
        final = self._final_state(
            b14="new", p01="new", chat="new", queue="unknown", executor="previous")
        for record in (halt, action, final):
            self.assertEqual(_line(out, "COM2_DEPLOY_" + record.split("=", 1)[0] + "="),
                             "COM2_DEPLOY_" + record)
            self._journal_has(record)


class PostDeployRollbackOrderTest(_AllServicesHarness):
    def test_a_failed_check_puts_all_five_back_executor_first(self) -> None:
        self._fail_post_deploy_check()
        result = self._run_apply(timeout=TIMEOUT)
        out = result.stdout
        self.assertEqual(result.returncode, 1, out + result.stderr)
        self.assertEqual(
            _restart_labels(out),
            ORDER + [name + "-rollback" for name in reversed(ORDER)],
        )
        summary = _line(out, "COM2_DEPLOY_SUMMARY=")
        self.assertTrue(summary.startswith(
            "COM2_DEPLOY_SUMMARY=chat:ROLLBACK p01:ROLLBACK b14:ROLLBACK queue:ROLLBACK "
            "executor:ROLLBACK "), summary)
        self.assertNotIn("halt:", summary)
        self.assertNotIn("COM2_DEPLOY_HALT=", out)
        self.assertNotIn("ROLLBACK_ACTION=", out)
        self.assertEqual(
            _line(out, "COM2_DEPLOY_FINAL_STATE="),
            "COM2_DEPLOY_" + self._final_state(**{name: "previous" for name in ORDER}),
        )


if __name__ == "__main__":
    unittest.main()
