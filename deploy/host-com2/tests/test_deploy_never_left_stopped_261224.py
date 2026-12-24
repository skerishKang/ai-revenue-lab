"""A run that stops for any reason leaves no service off that was on before it.

The deploy stops a service, switches its code and starts it again. A run cut off in
between (a dropped connection, TERM, a failed command) or a rollback that could not
install used to leave the service stopped until a person looked. Each case runs the real
deploy_from_main.sh against the throwaway repository of the deploy harness (recording
fakes; no host, no systemd, no service).
"""
from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

import rollback_source_base as base

UNITS = {"b14": "padiem-b14.service", "p01": "padiem-p01.service", **base.UNITS}
TIMER = "padiem-chat-cron-com2.timer"
SIGNALS = {"TERM": 143, "HUP": 129}

# before_<verb>_<unit> / after_<verb>_<unit>: one step of a test around one systemctl
# call. It is removed before it runs, so it happens once. $1 is the deploy's own PID.
SYSTEMCTL = """#!/usr/bin/env bash
step() {
  local hook="$FAKE_ROOT/hook_$1"
  [[ -f $hook ]] || return 0
  mv "$hook" "$hook.ran"
  bash "$hook.ran" "$PPID"
}
if [[ $1 == start || $1 == stop ]]; then step "before_$1_$2"; fi
# old_pid_<unit>: how many more looks still find the old process.
if [[ "$1 $3" == "show MainPID" && -s "$FAKE_ROOT/old_pid_$5" ]]; then
  left=$(cat "$FAKE_ROOT/old_pid_$5")
  if (( left > 0 )); then echo $((left - 1)) > "$FAKE_ROOT/old_pid_$5"; echo 77; exit 0; fi
fi
"$FAKE_SYSTEMCTL_BASE" "$@"
status=$?
if [[ $1 == start || $1 == stop ]]; then step "after_$1_$2"; fi
exit "$status"
"""

# The harness wrapper plus the traps main() arms.
WRAPPER = base.HARNESS.APPLY_WRAPPER.replace(
    'run_deploy "$1"\n',
    'PADIEM_COM2_DEPLOY_REEXEC_COPY="$STATE_DIR/no-copy"\n'
    'if declare -F arm_exit_traps >/dev/null; then arm_exit_traps; else\n'
    "  trap cleanup_deploy EXIT; trap 'exit 130' INT; trap 'exit 143' TERM\n"
    'fi\n'
    'run_deploy "$1"\n',
)


class NeverLeftStoppedHarness(base.RollbackSourceHarness):
    def setUp(self) -> None:
        super().setUp()
        self.env["FAKE_SYSTEMCTL_BASE"] = self.systemctl.as_posix()
        self.systemctl = self.tmp / "hooked-systemctl"
        self.systemctl.write_text(SYSTEMCTL, encoding="utf-8")
        self.systemctl.chmod(0o755)
        original = base.HARNESS.APPLY_WRAPPER
        base.HARNESS.APPLY_WRAPPER = WRAPPER
        self.addCleanup(setattr, base.HARNESS, "APPLY_WRAPPER", original)
        self.release("B", *base.ORDER)

    def hook(self, name: str, text: str) -> None:
        (self.fakes / f"hook_{name}").write_text(text + "\n", encoding="utf-8")

    def state_of(self, unit: str) -> str:
        path = self.fakes / f"state_{unit}"
        return path.read_text(encoding="utf-8").strip() if path.exists() else "1"

    def assert_all_on(self) -> None:
        off = [name for name, unit in UNITS.items() if self.state_of(unit) != "1"]
        self.assertEqual(off, [], self.out)

    def lines(self, prefix: str) -> list[str]:
        return [row for row in self.out.splitlines() if row.startswith(f"COM2_DEPLOY_{prefix}")]


class CutOffTest(NeverLeftStoppedHarness):
    def _cut(self, hook: str, service: str, text: str = 'kill -{signal} "$1"') -> None:
        """The same cut by each signal: the service is back on its last good release."""
        for signal, code in SIGNALS.items():
            with self.subTest(signal=signal):
                self.hook(hook, text.format(signal=signal))
                self.apply("B", code=code)
                self.assert_all_on()
                if service != "p01":
                    self.assertEqual(self.running()[service], "A", self.out)
                self.assertLessEqual(self._started(UNITS[service]), 2, self.out)
                self.assertEqual(len(self.lines(f"SERVICE_UP={service} ")), 1, self.out)

    def test_cut_right_after_the_stop(self) -> None:
        for service in base.ORDER:
            with self.subTest(service=service):
                self._cut(f"after_stop_{UNITS[service]}", service)

    def test_cut_right_before_the_start(self) -> None:
        for service in base.ORDER:
            with self.subTest(service=service):
                self._cut(f"before_start_{UNITS[service]}", service)

    def test_cut_during_the_chat_install(self) -> None:
        self._cut("chat", "chat", 'if [[ $2 == *--switch* ]]; then rm "$FAKE_ROOT/hook_chat"; kill -{signal} "$1"; fi')

    def test_cut_during_the_engine_install_keeps_the_release_that_ran(self) -> None:
        # The fake installer leaves the link alone and a snapshot nobody finished.
        live = os.path.realpath(self.p01 / "app")
        self.hook("p01", 'rm "$FAKE_ROOT/hook_p01"; kill -TERM "$(ps -o ppid= -p "$PPID" | tr -d " ")"')
        self.apply("B", code=143)
        self.assert_all_on()
        self.assertEqual(os.path.realpath(self.p01 / "app"), live, self.out)

    def test_a_cut_before_the_stop_restarts_nothing(self) -> None:
        self.hook("chat", 'if [[ $2 == *--prepare* ]]; then kill -TERM "$1"; fi')
        self.apply("B", code=143)
        self.assert_all_on()
        self.assertNotIn(f"systemctl stop {UNITS['chat']}", self._calls())
        self.assertEqual(self._started(UNITS["chat"]), 0, self.out)

    def test_the_connection_is_gone_and_nothing_can_be_printed(self) -> None:
        # No signal at all: the reader of the output went away while Chat was off.
        self.second = self.sha["B"]
        self.log.unlink(missing_ok=True)
        gone = self.fakes / "reader_gone"
        self.hook(f"after_stop_{UNITS['chat']}", f"touch '{gone}'; sleep 1")
        real_run = subprocess.run

        def run(command, **kwargs):
            if command[:2] != [base.HARNESS.BASH_BIN, "-c"]:
                return real_run(command, **kwargs)
            kwargs.pop("capture_output")
            timeout = kwargs.pop("timeout")
            kwargs.pop("check")
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)
            reader = subprocess.Popen(
                [base.HARNESS.BASH_BIN, "-c", f"while [[ ! -e '{gone}' ]]; do read -r -t 0.1 _ || true; done"],
                stdin=process.stdout)
            process.stdout.close()
            reader.wait(timeout=timeout)
            return subprocess.CompletedProcess(command, process.wait(timeout=timeout), "", "")

        self.addCleanup(setattr, subprocess, "run", real_run)
        subprocess.run = run
        result = self._run_apply(timeout=base.TIMEOUT)
        subprocess.run = real_run
        self.out = "\n".join(self._calls())
        self.assertNotEqual(result.returncode, 0)
        self.assert_all_on()
        self.assertEqual(self.running()["chat"], "A", self.out)

    def test_the_timer_comes_back_only_when_it_was_on(self) -> None:
        for before in ("1", "0"):
            with self.subTest(timer=before):
                (self.fakes / f"state_{TIMER}").write_text(before + "\n", encoding="utf-8")
                self.hook(f"after_stop_{UNITS['chat']}", 'kill -HUP "$1"')
                self.apply("B", code=129)
                self.assert_all_on()
                self.assertEqual(self.state_of(TIMER), before, self.out)

    def test_a_cut_while_chat_is_already_going_back(self) -> None:
        # The new release never answers; the run is cut inside the rollback install.
        (self.fakes / "hook_chat").write_text(
            'if [[ $2 == *--switch* ]]; then touch "$FAKE_ROOT/ss_hide_8798"; fi\n'
            'if [[ $2 == *--apply* ]]; then rm "$FAKE_ROOT/hook_chat"; kill -TERM "$1"; exit 1; fi\n',
            encoding="utf-8")
        self.apply("B", code=143)
        self.assert_all_on()
        self.assertEqual(self.running()["chat"], "A", self.out)
        self.assertLessEqual(self._started(UNITS["chat"]), 3, self.out)

    def test_a_second_signal_does_not_stop_the_way_back(self) -> None:
        self.hook(f"after_stop_{UNITS['chat']}",
                  f"echo 'kill -TERM \"$1\"' > \"$FAKE_ROOT/hook_after_stop_{UNITS['chat']}\"; kill -HUP \"$1\"")
        self.apply("B", code=129)
        self.assert_all_on()

    def test_the_next_run_lands_what_the_cut_one_left(self) -> None:
        self.hook(f"after_stop_{UNITS['chat']}", 'kill -TERM "$1"')
        self.apply("B", code=143)
        self.apply("B")
        self.assertEqual(self.running(), dict.fromkeys(base.LINKED, "B"), self.out)


class FailedCommandTest(NeverLeftStoppedHarness):
    def old_process_stays(self, service: str, looks: int) -> None:
        # Each wait looks once: the deploy, the rollback and the last try.
        self.env["PADIEM_COM2_STOP_WAIT_TIMEOUT"] = "0"
        self.hook(f"after_stop_{UNITS[service]}", f"echo {looks} > \"$FAKE_ROOT/old_pid_{UNITS[service]}\"")

    def test_an_old_process_that_never_goes_gets_no_second_one_beside_it(self) -> None:
        self.old_process_stays("chat", 1000)
        self.apply("B", code=1)
        self.assertEqual(self._started(UNITS["chat"]), 0, self.out)
        self.assertEqual(len(self.lines("SERVICE_DOWN=chat ")), 1, self.out)

    def test_the_old_process_is_slow_to_go(self) -> None:
        self.old_process_stays("chat", 2)
        self.apply("B", code=1)
        self.assertEqual(self.summary()["chat"], "ROLLBACK_FAILED", self.out)
        self.assert_all_on()
        self.assertEqual(self.running()["chat"], "A", self.out)

    def test_the_rollback_install_fails(self) -> None:
        # Chat is switched to B, never answers, and the full install of A fails.
        (self.fakes / "hook_chat").write_text(
            'if [[ $2 == *--switch* ]]; then touch "$FAKE_ROOT/ss_hide_8798"; fi\n'
            'if [[ $2 == *--apply* ]]; then exit 1; fi\n', encoding="utf-8")
        self.apply("B", code=1)
        self.assertEqual(self.summary()["chat"], "ROLLBACK_FAILED", self.out)
        self.assert_all_on()
        self.assertEqual(self.running(), {"b14": "B", "chat": "A", "queue": "A", "executor": "A"}, self.out)
        self.assertEqual(self.lines("SERVICE_UP=chat "),
                         [f"COM2_DEPLOY_SERVICE_UP=chat release={self.sha['A']}"], self.out)
        self.assertEqual(self._started(UNITS["chat"]), 2, self.out)

    def test_a_service_that_cannot_start_is_named_and_not_tried_forever(self) -> None:
        self.hook(f"after_stop_{UNITS['chat']}", f"touch \"$FAKE_ROOT/fail_start_{UNITS['chat']}\"")
        self.apply("B", code=1)
        self.assertEqual(len(self.lines("SERVICE_DOWN=chat ")), 1, self.out)
        for service in ("b14", "p01", "queue", "executor"):
            self.assertEqual(len(self.lines(f"SERVICE_UP={service} ")), 1, self.out)
        # The deploy, the rollback and one last try.
        self.assertEqual(self._started(UNITS["chat"]), 3, self.out)

    def test_every_other_rollback_that_cannot_finish(self) -> None:
        for service in ("b14", "p01", "queue", "executor"):
            with self.subTest(service=service):
                self.old_process_stays(service, 2)
                self.apply("B", code=1)
                self.assertEqual(self.summary()[service], "ROLLBACK_FAILED", self.out)
                self.assert_all_on()


class OffBeforeTest(NeverLeftStoppedHarness):
    def test_a_service_that_was_off_is_not_switched_on_after_a_cut(self) -> None:
        unit = UNITS["chat"]
        (self.fakes / f"state_{unit}").write_text("0\n", encoding="utf-8")
        self.hook(f"after_stop_{unit}", 'kill -TERM "$1"')
        self.apply("B", code=143)
        self.assertEqual(self.state_of(unit), "0", self.out)
        self.assertEqual(self.lines("SERVICE_UP=chat"), [], self.out)
        self.assertEqual(self.lines("SERVICE_OFF="),
                         ["COM2_DEPLOY_SERVICE_OFF=chat reason=OFF_BEFORE_THIS_RUN"], self.out)


class NormalRunTest(NeverLeftStoppedHarness):
    def test_a_good_run_stops_and_starts_each_service_once_in_order(self) -> None:
        self.apply("B")
        moves = [line for line in self._calls() if line.startswith(("systemctl stop", "systemctl start"))]
        self.assertEqual(moves, [
            f"systemctl {verb} {UNITS[service]}" for service in base.ORDER for verb in ("stop", "start")], self.out)
        for word in ("SERVICE_UP", "SERVICE_DOWN", "SERVICE_OFF", "INTERRUPTED"):
            self.assertEqual(self.lines(word), [], self.out)
        self.assertEqual(self.running(), dict.fromkeys(base.LINKED, "B"), self.out)

    def test_main_arms_the_traps_the_cases_above_use(self) -> None:
        text = Path(base.HARNESS.SCRIPT).read_text(encoding="utf-8")
        main = text[text.index("\nmain() {"):text.index("\ndeploy_path_exclusion() {")]
        self.assertIn("arm_exit_traps", main)


if __name__ == "__main__":
    unittest.main()
