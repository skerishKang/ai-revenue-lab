"""A rollback goes back to the release a service was last good on, not to the checkout.

The run moves the operating checkout to the target before it switches a service, and the
checkout stays there when the run fails. The next run used to read that HEAD as the
release to go back to, so a second failure put the first failed commit back live. Each
case here runs the real deploy_from_main.sh several times in a row against the throwaway
repository of the deploy harness (recording fakes; no host, no systemd, no service).
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_SPEC = importlib.util.spec_from_file_location("_harness_for_rollback_source_261223", HERE / "deploy_harness.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 120
ORDER = ["b14", "p01", "chat", "queue", "executor"]
LINKED = ["b14", "chat", "queue", "executor"]
UNITS = {
    "chat": "padiem-chat-com2.service",
    "queue": "padiem-mesh-queue.service",
    "executor": "padiem-oracle-mesh-executor.service",
}
SHARED = "packages/padiem-ai-core/padiem_ai_core/queue_rules.py"
FILES = {
    "b14": "apps/korean-ai-platform/asgi.py",
    "p01": "apps/padiem-ai-engine/asgi.py",
    "chat": "apps/padiem-chat/app/chat_marker.py",
    "queue": "apps/padiem-mesh-queue/service.py",
    "executor": "apps/korean-ai-code-agent/src/kagent/local_agent_oracle_mesh_executor.py",
}
QUEUE_UNIT_FILE = "apps/padiem-mesh-queue/deploy/padiem-mesh-queue.service"
SCRIPT_FILE = "deploy/host-com2/deploy_from_main.sh"


def _source(service: str, release: str) -> str:
    # The executor imports the Core package, as the real one does.
    head = "import padiem_ai_core\n\n" if service == "executor" else ""
    return f"{head}# {service} {release}\n"


# Chat's real installer moves the live link; the shared fake only records the call.
CHAT_INSTALL = """#!/usr/bin/env bash
set -euo pipefail
echo "install chat $*" >> "$FAKE_LOG"
root=${@: -1}
case " $* " in
  *' --switch '*|*' --apply '*) ln -sfn "$root/apps/padiem-chat/app" "$PADIEM_COM2_CHAT_APP" ;;
esac
if [[ -f "$FAKE_ROOT/hook_chat" ]]; then bash "$FAKE_ROOT/hook_chat" "$PPID" "$*"; fi
"""

SCENARIO = "rollback_source_261223"
_HARNESS.CHANGES[SCENARIO] = (FILES["chat"], _source("chat", "A"))
_HARNESS.EXTRA_CHANGES[SCENARIO] = [
    (path, _source(service, "A")) for service, path in FILES.items() if service != "chat"
]


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class RollbackSourceHarness(_HARNESS.DeployHarness):
    """The host has release A, good on all five services, before each case starts."""

    scenario = SCENARIO
    base_extra = {
        SHARED: "RULES = 1\n",
        "apps/padiem-mesh-queue/uses_rules.py": "from padiem_ai_core.queue_rules import RULES\n",
        QUEUE_UNIT_FILE: "[Service]\n# unit A\n",
    }

    def _write_base(self) -> None:
        super()._write_base()
        (self.ops / "deploy/host-com2/chat/install.sh").write_text(CHAT_INSTALL, encoding="utf-8")
        shutil.copy2(HERE.parent / "prune_deploy_copies.py", self.ops / "deploy/host-com2/prune_deploy_copies.py")

    def setUp(self) -> None:
        super().setUp()
        self.env["PADIEM_COM2_HEALTH_TIMEOUT"] = "1"
        self.env["PADIEM_COM2_PORT_WAIT_TIMEOUT"] = "1"
        self.sha = {"A": self.second}
        self.apply("A")
        self.assertEqual(self.running(), dict.fromkeys(LINKED, "A"), self.out)

    # --- driving ------------------------------------------------------------

    def release(self, name: str, *services: str, extra: dict | None = None) -> None:
        """One more commit on main; the operating checkout itself does not move."""
        head = self._head()
        self._git(str(self.ops), "checkout", "-q", "--detach", "origin/main")
        for service in services:
            self._write(FILES[service], _source(service, name))
        for path, text in (extra or {}).items():
            self._write(path, text)
        self.sha[name] = self._commit(name)
        self._git(str(self.ops), "push", "-q", "origin", "HEAD:main")
        self._git(str(self.ops), "checkout", "-q", "--detach", head)

    def apply(self, name: str, *failing: str, code: int | None = None) -> None:
        """One deploy run. The named services never come up on this release."""
        for path in self.fakes.iterdir():
            # Unit states and a test's own steps carry over; counters belong to one run.
            if not path.name.startswith(("state_", "hook_", "restarting_", "on_start_")):
                path.unlink()
        self.log.unlink(missing_ok=True)
        for service in failing:
            if service in ("b14", "p01"):
                self._install_fails(service)
            elif service == "chat":
                (self.fakes / "ss_hide_8798").write_text("1\n", encoding="utf-8")
            elif service == "queue":
                (self.fakes / "queue_health_output").write_text(
                    "MESH_QUEUE_HEALTH=UNREACHABLE curl=7\n", encoding="utf-8")
            else:
                (self.fakes / "journal_traceback").write_text("1\n", encoding="utf-8")
        self.second = self.sha[name]
        result = self._run_apply(timeout=TIMEOUT)
        self.out = result.stdout + result.stderr
        self.assertEqual(result.returncode, (1 if failing else 0) if code is None else code, self.out)

    def forget_records(self) -> None:
        shutil.rmtree(self.state)
        self.state.mkdir()

    def require_answer(self) -> None:
        self.env.update(FAKE_AI_CODE="qa_login_refused", FAKE_AI_MODE="required",
                        QA_DEPLOY_USERNAME="qa-fixture", QA_DEPLOY_PASSWORD="qa-fixture")

    # --- reading ------------------------------------------------------------

    def running(self) -> dict:
        """The release each service really runs, read from the code it is linked to."""
        code = {
            "b14": self.b14 / "asgi.py",
            "chat": self.tmp / "chat-app" / "chat_marker.py",
            "queue": self.queue / "service.py",
            "executor": self.tmp / "oracle-mesh/kagent-src/kagent/local_agent_oracle_mesh_executor.py",
        }
        return {service: path.read_text(encoding="utf-8").split()[-1] for service, path in code.items()}

    def summary(self) -> dict:
        line = next(row for row in self.out.splitlines() if row.startswith("COM2_DEPLOY_SUMMARY="))
        words = dict(word.split(":", 1) for word in line.split("=", 1)[1].split() if ":" in word)
        return {service: words[service] for service in ORDER}

    def base(self, service: str) -> str:
        prefix = f"COM2_DEPLOY_GOOD_RELEASE_{service.upper()}="
        found = [row for row in self.out.splitlines() if row.startswith(prefix)]
        self.assertEqual(len(found), 1, self.out)
        return found[0].split("=", 1)[1]


class RepeatedFailureTest(RollbackSourceHarness):
    def _fails_twice(self, service: str, second: str) -> None:
        for name in "BC":
            self.release(name, *ORDER)
        for name in ("B", second):
            self.apply(name, service)
            self.assertEqual(self.summary()[service], "ROLLBACK", self.out)
            self.assertEqual(self.running()[service], "A", self.out)
        self.assertEqual(self.base(service), f"{self.sha['A']} source=RECORD")

    def test_chat_fails_twice_on_the_same_commit(self) -> None:
        self._fails_twice("chat", "B")

    def test_b14_fails_twice_on_the_same_commit(self) -> None:
        self._fails_twice("b14", "B")

    def test_the_queue_fails_twice_on_the_same_commit(self) -> None:
        self._fails_twice("queue", "B")

    def test_the_executor_fails_twice_on_the_same_commit(self) -> None:
        self._fails_twice("executor", "B")

    def test_chat_fails_on_two_commits_in_a_row(self) -> None:
        self._fails_twice("chat", "C")

    def test_b14_fails_on_two_commits_in_a_row(self) -> None:
        self._fails_twice("b14", "C")

    def test_the_queue_fails_on_two_commits_in_a_row(self) -> None:
        self._fails_twice("queue", "C")

    def test_the_executor_fails_on_two_commits_in_a_row(self) -> None:
        self._fails_twice("executor", "C")

    def test_a_release_that_landed_after_a_failure_is_the_next_rollback(self) -> None:
        for name in "BCD":
            self.release(name, *ORDER)
        self.apply("B", "chat")
        self.apply("C")
        self.assertEqual(self.running(), dict.fromkeys(LINKED, "C"), self.out)
        self.apply("D", "chat")
        self.assertEqual(self.running()["chat"], "C", self.out)


class PartialRunTest(RollbackSourceHarness):
    def test_each_service_goes_back_to_its_own_release(self) -> None:
        for name in "BCD":
            self.release(name, *ORDER)
        self.apply("B", "chat")
        mixed = {"b14": "B", "chat": "A", "queue": "A", "executor": "A"}
        self.assertEqual(self.running(), mixed, self.out)
        # B14 answered its health contract on B, so B is what it goes back to.
        self.apply("C", "b14")
        self.assertEqual(self.running(), mixed, self.out)
        good = self.sha["A"]
        self.assertIn(f" previous_by_service=chat:{good},queue:{good},executor:{good}", self.out)
        self.apply("D", "queue")
        self.assertEqual(self.running(), {"b14": "D", "chat": "D", "queue": "A", "executor": "A"}, self.out)

    def test_a_held_service_keeps_the_release_it_answered_on(self) -> None:
        """A new Chat must never end up over an older B14, so a held B14 stays where it is."""
        for name in "BC":
            self.release(name, *ORDER)
        self.require_answer()
        # The queue breaks only after the run has passed it.
        breaks = self.fakes / ("on_start_" + UNITS["executor"])
        breaks.write_text(f"touch '{self.fakes}/fail_start_{UNITS['queue']}'\n", encoding="utf-8")
        self.apply("B", code=1)
        self.assertEqual(self.summary(), {
            "b14": "HELD", "p01": "HELD", "chat": "HELD", "queue": "ROLLBACK_FAILED", "executor": "ROLLBACK"})
        breaks.unlink()
        self.apply("C", "b14")
        self.assertEqual(self.base("b14"), f"{self.sha['B']} source=RECORD")
        # B is not good for the queue: its way back failed half way.
        self.assertEqual(self.base("queue"), f"{self.sha['A']} source=RECORD")

    def test_a_failed_check_takes_every_service_back_twice(self) -> None:
        for name in "BC":
            self.release(name, *ORDER)
        self.require_answer()
        for name in "BC":
            self.apply(name, code=1)
            self.assertEqual(self.summary(), dict.fromkeys(ORDER, "ROLLBACK"), self.out)
            self.assertEqual(self.running(), dict.fromkeys(LINKED, "A"), self.out)


class CutOffRunTest(RollbackSourceHarness):
    def _units_are_back_up(self) -> None:
        # The kill left the unit stopped; it was started again before the next run.
        for unit in UNITS.values():
            (self.fakes / f"state_{unit}").write_text("1\n", encoding="utf-8")

    def _cut_after_the_chat_link(self, name: str) -> None:
        hook = self.fakes / "hook_chat"
        hook.write_text('if [[ $2 == *--switch* ]]; then kill -9 "$1"; fi\n', encoding="utf-8")
        self.apply(name, code=-9)
        hook.unlink()
        self._units_are_back_up()
        self.assertEqual(self.running()["chat"], name, self.out)

    def test_a_release_a_killed_run_left_half_way_is_not_a_rollback(self) -> None:
        for name in "BCD":
            self.release(name, *ORDER)
        self._cut_after_the_chat_link("B")
        self._cut_after_the_chat_link("C")
        self.apply("D", "chat")
        self.assertEqual(self.base("chat"), f"{self.sha['A']} source=RECORD")
        self.assertEqual(self.running(), {"b14": "D", "chat": "A", "queue": "A", "executor": "A"}, self.out)

    def test_the_next_run_finishes_what_the_killed_one_left(self) -> None:
        self.release("B", *ORDER)
        self._cut_after_the_chat_link("B")
        self.apply("B")
        self.assertEqual(self.running(), dict.fromkeys(LINKED, "B"), self.out)
        # B14 had landed before the kill and is not restarted again. (P01's fake installer
        # never writes its release, so P01 is always selected here.)
        self.assertEqual({service: self.summary()[service] for service in LINKED}, {
            "b14": "SKIP", "chat": "PASS", "queue": "PASS", "executor": "PASS"}, self.out)

    def test_the_queue_unit_goes_back_past_a_killed_run(self) -> None:
        for name in "BC":
            self.release(name, "queue", extra={QUEUE_UNIT_FILE: f"[Service]\n# unit {name}\n"})
        hook = self.fakes / "hook_mesh-queue-backup"
        # The installer's parent is the deploy run itself.
        hook.write_text('kill -9 "$(ps -o ppid= -p "$PPID" | tr -d " ")"\n', encoding="utf-8")
        self.apply("B", code=-9)
        hook.unlink()
        self._units_are_back_up()
        self.apply("C", "queue")
        self.assertEqual(self.running()["queue"], "A", self.out)
        self.assertEqual((self.units / UNITS["queue"]).read_text(encoding="utf-8"), "[Service]\n# unit A\n")


class ScriptOnlyRunTest(RollbackSourceHarness):
    def setUp(self) -> None:
        super().setUp()
        self.script = (self.ops / SCRIPT_FILE).read_text(encoding="utf-8") + "# script only\n"

    def test_a_script_only_commit_is_not_a_rollback(self) -> None:
        self.release("S", extra={SCRIPT_FILE: self.script})
        self.release("C", *ORDER)
        self.apply("S")
        self.assertEqual(self._head(), self.sha["S"], self.out)
        self.apply("C", "chat")
        self.assertEqual(self.base("chat"), f"{self.sha['A']} source=RECORD")
        self.assertEqual((self.tmp / "chat-app").resolve().parents[2].name, self.sha["A"])

    def test_a_script_only_commit_after_a_failure_lands_the_left_over_services(self) -> None:
        self.release("B", *ORDER)
        self.release("S", extra={SCRIPT_FILE: self.script})
        self.apply("B", "p01")
        self.apply("S")
        self.assertIn("COM2_DEPLOY_NOT_LANDED=p01,chat,queue,executor", self.out)
        self.assertEqual({name: self.summary()[name] for name in ORDER[1:]},
                         dict.fromkeys(ORDER[1:], "PASS"), self.out)
        self.assertEqual(self.running(), dict.fromkeys(LINKED, "B"), self.out)


class ChangedFilesTest(RollbackSourceHarness):
    def _rules(self) -> str:
        return (self.queue / "padiem_ai_core/queue_rules.py").read_text(encoding="utf-8")

    def test_a_queue_left_behind_by_a_linked_module_is_deployed_again(self) -> None:
        """The queue's own files are the same in both commits: only the record can tell."""
        self.release("B", "chat", extra={SHARED: "RULES = 2\n"})
        self.apply("B", "chat")
        self.assertEqual(self.summary()["queue"], "NOT_ATTEMPTED", self.out)
        self.assertEqual(self._rules(), "RULES = 1\n")
        self.apply("B")
        self.assertIn(f"COM2_DEPLOY_DIFF_BASE_SHA={self.sha['A']}", self.out)
        self.assertIn(f"COM2_DEPLOY_CHANGED={SHARED}", self.out)
        self.assertEqual(self.summary()["queue"], "PASS", self.out)
        self.assertEqual(self._rules(), "RULES = 2\n")

    def test_a_queue_that_is_behind_is_seen_without_a_record(self) -> None:
        self.release("B", "chat", extra={SHARED: "RULES = 2\n"})
        self.apply("B", "chat")
        self.forget_records()
        self.apply("B")
        self.assertIn(f"COM2_DEPLOY_QUEUE_IMPORTED_SINCE_RUNNING_RELEASE={SHARED}", self.out)
        self.assertEqual(self.summary()["queue"], "PASS", self.out)

    def test_a_clean_run_leaves_nothing_to_redo(self) -> None:
        self.apply("A")
        self.assertNotIn("NOT_LANDED", self.out)
        self.assertEqual({service: self.summary()[service] for service in LINKED},
                         dict.fromkeys(LINKED, "SKIP"), self.out)


class NoProofTest(RollbackSourceHarness):
    def _point_chat_at(self, name: str) -> None:
        """Somebody moved the link by hand: the record no longer describes the host."""
        tree = self.previous / self.sha[name]
        self._git(str(self.ops), "worktree", "add", "-q", "--detach", str(tree), self.sha[name])
        link = self.tmp / "chat-app"
        link.unlink()
        link.symlink_to(tree / "apps/padiem-chat/app", target_is_directory=True)

    def test_a_record_the_link_contradicts_is_not_used(self) -> None:
        for name in "BC":
            self.release(name, *ORDER)
        self._point_chat_at("B")
        # What runs now answers its health contract, and that is the proof instead.
        self.apply("C", "chat")
        self.assertEqual(self.base("chat"), f"{self.sha['B']} source=RUNNING")
        self.assertEqual(self.running()["chat"], "B", self.out)

    def test_without_any_proof_the_rollback_stops_and_asks_for_a_person(self) -> None:
        for name in "BC":
            self.release(name, *ORDER)
        self._point_chat_at("B")
        # The unit waits out its next restart, so nothing answers before the run.
        (self.fakes / ("restarting_" + UNITS["chat"])).write_text("1\n", encoding="utf-8")
        (self.fakes / ("state_" + UNITS["chat"])).write_text("0\n", encoding="utf-8")
        self.apply("C", "chat")
        self.assertEqual(self.base("chat"), "UNKNOWN source=NONE")
        self.assertEqual(self.summary()["chat"], "ROLLBACK_FAILED", self.out)
        self.assertIn("COM2_DEPLOY_CHAT_ROLLBACK=MANUAL PREVIOUS=UNKNOWN", self.out)
        self.assertIn("COM2_DEPLOY_ROLLBACK_ACTION=OPERATOR_REQUIRED services=chat:ROLLBACK_FAILED", self.out)
        self.assertFalse([call for call in self._calls() if call.startswith("install chat --apply")])

    def test_the_first_run_without_records_deploys_and_rolls_back_as_before(self) -> None:
        for name in "BC":
            self.release(name, *ORDER)
        self.forget_records()
        self.apply("B", "executor")
        self.assertEqual(self.base("chat"), f"{self.sha['A']} source=CHECKOUT")
        landed = {"b14": "B", "chat": "B", "queue": "B", "executor": "A"}
        self.assertEqual(self.running(), landed, self.out)
        self.forget_records()
        # The executor runs A while the checkout is on B: the running code decides.
        self.apply("C", "executor")
        self.assertEqual(self.base("executor"), f"{self.sha['A']} source=RUNNING")
        self.assertEqual(self.running()["executor"], "A", self.out)


class RetentionTest(RollbackSourceHarness):
    def test_the_last_good_release_outlives_the_retention_count(self) -> None:
        good, other = f"{77:040x}", f"{78:040x}"
        roots = (self.previous, self._stage().parent, self.tmp / "oracle-mesh/src")
        for root in roots:
            for name in (good, other):
                copy = root / name
                copy.mkdir(parents=True)
                os.utime(copy, (1_600_000_000, 1_600_000_000))
        self.env["PADIEM_COM2_KEEP_SOURCE_COPIES"] = "1"
        self.env["PADIEM_COM2_KEEP_PREVIOUS_COPIES"] = "1"
        (self.state / "service-releases").mkdir(exist_ok=True)
        (self.state / "service-releases/queue").write_text(
            f"good={good}\ntried=\npending=0\n", encoding="utf-8")
        self.release("B", "p01")
        self.apply("B")
        for root in roots:
            self.assertTrue((root / good).is_dir(), self.out)
            self.assertFalse((root / other).exists(), self.out)


if __name__ == "__main__":
    unittest.main()
