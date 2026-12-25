"""health.sh against stand-in commands: nothing here touches a real service or port."""
from __future__ import annotations

import importlib.util
import os
import re
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
KIT = HERE.parent
_SPEC = importlib.util.spec_from_file_location(
    "_padiem_test_bash_locator", HERE.parents[3] / "tests" / "_test_bash_locator.py")
_locator = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_locator)
BASH, BASH_SKIP_REASON = _locator.locate_test_bash()

STUBS = {
    # Every call that changes something is written down; the rest answer from the environment.
    "systemctl": """
case "$1" in
  is-active) [[ $3 == *executor* ]] && exit "${EXECUTOR_RC:-0}"; exit "${MESH_RC:-0}" ;;
  show) echo "${MAIN_PID-4242}" ;;
  kill) echo "$*" >> calls; exit "${KILL_RC:-0}" ;;
  *) echo "$*" >> calls ;;
esac
""",
    "ss": '[[ -z ${SS_RC:-} ]] || exit "$SS_RC"\n[[ -n ${PORT_CLOSED:-} ]] || echo "LISTEN 0 511 127.0.0.1:4443 0.0.0.0:*"\n',
    "curl": 'printf %s "${HTTP_CODE:-200}"\n[[ ${HTTP_CODE:-200} != 000 ]] || exit 28\n',
    "ps": 'echo "  ${AGE:-7200}"\n',
}
KILL = "kill --signal=SIGKILL padiem-meshcentral.service"
RESTART = "restart padiem-meshcentral.service"


def _line(seconds_ago: float, text: str) -> str:
    moment = datetime.fromtimestamp(time.time() - seconds_ago, timezone.utc)
    return f"{moment:%Y-%m-%dT%H:%M:%S}+0000 {text}\n"


def _fails(count: int) -> str:
    return "".join(
        _line(60 * (count - n), f"mc=NO_ANSWER executor=OK fails={n + 1} action=WAIT")
        for n in range(count)
    )


@unittest.skipIf(BASH is None, BASH_SKIP_REASON)
class Health(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        source = (KIT / "health.sh").read_text(encoding="utf-8")
        moved = source.replace("LOG=/opt/padiem/health.log\n", "LOG=./health.log\n")
        self.assertNotEqual(moved, source)
        self._script("health.sh", moved)
        (self.root / "stub").mkdir()
        for name, body in STUBS.items():
            self._script(f"stub/{name}", "#!/usr/bin/env bash\n" + body)
        self.log = self.root / "health.log"

    def _script(self, name: str, text: str):
        path = self.root / name
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def _run(self, before: str = "", **env) -> tuple[str, list[str]]:
        """The line this run wrote, without its time, and the calls that change something."""
        self.log.write_text(before, encoding="utf-8", newline="\n")
        calls = self.root / "calls"
        calls.write_text("", encoding="utf-8")
        clean = {k: v for k, v in os.environ.items() if k != "MESH_HEALTH_RESTART_NO_ANSWER"}
        done = subprocess.run(
            [BASH, "-c", 'PATH="$PWD/stub:$PATH" exec bash ./health.sh'], cwd=self.root,
            env={**clean, **env}, text=True, encoding="utf-8", capture_output=True,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), len(before.splitlines()) + 1)
        stamp, _, rest = lines[-1].partition(" ")
        self.assertRegex(stamp, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}$")
        return rest, calls.read_text(encoding="utf-8").splitlines()

    def _no_answer(self, before: str, **env):
        return self._run(before, HTTP_CODE="000", **env)

    def test_what_it_did_before_is_unchanged(self):
        for env, line, calls in (
            ({}, "mc=OK executor=OK", []),
            ({"EXECUTOR_RC": "3"}, "mc=OK executor=INACTIVE", []),
            ({"MESH_RC": "3"}, "mc=INACTIVE executor=OK", []),
            ({"MESH_RC": "3", "PORT_CLOSED": "1"}, "mc=INACTIVE executor=OK", []),
            ({"PORT_CLOSED": "1"}, "mc=PORT_DOWN executor=OK", [RESTART]),
        ):
            for switch in ("off", "on"):
                with self.subTest(env=env, switch=switch):
                    self.assertEqual(
                        self._run(MESH_HEALTH_RESTART_NO_ANSWER=switch, **env), (line, calls))

    def test_an_error_page_is_an_answer(self):
        for code in ("302", "404", "500"):
            self.assertEqual(self._run(_fails(5), HTTP_CODE=code)[0], "mc=OK executor=OK")

    def test_a_failed_look_restarts_nothing(self):
        self.assertEqual(self._run(SS_RC="1"), ("mc=CHECK_FAILED executor=OK", []))

    def test_the_third_failure_in_a_row_is_only_recorded_by_default(self):
        for switch in ({}, {"MESH_HEALTH_RESTART_NO_ANSWER": "off"},
                       {"MESH_HEALTH_RESTART_NO_ANSWER": "1"}):
            line, calls = self._no_answer(_fails(2), **switch)
            self.assertEqual(line, "mc=NO_ANSWER executor=OK fails=3 action=WOULD_KILL")
            self.assertEqual(calls, [])

    def test_switched_on_it_ends_the_process_on_the_third_failure(self):
        on = {"MESH_HEALTH_RESTART_NO_ANSWER": "on"}
        for earlier, fails in ((0, 1), (1, 2)):
            line, calls = self._no_answer(_fails(earlier), **on)
            self.assertEqual((line, calls), (
                f"mc=NO_ANSWER executor=OK fails={fails} action=WAIT", []))
        line, calls = self._no_answer(_fails(2), **on)
        self.assertEqual((line, calls), (
            "mc=NO_ANSWER executor=OK fails=3 action=KILLED", [KILL]))
        self.assertIn(" fails=3 ", self._no_answer(_fails(6), **on)[0])
        line, _ = self._no_answer(_fails(2), KILL_RC="1", **on)
        self.assertTrue(line.endswith("action=KILL_FAILED"), line)

    def test_the_row_is_broken_by_an_answer_a_kill_a_new_process_or_time(self):
        on = {"MESH_HEALTH_RESTART_NO_ANSWER": "on"}
        for name, before, env in (
            ("answer", _fails(2) + _line(30, "mc=OK executor=OK"), {}),
            ("kill", _fails(2) + _line(30, "mc=NO_ANSWER executor=OK fails=3 action=KILLED"), {}),
            ("new process", _fails(2), {"AGE": "30"}),
            ("an hour ago", _line(3700, "mc=NO_ANSWER executor=OK fails=1 action=WAIT") * 2, {}),
            ("unreadable time", "someday mc=NO_ANSWER executor=OK\n" * 2, {}),
        ):
            with self.subTest(name):
                self.assertEqual(self._no_answer(before, **on, **env), (
                    "mc=NO_ANSWER executor=OK fails=1 action=WAIT", []))

    def test_a_young_process_or_one_of_unknown_age_is_left_alone(self):
        recent = "".join(_line(s, "mc=NO_ANSWER executor=OK fails=1 action=WAIT") for s in (60, 30))
        for env in ({"AGE": "119"}, {"AGE": "120"}, {"MAIN_PID": "0"}, {"AGE": "?"}):
            with self.subTest(env=env):
                line, calls = self._no_answer(recent, MESH_HEALTH_RESTART_NO_ANSWER="on", **env)
                self.assertTrue(line.endswith("fails=3 action=HELD_YOUNG"), line)
                self.assertEqual(calls, [])
        line, _ = self._no_answer(recent, MESH_HEALTH_RESTART_NO_ANSWER="on", AGE="130")
        self.assertTrue(line.endswith("action=KILLED"), line)

    def test_three_restarts_in_an_hour_is_the_limit(self):
        killed = "mc=NO_ANSWER executor=OK fails=3 action=KILLED"
        down = "mc=PORT_DOWN executor=OK"
        for past, action in (
            ([(3000, killed), (2000, down)], "KILLED"),
            ([(3000, killed), (2000, down), (1000, killed)], "HELD_LIMIT"),
            ([(3700, killed), (2000, down), (1000, killed)], "KILLED"),
        ):
            before = "".join(_line(*item) for item in past) + _fails(2)
            line, calls = self._no_answer(before, MESH_HEALTH_RESTART_NO_ANSWER="on")
            self.assertTrue(line.endswith(f"action={action}"), line)
            self.assertEqual(calls, [KILL] if action == "KILLED" else [])

    def test_the_log_keeps_its_last_5000_lines(self):
        self.log.write_text("".join(f"{n} mc=OK executor=OK\n" for n in range(5000)),
                            encoding="utf-8", newline="\n")
        subprocess.run([BASH, "-c", 'PATH="$PWD/stub:$PATH" exec bash ./health.sh'],
                       cwd=self.root, check=True)
        lines = self.log.read_text(encoding="utf-8").splitlines()
        self.assertEqual((len(lines), lines[0]), (5000, "1 mc=OK executor=OK"))
        self.assertFalse((self.root / "health.log.tmp").exists())


@unittest.skipIf(BASH is None, BASH_SKIP_REASON)
class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.units = self.root / "units"
        self.bin.mkdir()
        self.units.mkdir()
        kit = self.root / "kit"
        kit.mkdir()
        for name in ("health.sh", "padiem-mesh-health.service", "padiem-mesh-health.timer"):
            (kit / name).write_bytes((KIT / name).read_bytes())
        source = (KIT / "install.sh").read_text(encoding="utf-8")
        for old, new in (("script=/opt/padiem/bin/", "script=../bin/"),
                         ("units_dir=/etc/systemd/system", "units_dir=../units"),
                         ("[[ ${EUID} -eq 0 ]] || fail ROOT_REQUIRED", ":")):
            self.assertIn(old, source)
            source = source.replace(old, new)
        (kit / "install.sh").write_text(source, encoding="utf-8", newline="\n")
        stub = kit / "stub"
        stub.mkdir()
        for name in ("systemctl", "curl", "ss", "ps"):
            (stub / name).write_text('#!/usr/bin/env bash\necho "$*" >> calls\n',
                                     encoding="utf-8", newline="\n")
            (stub / name).chmod(0o755)
        self.kit = kit

    def _install(self, *arguments) -> str:
        return subprocess.run(
            [BASH, "-c", 'PATH="$PWD/stub:$PATH" exec bash ./install.sh "$@"', "install", *arguments],
            cwd=self.kit, check=True, text=True, encoding="utf-8", capture_output=True,
        ).stdout

    def test_the_default_changes_nothing(self):
        (self.bin / "health.sh").write_text("old\n", encoding="utf-8", newline="\n")
        out = self._install()
        self.assertIn("MESH_HEALTH_INSTALL=DRY_RUN", out)
        self.assertIn("STATE=REPLACE", out)
        self.assertEqual([p.name for p in self.bin.iterdir()], ["health.sh"])
        self.assertEqual((self.bin / "health.sh").read_text(encoding="utf-8"), "old\n")
        self.assertEqual(list(self.units.iterdir()), [])

    def test_the_old_script_and_the_units_on_the_host_are_kept(self):
        (self.bin / "health.sh").write_text("old\n", encoding="utf-8", newline="\n")
        (self.units / "padiem-mesh-health.timer").write_text("host copy\n", encoding="utf-8")
        out = self._install("--apply")
        self.assertIn("UNIT=padiem-mesh-health.timer STATE=KEPT_DIFFERS", out)
        self.assertIn("MESH_HEALTH_INSTALL=PASS", out)
        self.assertEqual((self.bin / "health.sh").read_bytes(), (KIT / "health.sh").read_bytes())
        self.assertEqual((self.bin / "health.sh.bak").read_text(encoding="utf-8"), "old\n")
        self.assertEqual(
            (self.units / "padiem-mesh-health.timer").read_text(encoding="utf-8"), "host copy\n")
        self.assertTrue((self.units / "padiem-mesh-health.service").is_file())
        self.assertEqual((self.kit / "calls").read_text(encoding="utf-8"), "daemon-reload\n")
        # Again with a newer script: the first .bak stays the host's own.
        self.assertIn("STATE=SAME", self._install("--apply"))
        with (self.kit / "health.sh").open("a", encoding="utf-8", newline="\n") as handle:
            handle.write("# newer\n")
        self._install("--apply")
        self.assertEqual((self.bin / "health.sh.bak").read_text(encoding="utf-8"), "old\n")
        self.assertEqual(len(list(self.bin.glob("health.sh.bak.*"))), 1)

    def test_it_never_starts_or_restarts_a_unit(self):
        source = (KIT / "install.sh").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"systemctl [a-z-]+", source), ["systemctl daemon-reload"])


class Units(unittest.TestCase):
    def test_the_service_runs_the_script_with_the_switch_off(self):
        unit = (KIT / "padiem-mesh-health.service").read_text(encoding="utf-8")
        self.assertIn("Type=oneshot\n", unit)
        self.assertIn("ExecStart=/opt/padiem/bin/health.sh\n", unit)
        self.assertIn("Environment=MESH_HEALTH_RESTART_NO_ANSWER=off\n", unit)
        timer = (KIT / "padiem-mesh-health.timer").read_text(encoding="utf-8")
        self.assertIn("OnCalendar=minutely\n", timer)
        self.assertIn("Unit=padiem-mesh-health.service\n", timer)


if __name__ == "__main__":
    unittest.main()
