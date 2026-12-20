"""#9124 A2: the queue's direct-handoff commands, run as sent, against the real windowless helper EXE.

The first A2 attempt on a real PC got nothing back. The shipped helper is a windowed EXE with no
console, and PowerShell does not wait for such a program, so a command that only called it got no
marker and no exit code. The queue now sends a command that starts the EXE, waits for it, hands the
result file the EXE wrote to the console, deletes the file and reports the EXE's exit code. A unit
test cannot show that; only the shipped artifact can.

The first half of this file runs anywhere: the queue's command text must name flags and a result
name the helper's own parser and name check accept. The second half needs the Actions job that
builds the EXE (PADIEM_HELPER_EXE): it stages that EXE in an otherwise empty helper folder of a
disposable runner, runs the command text the queue builds - wrapped the way the PC executor wraps a
command, and as SYSTEM like the executor - and reads what comes back. It never runs on a PC that
already has a helper folder.
"""
from __future__ import annotations

import base64
import contextlib
import ctypes
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from claw_connect import helper_direct_handoff as handoff  # noqa: E402
from claw_connect import user_helper_service as service  # noqa: E402
from claw_connect.user_helper_provisioning import (  # noqa: E402
    ADMINISTRATORS_SID, SECRET_DIR, SYSTEM_SID, WindowsSecurity, descriptor_facts,
)

QUEUE_COMMANDS = ROOT.parent / "padiem-mesh-queue" / "pc_direct_handoff_command.py"
DEVICE = "pd-00000001"
EXE_NAME = "padiem-user-helper.exe"
TASK_PREFIX = "PadiemHandoffWindowlessExe"


def _queue_commands():
    spec = importlib.util.spec_from_file_location("pc_direct_handoff_command_under_test", QUEUE_COMMANDS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dispatch_id() -> str:
    return "dsp_" + uuid.uuid4().hex


def _envelope() -> str:
    """A well-formed envelope text that opens to nothing, with the three base64 symbols in it."""
    text = base64.b64encode(json.dumps(
        {"v": 1, "epk": "zz>>??", "nonce": "00", "ct": "~~~~"}).encode("ascii")).decode("ascii")
    assert set("+/=") & set(text)
    return text


def _argument_list(command: str, name: str) -> list[str]:
    """The helper arguments of a handoff command, as PowerShell hands them to the EXE."""
    match = re.search(r"-ArgumentList (.+?) -Wait", command)
    assert match, command
    items = [item.strip() for item in match.group(1).split(",")]
    return [name if item == "$n" else item[1:-1] if item.startswith("'") else item for item in items]


def _result_name_of(command: str) -> str:
    match = re.search(r"\$n='([^']+)'", command)
    assert match, command
    return match.group(1)


# --- the part that runs everywhere -------------------------------------------------------------


def test_the_command_names_the_helpers_own_folder():
    assert _queue_commands().HELPER_DIR == str(SECRET_DIR)


def test_the_line_for_a_missing_result_file_is_a_refusal_line_in_the_helpers_own_spelling():
    assert _queue_commands().NO_RESULT_LINE == handoff.REFUSED_MARKER + "no_result"


def test_the_result_names_the_queue_builds_are_names_the_helper_accepts():
    commands = _queue_commands()
    for _ in range(25):
        assert handoff.RESULT_NAME.fullmatch(commands.result_name(_dispatch_id()))


def test_the_first_round_command_is_parsed_by_the_helpers_own_parser(monkeypatch):
    commands = _queue_commands()
    command = commands.step_one_command(_dispatch_id(), 600)
    name = _result_name_of(command)
    seen = []
    monkeypatch.setattr(handoff, "run_cli", lambda args: seen.append(args) or 0)
    assert service.main(_argument_list(command, name)) == 0
    (args,) = seen
    assert args.direct_handoff_key is True and args.ttl == 600
    assert args.direct_handoff_apply is None and args.result_name == name


def test_the_second_round_command_is_parsed_by_the_helpers_own_parser(monkeypatch):
    commands = _queue_commands()
    envelope = _envelope()
    command = commands.step_two_command(envelope, _dispatch_id())
    name = _result_name_of(command)
    seen = []
    monkeypatch.setattr(handoff, "run_cli", lambda args: seen.append(args) or 0)
    assert service.main(_argument_list(command, name)) == 0
    (args,) = seen
    assert args.direct_handoff_apply == envelope and args.direct_handoff_key is False
    assert args.result_name == name


# --- the part that needs the built EXE, a disposable runner and SYSTEM --------------------------


@dataclass
class Stage:
    folder: Path
    workdir: Path


def _system_tool(*parts: str) -> str:
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")).joinpath("System32", *parts))


def _real_exe_lane() -> Path:
    if sys.platform != "win32":
        pytest.skip("the windowless helper EXE exists on Windows only")
    exe = os.environ.get("PADIEM_HELPER_EXE", "").strip()
    if not exe or not Path(exe).is_file():
        pytest.skip("PADIEM_HELPER_EXE names the helper EXE the CI job built")
    if os.environ.get("GITHUB_ACTIONS", "").lower() != "true":
        pytest.skip("this stages the helper's real folder, so it runs on a disposable Actions runner only")
    if not ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("staging a locked helper folder and a SYSTEM task needs an elevated runner")
    return Path(exe)


def _clear(folder: Path, *, remove_folder: bool) -> None:
    if folder.exists():
        for child in folder.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                try:
                    child.unlink()
                except OSError:
                    pass
        if remove_folder:
            try:
                folder.rmdir()
            except OSError:
                pass


@contextlib.contextmanager
def staged_folder(folder: Path, exe: Path, workdir: Path):
    """An empty helper folder locked to SYSTEM and Administrators, holding the EXE and a device id."""
    if folder.exists() and any(folder.iterdir()):
        pytest.skip("the helper folder is not empty, so it is not a disposable runner's")
    created = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        # The helper trusts a folder only when SYSTEM or the Administrators own it and nobody else
        # may write to it; an elevated token may name the Administrators group as the owner.
        for arguments in (["/setowner", "*S-1-5-32-544"],
                          ["/inheritance:r", "/grant:r", "*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F"]):
            done = subprocess.run([_system_tool("icacls.exe"), str(folder), *arguments],
                                  capture_output=True, text=True, errors="replace", timeout=60, check=False)
            assert done.returncode == 0, done.stdout + done.stderr
        (folder / handoff.STATUS_NAME).write_text(json.dumps({"device_id": DEVICE}), encoding="ascii")
        shutil.copy2(exe, folder / EXE_NAME)
        yield Stage(folder, workdir)
    finally:
        _clear(folder, remove_folder=created)


@pytest.fixture
def staged(tmp_path):
    with staged_folder(SECRET_DIR, _real_exe_lane(), tmp_path) as stage:
        yield stage


def _executor_statements(command: str) -> str:
    """What the PC executor wraps around a command, minus its console encoding and flush calls."""
    return (
        "$__padiem=$null; try { $__padiem=(& { " + command + " } 2>&1) } catch { $__padiem=($_ | Out-String) };"
        ' Write-Output ("PADIEM_" + "B64=" + [Convert]::ToBase64String('
        "[Text.Encoding]::UTF8.GetBytes([string]$__padiem)));"
        ' Write-Output ("__PADIEM_" + "EXIT__" + $LASTEXITCODE)'
    )


def _task_script(statements: str, pending: Path, final: Path) -> str:
    return "\n".join([
        "$ErrorActionPreference = 'Continue'",
        "$lines = & { " + statements + " }",
        "[IO.File]::WriteAllLines('" + str(pending) + "', [string[]]@($lines), (New-Object Text.UTF8Encoding $false))",
        "Move-Item -LiteralPath '" + str(pending) + "' -Destination '" + str(final) + "'",
        "",
    ])


def _task_xml(script: Path) -> str:
    arguments = f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{script}"'
    return (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
        "<RegistrationInfo><Description>temporary direct-handoff CI test</Description></RegistrationInfo>"
        "<Triggers /><Principals><Principal id=\"Author\"><UserId>S-1-5-18</UserId>"
        "<RunLevel>HighestAvailable</RunLevel></Principal></Principals>"
        "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
        "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
        "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><AllowHardTerminate>true</AllowHardTerminate>"
        "<StartWhenAvailable>false</StartWhenAvailable><AllowStartOnDemand>true</AllowStartOnDemand>"
        "<Enabled>true</Enabled><Hidden>false</Hidden><ExecutionTimeLimit>PT3M</ExecutionTimeLimit>"
        "<Priority>7</Priority></Settings>"
        "<Actions Context=\"Author\"><Exec><Command>"
        + escape(_system_tool("WindowsPowerShell", "v1.0", "powershell.exe"))
        + "</Command><Arguments>" + escape(arguments) + "</Arguments></Exec></Actions></Task>"
    )


def run_as_system(stage: Stage, command: str, *, timeout: float = 120.0) -> tuple[str, int | None]:
    """Run one command as the executor would, as SYSTEM: (what it printed, the exit code it reported)."""
    name = TASK_PREFIX + uuid.uuid4().hex[:12]
    script, xml = stage.workdir / (name + ".ps1"), stage.workdir / (name + ".xml")
    pending, final = stage.workdir / (name + ".pending"), stage.workdir / (name + ".out")
    script.write_text(_task_script(_executor_statements(command), pending, final), encoding="utf-8-sig")
    xml.write_text(_task_xml(script), encoding="utf-16")
    schtasks = _system_tool("schtasks.exe")

    def call(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([schtasks, *args], capture_output=True, text=True, errors="replace",
                              timeout=60, check=False)

    try:
        made = call("/Create", "/TN", name, "/XML", str(xml), "/RU", "SYSTEM", "/F")
        assert made.returncode == 0, made.stdout + made.stderr
        started = call("/Run", "/TN", name)
        assert started.returncode == 0, started.stdout + started.stderr
        deadline = time.monotonic() + timeout
        while not final.exists() and time.monotonic() < deadline:
            time.sleep(0.5)
        assert final.exists(), "the SYSTEM task wrote no answer: " + call("/Query", "/TN", name, "/V", "/FO", "LIST").stdout
        answer = final.read_text(encoding="utf-8")
    finally:
        call("/Delete", "/TN", name, "/F")
        for leftover in (script, xml, pending, final):
            leftover.unlink(missing_ok=True)
    body = re.search(r"PADIEM_B64=([A-Za-z0-9+/=]*)", answer)
    code = re.search(r"__PADIEM_EXIT__(-?\d*)", answer)
    assert body and code, answer
    return base64.b64decode(body.group(1)).decode("utf-8"), (int(code.group(1)) if code.group(1) else None)


def _trusted_only(path: Path) -> bool:
    security = WindowsSecurity()
    _owner, _cut, entries = descriptor_facts(security.describe(str(path)))
    return (security.owner_sid(str(path)) == SYSTEM_SID
            and {account for account, _mask, _inherited in entries} == {SYSTEM_SID, ADMINISTRATORS_SID})


def _leftovers(folder: Path) -> list[str]:
    return sorted(child.name for child in folder.iterdir()
                  if child.name.startswith("helper-direct-result-") or child.name.endswith(".new"))


def _as_sent(commands, command: str, folder_text: str | None) -> str:
    """The command text as the queue builds it; folder_text is set only for an EXE built for another folder."""
    if folder_text is None:
        return command
    assert command.count(commands.HELPER_DIR) == 1
    return command.replace(commands.HELPER_DIR, folder_text)


def check_both_rounds(stage: Stage, commands, *, folder_text: str | None = None) -> None:
    """Round one hands back a public key and exit 0; round two refuses a bad envelope with exit 2."""
    def as_sent(command: str) -> str:
        return _as_sent(commands, command, folder_text)

    key_file = stage.folder / handoff.KEY_NAME

    one = as_sent(commands.step_one_command(_dispatch_id(), 600))
    printed, code = run_as_system(stage, one)
    tokens = printed.split()
    assert code == 0, (printed, code)
    assert len(tokens) == 2, printed
    assert tokens[0] == handoff.DEVICE_MARKER + DEVICE
    assert re.fullmatch(re.escape(handoff.KEY_MARKER) + r"[0-9a-f]{64}", tokens[1]), printed
    record = json.loads(key_file.read_bytes().decode("utf-8"))
    assert tokens[1] == handoff.KEY_MARKER + record["public"]
    assert record["private"] not in printed
    assert _trusted_only(key_file)
    assert _leftovers(stage.folder) == []

    two = as_sent(commands.step_two_command(_envelope(), _dispatch_id()))
    printed, code = run_as_system(stage, two)
    assert code == 2, (printed, code)
    assert printed.split() == [handoff.REFUSED_MARKER + "envelope_refused"], printed
    assert not key_file.exists()
    assert _leftovers(stage.folder) == []


def check_unwritable_folder(stage: Stage, commands, *, folder_text: str | None = None) -> None:
    """A folder other accounts may write to is one the helper will not use: it makes no key and no
    result file, and the command still answers - with its fallback line and the helper's exit code."""
    done = subprocess.run(
        [_system_tool("icacls.exe"), str(stage.folder), "/grant", "*S-1-5-32-545:(OI)(CI)M"],
        capture_output=True, text=True, errors="replace", timeout=60, check=False)
    assert done.returncode == 0, done.stdout + done.stderr
    one = _as_sent(commands, commands.step_one_command(_dispatch_id(), 600), folder_text)
    printed, code = run_as_system(stage, one)
    assert code == 2, (printed, code)
    assert printed.split() == [commands.NO_RESULT_LINE], printed
    assert not (stage.folder / handoff.KEY_NAME).exists()
    assert _leftovers(stage.folder) == []


def test_both_commands_get_their_markers_and_exit_codes_from_the_windowless_exe(staged):
    check_both_rounds(staged, _queue_commands())


def test_a_helper_that_leaves_no_result_file_still_gets_an_answer_and_its_exit_code(staged):
    check_unwritable_folder(staged, _queue_commands())
