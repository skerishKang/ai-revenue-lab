"""#9705: the Chat restart does its preparation beside the running unit, and the build ships bytecode.

Each case runs deploy_from_main.sh through the harness of test_deploy_from_main (a throwaway
repository, recording fakes, no host, no service). The chat installer of the fixture is a
recording fake with two switches: a failing --prepare, and a failing --switch.

What must hold:
* the unit is stopped only after the preparation passed, and a failed preparation ends the run
  without a stop, a start or a rollback (the running service is untouched);
* inside the stop window the installer is called once, for the switch only;
* the mirror carries compiled bytecode that the service user can read and that Python accepts
  without compiling again.
"""
from __future__ import annotations

import importlib.util
import os
import re
import struct
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location("_harness_for_prepare_9705", HERE / "test_deploy_from_main.py")
_HARNESS = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_HARNESS)

TIMEOUT = 180  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)
UNIT = "padiem-chat-com2.service"

FAKE_CHAT_INSTALL = """#!/usr/bin/env bash
set -euo pipefail
echo "install chat $*" >> "$FAKE_LOG"
mode=${1#--}
if [[ -f "$FAKE_ROOT/fail_install_$mode" ]]; then exit 1; fi
exit 0
"""


def _chat_install_calls(calls):
    return [call for call in calls if call.startswith("install chat")]


class _PrepareHarness(_HARNESS.DeployHarness):
    def _write_base(self) -> None:
        super()._write_base()
        # Replace the fixture installer with one that can fail per mode.
        self._write("deploy/host-com2/chat/install.sh", FAKE_CHAT_INSTALL)

    def _fail_install(self, mode: str) -> None:
        (self.fakes / ("fail_install_" + mode)).write_text("1\n", encoding="utf-8")


class PrepareBeforeStopTest(_PrepareHarness):
    scenario = "chat"

    def test_the_preparation_runs_before_the_stop_and_the_switch_inside_it(self) -> None:
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self._calls()
        installs = _chat_install_calls(calls)
        stage = self.previous.parent / "src" / self.second
        self.assertEqual(installs, [
            f"install chat --prepare --source-root {stage.as_posix()}",
            f"install chat --switch --source-root {stage.as_posix()}",
        ])
        stop = calls.index("systemctl stop " + UNIT)
        start = calls.index("systemctl start " + UNIT)
        self.assertLess(calls.index(installs[0]), stop)
        self.assertLess(stop, calls.index(installs[1]))
        self.assertLess(calls.index(installs[1]), start)
        self.assertFalse([call for call in installs if "--apply" in call], "the forward path never runs the whole installer")

    def test_a_failed_preparation_leaves_the_running_unit_alone(self) -> None:
        self._fail_install("prepare")
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = self._calls()
        self.assertEqual(len(_chat_install_calls(calls)), 1, calls)
        self.assertNotIn("systemctl stop " + UNIT, calls)
        self.assertNotIn("systemctl start " + UNIT, calls)
        self.assertIn("COM2_DEPLOY_CHAT_PREPARE=FAILED SERVICE_UNTOUCHED=YES", result.stdout)
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:PREPARE_FAILED", result.stdout)
        self.assertNotIn("ROLLBACK", result.stdout)
        # The fake keeps a unit's state in a file once a stop or start touched it.
        self.assertFalse((self.fakes / ("state_" + UNIT)).exists())
        timing = [line for line in result.stdout.splitlines() if line.startswith("COM2_DEPLOY_RESTART_TIMING=")]
        self.assertEqual(len(timing), 1, timing)
        self.assertTrue(timing[0].endswith(" status=3"), timing[0])

    def test_a_failed_switch_still_rolls_back_with_the_whole_installer(self) -> None:
        self._fail_install("switch")
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stderr)
        calls = self._calls()
        installs = _chat_install_calls(calls)
        self.assertEqual([call.split(" ")[2] for call in installs], ["--prepare", "--switch", "--apply"], installs)
        self.assertIn((self.previous / self.first).as_posix(), installs[2])
        self.assertEqual(calls.count("systemctl stop " + UNIT), 2, calls)
        self.assertIn("COM2_DEPLOY_SUMMARY=chat:ROLLBACK", result.stdout)


class PrepareEndsRunTest(_PrepareHarness):
    # The restart-policy change selects all four services: Chat is restarted third
    # (b14 -> p01 -> chat -> queue), so the run has services both ahead of the failing
    # Chat and behind it. Chat used to be first and the engine second.
    scenario = "common_unit_policy"

    def test_the_services_after_the_untouched_failure_are_not_attempted(self) -> None:
        self._fail_install("prepare")
        result = self._run_apply(timeout=TIMEOUT)
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(
            "COM2_DEPLOY_SUMMARY=chat:PREPARE_FAILED p01:PASS b14:PASS queue:NOT_ATTEMPTED",
            result.stdout,
        )
        calls = self._calls()
        # B14 and the engine are ahead of Chat in the restart order and are done.
        self.assertTrue([call for call in calls if call.startswith("install b14")], calls)
        self.assertTrue([call for call in calls if call.startswith("install p01")], calls)
        # The queue is behind Chat: an untouched failure ends the run before it.
        self.assertFalse([call for call in calls if call.startswith("install mesh-queue-backup")], calls)
        self.assertNotIn("systemctl stop padiem-mesh-queue.service", calls)


@unittest.skipIf(_HARNESS.BASH_BIN is None, _HARNESS.BASH_BIN_SKIP_REASON)
class BytecodeInTheMirrorTest(_PrepareHarness):
    scenario = "chat"
    base_extra = {"apps/padiem-chat/app/broken_module.py": "def (:\n"}

    def setUp(self) -> None:
        super().setUp()
        self.stage = self._stage_dir()
        self.env["PADIEM_COM2_CHAT_VENV_PYTHON"] = Path(sys.executable).as_posix()

    def _stage_only(self):
        return self._run_main(
            self.second, "--stage-only", "--ops-checkout", self.ops.as_posix(),
            "--state-dir", self.state.as_posix(), "--chat-db", self.db.as_posix())

    def _pyc(self) -> Path:
        found = sorted((self.stage / self.second / "apps/padiem-chat/app/__pycache__").glob("chat_marker.*.pyc"))
        self.assertEqual(len(found), 1, found)
        return found[0]

    def test_the_mirror_is_compiled_before_it_is_published(self) -> None:
        result = self._stage_only()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertRegex(out, r"COM2_DEPLOY_BYTECODE=(COMPILED|PARTIAL) FILES=[1-9]")
        pyc = self._pyc()
        # checked-hash: bit 0 (hash based) and bit 1 (check the source) are both set.
        self.assertEqual(struct.unpack("<4sI", pyc.read_bytes()[:8])[1], 3)
        if os.name == "posix":
            self.assertTrue(pyc.stat().st_mode & 0o004, "the service user must be able to read it")
            self.assertTrue(pyc.parent.stat().st_mode & 0o005)
            self.assertFalse(pyc.stat().st_mode & 0o022, "nobody but the owner writes it")

    def test_python_loads_it_and_does_not_compile_again(self) -> None:
        self.assertEqual(self._stage_only().returncode, 0)
        source = self.stage / self.second / "apps/padiem-chat/app/chat_marker.py"
        pyc = self._pyc()
        before = pyc.stat().st_mtime_ns
        # The file's timestamp is not what makes the bytecode valid: touching it changes
        # nothing, so a deploy that rewrites timestamps cannot send the service back to compiling.
        later = source.stat().st_mtime + 3600  # tier-limit-keep: 6 시험 값: 한 시간 뒤 시각
        os.utime(source, (later, later))
        probe = subprocess.run(
            [sys.executable, "-v", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import app.chat_marker",
             str(self.stage / self.second / "apps/padiem-chat")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=TIMEOUT,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(probe.returncode, 0, probe.stderr[-400:])
        lines = [line for line in probe.stderr.splitlines() if "chat_marker" in line]
        self.assertTrue(any(" matches " in line and line.endswith("chat_marker.py") for line in lines), lines)
        self.assertTrue(any(re.search(r"code object from '[^']*chat_marker\.cpython-\d+\.pyc'", line) for line in lines), lines)
        self.assertFalse(any(re.search(r"code object from [^']*chat_marker\.py$", line) for line in lines), lines)
        self.assertEqual(pyc.stat().st_mtime_ns, before, "importing must not rewrite it")

    def test_a_mirror_staged_before_this_step_gets_its_bytecode_on_the_next_run(self) -> None:
        self.assertEqual(self._stage_only().returncode, 0)
        pycache = self._pyc().parent
        for item in pycache.iterdir():
            item.unlink()
        again = self._stage_only()
        out = again.stdout + again.stderr
        self.assertEqual(again.returncode, 0, out)
        self.assertIn("COM2_DEPLOY_SOURCE_STAGED=CACHED", out)
        self.assertRegex(out, r"COM2_DEPLOY_BYTECODE=(COMPILED|PARTIAL) FILES=[1-9]")
        self._pyc()

    def test_one_module_that_does_not_compile_is_reported_and_stops_nothing(self) -> None:
        result = self._stage_only()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertRegex(out, r"COM2_DEPLOY_BYTECODE=PARTIAL FILES=[1-9]\d* COMPILE_STATUS=[1-9]")
        self._pyc()  # the other modules were compiled

    def test_a_host_without_the_chat_interpreter_stages_as_before(self) -> None:
        self.env["PADIEM_COM2_CHAT_VENV_PYTHON"] = (self.tmp / "no-such-python").as_posix()
        result = self._stage_only()
        out = result.stdout + result.stderr
        self.assertEqual(result.returncode, 0, out)
        self.assertIn("COM2_DEPLOY_BYTECODE=SKIPPED reason=NO_CHAT_PYTHON", out)
        self.assertFalse(list((self.stage / self.second).rglob("*.pyc")))


if __name__ == "__main__":
    unittest.main()
