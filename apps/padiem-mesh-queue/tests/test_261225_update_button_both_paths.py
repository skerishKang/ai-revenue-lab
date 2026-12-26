"""The update buttons' commands are commands to every program that decides whether to run one.

The queue hands a user-mode command to the PC's helper only when it can read it, the helper runs only
what it can read, and the executor of the old path does the same. All three are the real functions.
Then one command goes the whole way on the real server (door, queue, result store), and the route's
own reading of its result is what the presser is told.
"""
import asyncio
import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "claw-connect"))

from app.pc_helper_update_routes import _control_text, _outcome, control_command  # noqa: E402
from claw_connect.helper_direct_jobs import build_request  # noqa: E402
from claw_connect.user_session_helper import powershell_envelope, windows_powershell_executable  # noqa: E402
from kagent.local_agent_oracle_user_mode import run_user_mode_command  # noqa: E402
from pc_helper_command_store import direct_command  # noqa: E402
from test_9124_helper_commands import FUTURE, OWNER, _run, make_loop  # noqa: E402,F401  (make_loop is the fixture)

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
    # The updater's task has its stand-in name here, on both sides: no PC has a task of that name. (The folder of
    # shared test parts is loaded by its path, by conftest.py.)
    from install_sandbox import stand_in_names

    script = stand_in_names(json.loads(control_command(**BUTTONS[button]))["command"])
    ran = subprocess.run(
        [windows_powershell_executable(), "-NoProfile", "-NonInteractive", "-EncodedCommand",
         base64.b64encode(powershell_envelope(stubs + script).encode("utf-16-le")).decode()],
        capture_output=True, text=True, encoding="utf-8", timeout=60, creationflags=0x08000000)
    said = {"auto_on": "set AutoUpdate=1", "auto_off": "set AutoUpdate=0",
            "update": "set ManualVersion=0.4.0-rc2"}[button]
    assert ran.stdout.splitlines() == [said, stand_in_names("run /Run /TN \\Padiem\\PadiemUserHelperUpdater")], ran.stderr
    assert (ran.returncode == 0) is starts


@pytest.mark.parametrize("results", [False, True], ids=["executor-stores", "chat-stores"])
@pytest.mark.parametrize("status,exit_code,told", [("ok", 0, "applied"), ("ok", 1, None), ("error", None, None)],
                         ids=["updater-started", "updater-not-started", "helper-could-not-run-it"])
def test_the_presser_is_told_what_the_pc_itself_reported(make_loop, results, status, exit_code, told):
    async def run():
        loop = make_loop(results=results)
        key = await loop.enrolled()
        assert await loop.take(key) is None                          # the helper is there, asking
        text = control_command(version="0.4.0-rc2")
        dispatch_id = await loop.stage(text=text)
        assert loop.helper_row(dispatch_id)[:2] == ("assigned", 0)   # the queue gave it to the helper
        job = await loop.take(key)
        assert job["command_text"] == text
        assert helper_reads(job["command_text"]) == ("powershell", _control_text(version="0.4.0-rc2"))
        request = SimpleNamespace(app=loop.chat)
        staged = {"dispatch_id": dispatch_id, "expires_at": FUTURE}
        with pytest.raises(asyncio.TimeoutError):                    # taken and not finished: nothing is told yet
            await asyncio.wait_for(_outcome(request, uid=OWNER, staged=staged), 0.3)
        answers, _, _ = await loop.run_job(key, dispatch_id, stdout=b"", status=status, exit_code=exit_code)
        assert answers[-1].status_code == 200, answers[-1].text
        await asyncio.to_thread(loop.executor(asyncio.get_running_loop()).run_once)
        assert await asyncio.wait_for(_outcome(request, uid=OWNER, staged=staged), 30) == told
        # Nobody else is told anything about it.
        assert await asyncio.wait_for(_outcome(request, uid="usr_" + "9" * 32, staged=staged), 30) is None
        await loop.client.aclose()

    _run(run())


def test_a_bare_script_on_the_real_queue_was_left_to_the_old_path(make_loop):
    async def run():
        loop = make_loop()
        key = await loop.enrolled()
        assert await loop.take(key) is None
        dispatch_id = await loop.stage(text=_control_text(version="0.4.0-rc2"))
        assert loop.helper_row(dispatch_id) is None and await loop.take(key) is None
        await loop.client.aclose()

    _run(run())
