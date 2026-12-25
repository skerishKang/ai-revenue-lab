"""The update buttons' commands are commands to every program that decides whether to run one.

The queue hands a user-mode command to the PC's helper only when it can read it, the helper runs only
what it can read, and the executor of the old path does the same. All three are the real functions.
"""
import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))

from app.pc_helper_update_routes import _control_text, control_command  # noqa: E402
from claw_connect.helper_direct_jobs import build_request  # noqa: E402
from claw_connect.user_session_helper import powershell_envelope, windows_powershell_executable  # noqa: E402
from kagent.local_agent_oracle_user_mode import run_user_mode_command  # noqa: E402
from pc_helper_command_store import direct_command  # noqa: E402

BUTTONS = {"auto_on": {"auto": True}, "auto_off": {"auto": False}, "update": {"version": "0.4.0-rc2"}}


def queue_gives_it_to_the_helper(text):
    return direct_command({"kind": "command", "user_mode": True, "command_text": text}, None)


def helper_reads(text):
    request = build_request({"dispatch_id": "dsp_" + "a" * 32, "kind": "command", "read_only": False,
                             "command_text": text}, b"s" * 32)
    return None if request is None else (request.shell, request.command)


def executor_reads(text):
    """What the old path would send to the helper's pipe, or None when it ends without sending."""
    sent = []

    class Stopped(Exception):
        pass

    def client(**request):
        sent.append((request["shell"], request["command"]))
        raise Stopped

    executor = SimpleNamespace(_command_port=object(), build_user_helper_pipe_client_ps=client)
    dispatch = SimpleNamespace(dispatch_id="dsp_" + "a" * 32, command_text=text, nonce="n")
    outcome = run_user_mode_command(executor, dispatch, additional_cancel_probe=None,
                                    outcome_type=lambda **fields: fields, channel_refused=RuntimeError)
    assert outcome["termination"] == "not_executed"  # this test's client never runs anything
    return sent[0] if sent else None


@pytest.mark.parametrize("button", BUTTONS)
def test_all_three_accept_the_real_command(button):
    text, script = control_command(**BUTTONS[button]), _control_text(**BUTTONS[button])
    assert queue_gives_it_to_the_helper(text) is True
    assert helper_reads(text) == executor_reads(text) == ("powershell", script)


@pytest.mark.parametrize("button", BUTTONS)
def test_the_bare_script_was_accepted_by_none(button):
    script = _control_text(**BUTTONS[button])
    assert queue_gives_it_to_the_helper(script) is False
    assert helper_reads(script) is None and executor_reads(script) is None


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell")
@pytest.mark.parametrize("button", BUTTONS)
@pytest.mark.parametrize("starts", [True, False])
def test_the_exit_code_says_whether_the_updater_was_started(button, starts):
    """In the helper's own envelope, with every command that would touch this PC replaced by a stand-in."""
    stubs = (
        "function New-Item{};function Remove-ItemProperty{};"
        "function New-ItemProperty{param($Path,$Name,$Value,$PropertyType,[switch]$Force)"
        "[Console]::Out.WriteLine('set '+$Name+'='+$Value)};"
        "function schtasks.exe{[Console]::Out.WriteLine('run '+($args -join ' '));"
        "$global:LASTEXITCODE=" + ("0" if starts else "1") + "};")
    script = json.loads(control_command(**BUTTONS[button]))["command"]
    ran = subprocess.run(
        [windows_powershell_executable(), "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(powershell_envelope(stubs + script).encode("utf-16-le")).decode()],
        capture_output=True, text=True, encoding="utf-8", timeout=60, creationflags=0x08000000)
    said = {"auto_on": "set AutoUpdate=1", "auto_off": "set AutoUpdate=0",
            "update": "set ManualVersion=0.4.0-rc2"}[button]
    assert ran.stdout.splitlines() == [said, "run /Run /TN \\Padiem\\PadiemUserHelperUpdater"], ran.stderr
    assert (ran.returncode == 0) is starts
