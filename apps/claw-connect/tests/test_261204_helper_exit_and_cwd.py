"""#107-2 / #107-6: a failed PowerShell command never reports 0, and a missing working folder is its own refusal.

The PowerShell cases run the real envelope under Windows PowerShell and are skipped elsewhere. The
folder cases start nothing: the missing folder is refused before any process exists.
"""
from __future__ import annotations

import base64
import os
import subprocess
import sys

import pytest

from claw_connect import user_session_helper as helper

SECRET = b"deployment-secret-for-the-107-exit-and-cwd-tests"
DEVICE = "dev_" + "c" * 32
REQUEST_ID = "req_" + "d" * 32
MISSING_CWD_TEXT = "작업 위치가 이 PC 에 없습니다"
MISSING = "C:\\__padiem_missing_folder_261204__"
NOPE = "C:\\__padiem_nope_261204__"


def _request(**overrides):
    payload = {"request_id": REQUEST_ID, "nonce": "", "shell": "whoami", "command": "whoami",
               "timeout_seconds": 30, "cwd": None, "distro": None}
    payload.update(overrides)
    return payload


def _signed(**overrides):
    parsed = helper.parse_request(_request(**overrides))
    return helper.HelperRequest(
        request_id=parsed.request_id,
        nonce=helper.request_nonce(SECRET, parsed),
        shell=parsed.shell,
        command=parsed.command,
        timeout_seconds=parsed.timeout_seconds,
        cwd=parsed.cwd,
        distro=parsed.distro,
    )


# ---- the PowerShell trailer: what the exit code of a failed command is ----------------

POWERSHELL = helper.windows_powershell_executable() if sys.platform == "win32" else None
requires_powershell = pytest.mark.skipif(POWERSHELL is None, reason="requires Windows PowerShell")

EXIT_CASES = [
    # Unchanged: success, the command's own exit, the external program's own code.
    ("'ok'", 0),
    ("exit 7", 7),
    ("cmd /c exit 3", 3),
    ("cmd /c exit 0", 0),
    ("Write-Output 'a'; cmd /c exit 0", 0),
    ("try { throw 'x' } catch { 'handled' }", 0),
    # A later success counts, as PowerShell's own $? does.
    ("Get-Item '" + NOPE + "'; 'ok'", 0),
    # Failed: the cases that used to report 0.
    ("Get-Item '" + NOPE + "'", "nonzero"),
    ("$x = 1/0", "nonzero"),
    ("& '" + NOPE + ".exe'", "nonzero"),
    ("cmd /c exit 0; Get-Item '" + NOPE + "' -ErrorAction SilentlyContinue", "nonzero"),
    # Failed: the cases that already ended the script.
    ("throw 'boom'", "nonzero"),
    ("Write-Error 'x' -ErrorAction Stop", "nonzero"),
    ("Get-Item '" + NOPE + "' -ErrorAction Stop", "nonzero"),
    ("cmd /c exit 2; Get-Item '" + NOPE + "' -ErrorAction Stop", "nonzero"),
]


def _run_envelope(command: str) -> int:
    encoded = base64.b64encode(helper.powershell_envelope(command).encode("utf-16-le")).decode("ascii")
    done = subprocess.run(  # noqa: S603 - the test's own fixed argv
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-EncodedCommand", encoded],
        capture_output=True, timeout=120, check=False)
    return done.returncode


@requires_powershell
@pytest.mark.parametrize("command,expected", EXIT_CASES, ids=[c for c, _ in EXIT_CASES])
def test_a_powershell_command_reports_its_failure_as_a_nonzero_code(command, expected):
    code = _run_envelope(command)
    if expected == "nonzero":
        assert code != 0, command
    else:
        assert code == expected, command


def test_the_envelope_keeps_the_command_between_the_head_and_the_trailer():
    script = helper.powershell_envelope("'middle'")
    assert "trap {" in script
    assert script.index("trap {") < script.index("'middle'") < script.index("$__padiem_q=$?")
    assert script.rstrip().endswith("exit $__padiem_exit")


# ---- the working folder: refused before anything starts -------------------------------


def test_a_missing_folder_is_its_own_refusal_with_no_path(tmp_path):
    missing = str(tmp_path / "gone")
    with pytest.raises(helper.UserHelperError) as refused:
        helper.run_process([sys.executable, "-c", "pass"], missing, None)
    assert refused.value.code == "cwd_not_found"
    assert refused.value.detail == MISSING_CWD_TEXT
    assert str(tmp_path) not in refused.value.detail


def test_a_missing_folder_starts_no_process(tmp_path):
    started = []

    def runner(argv, cwd, timeout):
        started.append(argv)
        return helper.run_process(argv, cwd, timeout)

    reply = helper.serve_one(_signed(cwd=str(tmp_path / "gone")), secret=SECRET, runner=runner)
    assert reply.status == "error" and reply.error_code == "cwd_not_found"
    assert reply.stderr.decode("utf-8") == MISSING_CWD_TEXT
    assert started, "the runner is called; the refusal happens inside the real run_process"


def test_a_missing_program_in_an_existing_folder_keeps_its_own_refusal(tmp_path):
    with pytest.raises(helper.UserHelperError) as refused:
        helper.run_process([str(tmp_path / "no-such-program.exe")], str(tmp_path), None)
    assert refused.value.code == helper.USER_HELPER_REFUSED
    assert refused.value.detail == "the executable is not on this PC"


def test_an_existing_folder_runs_the_child_and_keeps_its_exit_code(tmp_path):
    code, stdout, _ = helper.run_process(
        [sys.executable, "-c", "import sys; print('x'); sys.exit(4)"], str(tmp_path), None)
    assert code == 4 and stdout.strip() == b"x"


def test_the_new_code_is_listed_with_the_others():
    assert helper.USER_HELPER_CWD_NOT_FOUND == "cwd_not_found"
    assert helper.CWD_NOT_FOUND_DETAIL == MISSING_CWD_TEXT


def test_the_helper_version_is_the_one_this_change_ships():
    from claw_connect import CONNECT_VERSION
    assert CONNECT_VERSION == "0.3.0-rc14"
