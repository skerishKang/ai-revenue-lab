"""Launcher shell behaviour, run in a real POSIX bash with fake git/systemd-run.

The generated launcher is the POSIX sh script the release copies to the COM2
host. These contracts run it for real (POSIX bash; Linux CI or WSL) with:

- a fake `git` that answers fetch/cat-file and returns a chosen deploy-script
  body for `show` (or fails / returns nothing);
- a fake `systemd-run` that records its arguments and executes the wrapped
  command synchronously, recording the command's exit code.

They pin:
- the deploy script is extracted into a fresh 0700 directory made by mktemp
  under the root-only base (/run by default; the test points the base at a
  scratch directory), the script itself is 0700;
- the directory disappears afterwards, whatever the deploy script's exit code;
- an extraction failure or an empty script stops before the unit is started;
- the deploy script's exit code is the wrapped command's exit code.
"""

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "release_chat.ps1"
SHA = "a" * 40
UNIT = "padiem-chat-release-20261222205749"

FAKE_GIT = '''#!/bin/sh
printf '%s\\n' "$*" >> "$LAUNCH_LOG/git_args.txt"
case " $* " in
  *" fetch "*) exit 0 ;;
  *" cat-file "*) exit 0 ;;
  *" show "*)
    if [ -f "$LAUNCH_LOG/git_show_fails" ]; then echo "fatal: bad object" >&2; exit 128; fi
    if [ -f "$LAUNCH_LOG/git_show_empty" ]; then exit 0; fi
    cat "$LAUNCH_SCRIPT_BODY"
    exit 0
    ;;
esac
exit 0
'''

FAKE_SYSTEMD_RUN = '''#!/bin/sh
: > "$LAUNCH_LOG/systemd_args.txt"
for a in "$@"; do printf 'ARG=%s\\n' "$a" >> "$LAUNCH_LOG/systemd_args.txt"; done
if [ -f "$LAUNCH_LOG/unit_start_fails" ]; then
  echo "Failed to start transient service unit" >&2
  exit 1
fi
prev=""
cmd=""
for a in "$@"; do
  if [ "$prev" = "-c" ]; then cmd=$a; fi
  prev=$a
done
/bin/bash -c "$cmd"
rc=$?
printf '%s\\n' "$rc" > "$LAUNCH_LOG/unit_rc.txt"
exit 0
'''

DEPLOY_BODY = '''#!/bin/sh
out="$LAUNCH_LOG/deploy_ran.txt"
printf 'ARGS=%s|%s|%s|%s\\n' "$1" "$2" "$3" "$4" >> "$out"
printf 'SCRIPT=%s\\n' "$0" >> "$out"
printf 'DIR=%s\\n' "$(dirname "$0")" >> "$out"
printf 'DIR_MODE=%s\\n' "$(stat -c '%a' "$(dirname "$0")")" >> "$out"
printf 'FILE_MODE=%s\\n' "$(stat -c '%a' "$0")" >> "$out"
exit "${FAKE_DEPLOY_RC:-0}"
'''


def _launcher_template():
    text = SCRIPT.read_text(encoding="utf-8")
    m = re.search(r"\$remoteShTemplate = @'\n(.*?)\n'@", text, re.S)
    if not m:
        raise AssertionError("launcher template missing from release_chat.ps1")
    return m.group(1)


def _bash():
    if os.name == "nt" or sys.platform.startswith("win"):
        return None
    return shutil.which("bash")


class LauncherBashRun(unittest.TestCase):
    def setUp(self):
        bash = _bash()
        if bash is None:
            self.skipTest("POSIX bash launcher test runs on Linux or WSL, not Windows")
        self.bash = bash
        self.tmp = Path(tempfile.mkdtemp(prefix="launcher-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.fakebin = self.tmp / "bin"
        self.log = self.tmp / "log"
        self.runbase = self.tmp / "run"
        for d in (self.fakebin, self.log, self.runbase):
            d.mkdir()
        self._write_tool("git", FAKE_GIT)
        self._write_tool("systemd-run", FAKE_SYSTEMD_RUN)
        self.body = self.tmp / "deploy_body.sh"
        self.body.write_text(DEPLOY_BODY, encoding="utf-8", newline="\n")
        self.launcher = self.tmp / "launcher.sh"
        sh = _launcher_template().replace("__SHA__", SHA).replace("__UNIT__", UNIT)
        self.launcher.write_text(sh, encoding="utf-8", newline="\n")

    def _write_tool(self, name, text):
        path = self.fakebin / name
        path.write_text(text, encoding="utf-8", newline="\n")
        path.chmod(0o755)

    def _run(self, deploy_rc=0):
        env = dict(os.environ)
        env["PATH"] = str(self.fakebin) + os.pathsep + env.get("PATH", "")
        env["LAUNCH_LOG"] = str(self.log)
        env["LAUNCH_SCRIPT_BODY"] = str(self.body)
        env["PADIEM_COM2_LAUNCHER_DIR"] = str(self.runbase)
        env["FAKE_DEPLOY_RC"] = str(deploy_rc)
        return subprocess.run(
            [self.bash, str(self.launcher)],
            capture_output=True, text=True, timeout=120, env=env,
        )

    def _deploy_ran(self):
        fields = {}
        for line in (self.log / "deploy_ran.txt").read_text(encoding="utf-8").splitlines():
            k, _, v = line.partition("=")
            fields[k] = v
        return fields

    def _leftovers(self):
        return sorted(p.name for p in self.runbase.iterdir())

    def test_success_uses_a_private_run_directory_and_cleans_up(self):
        result = self._run(0)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        fields = self._deploy_ran()
        run_dir = fields["DIR"]
        self.assertRegex(run_dir, "^" + re.escape(str(self.runbase)) + r"/padiem-deploy\.[A-Za-z0-9]{6}$")
        self.assertEqual(fields["SCRIPT"], run_dir + "/deploy_from_main.sh")
        self.assertEqual(fields["DIR_MODE"], "700", "the extracted script lives in a owner-only directory")
        self.assertEqual(fields["FILE_MODE"], "700")
        self.assertEqual(fields["ARGS"], f"{SHA}|--apply|--ops-checkout|/opt/padiem/com2-deploy/ops")
        self.assertEqual((self.log / "unit_rc.txt").read_text().strip(), "0")
        self.assertEqual(self._leftovers(), [], "the run directory must be removed after the unit ends")
        self.assertFalse(Path(run_dir).exists())
        self.assertFalse(self.launcher.exists(), "the launcher removes itself")
        args = (self.log / "systemd_args.txt").read_text(encoding="utf-8")
        self.assertIn("ARG=--unit=" + UNIT, args)
        self.assertIn("ARG=trap 'rm -rf -- " + run_dir + "' EXIT; bash " + run_dir + "/deploy_from_main.sh " + SHA, args)
        git_args = (self.log / "git_args.txt").read_text(encoding="utf-8")
        self.assertIn("show " + SHA + ":deploy/host-com2/deploy_from_main.sh", git_args)

    def test_failed_deploy_exit_code_is_kept_and_the_directory_is_removed(self):
        result = self._run(3)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.log / "unit_rc.txt").read_text().strip(), "3")
        self.assertEqual(self._leftovers(), [])
        self.assertTrue((self.log / "deploy_ran.txt").exists())

    def test_extraction_failure_does_not_start_the_unit(self):
        (self.log / "git_show_fails").write_text("1\n")
        result = self._run(0)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("COM2_LAUNCHER_FAILED reason=script_extract_failed", result.stdout)
        self.assertFalse((self.log / "systemd_args.txt").exists(), "the unit must not be started")
        self.assertFalse((self.log / "deploy_ran.txt").exists())
        self.assertEqual(self._leftovers(), [])
        self.assertFalse(self.launcher.exists())

    def test_empty_extraction_does_not_start_the_unit(self):
        (self.log / "git_show_empty").write_text("1\n")
        result = self._run(0)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("COM2_LAUNCHER_FAILED reason=script_extract_failed", result.stdout)
        self.assertFalse((self.log / "systemd_args.txt").exists(), "the unit must not be started")
        self.assertEqual(self._leftovers(), [])
        self.assertFalse(self.launcher.exists())

    def test_unit_start_failure_cleans_up(self):
        (self.log / "unit_start_fails").write_text("1\n")
        result = self._run(0)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("COM2_LAUNCHER_FAILED reason=unit_start_failed", result.stdout)
        self.assertEqual(self._leftovers(), [])
        self.assertFalse(self.launcher.exists())

    def test_the_ships_template_uses_run_as_default_base_and_never_tmp(self):
        template = _launcher_template()
        self.assertIn('PADIEM_COM2_LAUNCHER_DIR:-/run', template)
        self.assertIn('mktemp -d "$LAUNCH_DIR_BASE/padiem-deploy.XXXXXX"', template)
        self.assertNotIn("/tmp/padiem-deploy", template)


if __name__ == "__main__":
    unittest.main()
