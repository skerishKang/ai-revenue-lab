"""#9124 A2: the queue's direct-handoff commands, run as sent, against the real windowless helper EXE.

The first A2 attempt on a real PC got nothing back. The shipped helper is a windowed EXE with no
console, and PowerShell does not wait for such a program, so a command that only called it got no
marker and no exit code. The queue now sends a command that starts the EXE, waits for it, hands the
result file the EXE wrote to the console, deletes the file and reports the EXE's exit code. A unit
test cannot show that; only the shipped artifact can.

The first half of this file runs anywhere: the queue's command text must name flags and a result
name the helper's own parser and name check accept. The second half needs the Actions job that
builds the EXE (PADIEM_HELPER_EXE): it stages that EXE in an otherwise empty helper folder of a
disposable runner - made by the installer's own folder function, so it carries the descriptor a real PC has - runs the command text the queue builds - wrapped the way the PC executor wraps a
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from install_sandbox import sandboxed_block  # noqa: E402  (the tests' conftest puts _support on the path)
from real_pc_guard import GATE  # noqa: E402

from claw_connect import helper_direct_handoff as handoff  # noqa: E402
from claw_connect import helper_direct_settings as direct_settings  # noqa: E402
from claw_connect import helper_install_startup as startup  # noqa: E402
from claw_connect import user_helper_service as service  # noqa: E402
from claw_connect.user_helper_provisioning import (  # noqa: E402
    ADMINISTRATORS_SID, SECRET_DIR, SYSTEM_SID, WindowsSecurity, descriptor_facts,
)

QUEUE_COMMANDS = ROOT.parent / "padiem-mesh-queue" / "pc_direct_handoff_command.py"
DEVICE = "pd-00000001"
EXE_NAME = "padiem-user-helper.exe"
#: A temporary name of a test's own: the task tool is started for no other (_support/real_pc_guard.py).
TASK_PREFIX = "PadiemTestHandoffWindowlessExe"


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


class _SpelledSecurity:
    """What Windows reports for a folder, with one SID spelled the way Windows spells it."""

    def __init__(self, descriptor: str, aliases: dict[str, str]):
        self.descriptor = descriptor
        self.aliases = aliases

    def describe(self, _path):
        return self.descriptor

    def owner_sid(self, _path):
        return ADMINISTRATORS_SID

    def canonical(self, sddl):
        for sid, alias in self.aliases.items():
            sddl = sddl.replace(sid, alias)
        return sddl


_RUNNER_USER = "S-1-5-21-1326781838-1725453237-3268527573-500"
_INSTALLER_FOLDER = ("O:S-1-5-32-544D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
                     "(A;OICI;0x1200a9;;;{user})")


@pytest.mark.parametrize("alias", ["LA", _RUNNER_USER])
def test_the_installers_folder_is_recognised_whichever_way_windows_spells_the_user(alias, tmp_path):
    security = _SpelledSecurity(_INSTALLER_FOLDER.format(user=alias), {_RUNNER_USER: alias})
    assert _installers_folder_problem(security, tmp_path, _RUNNER_USER) is None


def test_a_folder_that_is_not_the_installers_is_reported_with_what_the_disk_holds(tmp_path):
    descriptor = ("O:S-1-5-32-544D:PAI(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;LA)")
    security = _SpelledSecurity(descriptor, {_RUNNER_USER: "LA"})
    problem = _installers_folder_problem(security, tmp_path, _RUNNER_USER)
    assert problem is not None and descriptor in problem and "0x1200a9" in problem.lower()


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


INSTALLER = ROOT.parents[1] / "scripts" / "pc_pairing" / "install-padiem-pc.ps1"
_BLOCK_START = "# ---- the user-session helper the one-click install also provisions ----\n"
_BLOCK_END = "\nfunction Format-PadiemCode {"
_MAKE_FOLDER = (
    "param([string] $Block, [string] $ProgramData, [string] $UserSid)\n"
    + GATE +
    "$ErrorActionPreference = 'Stop'\n"
    "$env:ProgramData = $ProgramData\n"
    ". $Block\n"
    "$reason = Protect-PadiemHelperStateDir -Path $PadiemUserHelperStateDir -UserSid $UserSid\n"
    "[Console]::Out.WriteLine('REASON=[' + $reason + ']')\n"
)


def _make_installer_folder(folder: Path, user_sid: str, workdir: Path) -> None:
    """Make the helper folder with the installer's own function, so it carries the descriptor a real PC has.

    That function is cut out of the install script the way the install tests cut it. It names SYSTEM
    and the Administrators in full and the signed-in user read and execute, and the Administrators
    own the folder. Windows PowerShell is started without the module path a newer PowerShell leaves.
    """
    wrapper = INSTALLER.read_text(encoding="utf-8-sig")
    block = workdir / "helper-block.ps1"
    block.write_text(sandboxed_block(wrapper[wrapper.index(_BLOCK_START):wrapper.index(_BLOCK_END)]), encoding="utf-8-sig")
    script = workdir / "make-helper-folder.ps1"
    script.write_text(_MAKE_FOLDER, encoding="utf-8-sig")
    environment = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    done = subprocess.run(
        [_system_tool("WindowsPowerShell", "v1.0", "powershell.exe"), "-NoProfile", "-NonInteractive",
         "-ExecutionPolicy", "Bypass", "-File", str(script), str(block), str(folder.parent), user_sid],
        capture_output=True, text=True, errors="replace", timeout=120, check=False, env=environment)
    assert done.returncode == 0 and "REASON=[]" in done.stdout, done.stdout + done.stderr
    block.unlink(missing_ok=True)
    script.unlink(missing_ok=True)


def _spelled(security, sid: str) -> str:
    """How Windows spells this account in a descriptor string.

    Some accounts come back as a two-letter alias of Windows' own choosing: the built-in administrator
    account (RID 500, which is what a hosted runner's user is) as LA, Users as BU. The helper's own
    installer-matching check respells its expected descriptor through Windows for the same reason.
    """
    entries = descriptor_facts(security.canonical(f"O:{ADMINISTRATORS_SID}D:(A;;FA;;;{sid})"))[2]
    ((account, _mask, _flags),) = entries
    return account


def _installers_folder_problem(security, folder: Path, user_sid: str) -> str | None:
    """None when the folder is what the installer makes, else what the disk holds and what was expected.

    SYSTEM and the Administrators in full, this user read and execute, the Administrators the owner.
    """
    actual = security.describe(str(folder))
    owner = security.owner_sid(str(folder))
    found = {(account, mask) for account, mask, _inherited in descriptor_facts(actual)[2]}
    wanted = {(SYSTEM_SID, 0x1F01FF), (ADMINISTRATORS_SID, 0x1F01FF), (_spelled(security, user_sid), 0x1200A9)}
    if owner == ADMINISTRATORS_SID and found == wanted:
        return None
    return (f"the folder is not the one the installer makes: owner {owner}, descriptor {actual}, "
            f"expected entries {sorted((account, hex(mask)) for account, mask in wanted)} for user {user_sid}")


@contextlib.contextmanager
def staged_folder(folder: Path, exe: Path, workdir: Path):
    """An empty helper folder made by the installer's own function, holding the EXE and a device id."""
    if folder.exists() and any(folder.iterdir()):
        pytest.skip("the helper folder is not empty, so it is not a disposable runner's")
    assert folder.name == "Padiem", "the installer names the helper folder Padiem under ProgramData"
    created = not folder.exists()
    user_sid = WindowsSecurity().current_user_sid()
    try:
        _make_installer_folder(folder, user_sid, workdir)
        problem = _installers_folder_problem(WindowsSecurity(), folder, user_sid)
        assert problem is None, problem
        (folder / handoff.STATUS_NAME).write_text(json.dumps({"device_id": DEVICE}), encoding="ascii")
        shutil.copy2(exe, folder / EXE_NAME)
        yield Stage(folder, workdir)
    finally:
        _clear(folder, remove_folder=created)


@pytest.fixture
def staged(tmp_path, throwaway_runner_folders):
    # The helper's own folder: lent on a throw-away CI runner only (see the tests' conftest).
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


def _seal(public_hex: str, payload: dict) -> str:
    """A sealed envelope for the key the PC made, the way the queue seals it."""
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(X25519PublicKey.from_public_bytes(bytes.fromhex(public_hex)))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=handoff.WRAP_INFO).derive(shared)
    nonce = os.urandom(12)
    epk = ephemeral.public_key().public_bytes_raw()
    sealed = AESGCM(key).encrypt(nonce, json.dumps(payload, separators=(",", ":")).encode("ascii"),
                                 handoff.WRAP_INFO + epk)
    raw = {"v": 1, "epk": epk.hex(), "nonce": nonce.hex(), "ct": sealed.hex()}
    return base64.b64encode(json.dumps(raw, separators=(",", ":")).encode("ascii")).decode("ascii")


def check_full_handoff(stage: Stage, commands, *, folder_text: str | None = None) -> None:
    """Both rounds end to end, then the files they leave are read by the helper's own readers.

    Round two names the signed-in console user on the ticket. A machine with none (a hosted runner) cannot
    finish it: there round two must still open the envelope in this folder and then stop with nothing written.
    """
    key_file = stage.folder / handoff.KEY_NAME
    printed, code = run_as_system(
        stage, _as_sent(commands, commands.step_one_command(_dispatch_id(), 600), folder_text))
    assert code == 0, (printed, code)
    public = printed.split()[1][len(handoff.KEY_MARKER):]
    expires = datetime.now(timezone.utc) + timedelta(minutes=5)
    payload = {"v": 1, "handle": "a" * 64, "device_id": DEVICE,
               "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (expires.microsecond // 1000),
               "door_origin": "https://mcp.padiem.net", "report_origin": "https://chat.padiem.net"}
    printed, code = run_as_system(stage, _as_sent(
        commands, commands.step_two_command(_seal(public, payload), _dispatch_id()), folder_text))
    if printed.split() == [handoff.REFUSED_MARKER + "no_user_sid"]:
        print("no signed-in console user on this machine: round two stopped before the ticket, as it must")
        assert code == 2 and key_file.exists() and _trusted_only(key_file)
        assert not (stage.folder / handoff.TICKET_NAME).exists()
        assert not (stage.folder / handoff.SETTINGS_NAME).exists()
        return
    assert code == 0 and printed.split() == [handoff.DONE_MARKER], (printed, code)
    assert not key_file.exists() and _leftovers(stage.folder) == []

    security = WindowsSecurity()
    found = direct_settings.read_direct_settings(stage.folder)
    assert (found.door_host, found.report_host) == ("mcp.padiem.net", "chat.padiem.net")
    settings_entries = descriptor_facts(security.describe(str(stage.folder / handoff.SETTINGS_NAME)))[2]
    # Windows spells the Users group with its two-letter alias.
    assert {({"BU": "S-1-5-32-545"}.get(account, account), mask)
            for account, mask, _flags in settings_entries} == {
        (SYSTEM_SID, 0x1F01FF), (ADMINISTRATORS_SID, 0x1F01FF), ("S-1-5-32-545", 0x1200A9)}
    ticket = stage.folder / handoff.TICKET_NAME
    ticket_entries = descriptor_facts(security.describe(str(ticket)))[2]
    (console_user,) = {account for account, _mask, _flags in ticket_entries} - {SYSTEM_SID, ADMINISTRATORS_SID}
    assert {(account, mask) for account, mask, _flags in ticket_entries}.issuperset(
        {(SYSTEM_SID, 0x1F01FF), (ADMINISTRATORS_SID, 0x1F01FF), (console_user, 0x120089)})
    assert security.owner_sid(str(ticket)) == SYSTEM_SID
    if console_user == _spelled(security, security.current_user_sid()):  # the helper's reader judges the ticket as the user it names
        assert startup.read_activation(str(stage.folder / "helper.secret"), device_id=DEVICE,
                                       name=startup.DIRECT_TICKET_NAME) is not None


def test_both_commands_get_their_markers_and_exit_codes_from_the_windowless_exe(staged):
    check_both_rounds(staged, _queue_commands())


def test_a_helper_that_leaves_no_result_file_still_gets_an_answer_and_its_exit_code(staged):
    check_unwritable_folder(staged, _queue_commands())


def test_a_full_handoff_leaves_files_the_helpers_own_readers_accept(staged):
    check_full_handoff(staged, _queue_commands())
