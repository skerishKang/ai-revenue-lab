"""PC job folders are removed after the connector retention period (job folder retention).

Every detached PC shell job leaves a folder under the PC console account's local application data. The launch
script of the next job on that PC now removes the old, ended folders of this lane when the host names a period
(the connector retention setting, 1 day on the host). Windows PowerShell tests run only where it exists; they run
the real launch script against a sandboxed base folder. Nothing is ever deleted outside that folder.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_meshcentral_command_port import (
    MeshCentralCommandOutcome,
    _file_dispatch_console_script,
    _wrap,
    parse_transcript,
)

ROOT = Path(__file__).resolve().parents[3]
POWERSHELL = shutil.which("powershell.exe")
requires_powershell = pytest.mark.skipif(
    POWERSHELL is None or sys.platform != "win32", reason="requires Windows PowerShell")
PROFILE = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
CONVERSATION_ENV = "PADIEM_CHAT_CONNECTOR_CONVERSATION_RETENTION_DAYS"
ORIGINAL_ENV = "PADIEM_CHAT_CONNECTOR_ORIGINAL_RETENTION_DAYS"


def _retention():
    from kagent import local_agent_pc_job_folder_retention as module
    return module


def _literal(path) -> str:
    return "'" + str(path).replace("'", "''") + "'"


def _command(text: str) -> str:
    encoded = base64.b64encode(text.encode("utf-16-le")).decode("ascii")
    return "powershell.exe -NoProfile -NonInteractive -OutputFormat Text -EncodedCommand " + encoded


def _ps(script: str, *, envelope=None):
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    if len(encoded) < 24000:
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        staged = None
    else:
        staged = Path(tempfile.mkdtemp()) / "stage.ps1"
        staged.write_text(script, encoding="utf-8-sig")
        argv = [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(staged)]
    try:
        reply = subprocess.run(argv, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90)
    finally:
        if staged is not None:
            shutil.rmtree(staged.parent, ignore_errors=True)
    return parse_transcript(reply.stdout, envelope)


# ---- the setting -------------------------------------------------------------------------------------------


def test_the_period_is_read_from_the_names_the_connector_retention_uses():
    module = _retention()
    chat = (ROOT / "apps" / "padiem-chat" / "app" / "connector_retention.py").read_text(encoding="utf-8")
    assert re.search(r'^CONVERSATION_DAYS_ENV = "%s"$' % CONVERSATION_ENV, chat, re.M)
    assert re.search(r'^ORIGINAL_DAYS_ENV = "%s"$' % ORIGINAL_ENV, chat, re.M)
    assert (module.CONVERSATION_DAYS_ENV, module.ORIGINAL_DAYS_ENV) == (CONVERSATION_ENV, ORIGINAL_ENV)
    assert module.retention_days({CONVERSATION_ENV: "1"}) == 1
    assert module.retention_days({ORIGINAL_ENV: " 3 "}) == 3
    # A job folder is a copy of a stored original: it follows the shorter period of the two.
    assert module.retention_days({CONVERSATION_ENV: "7", ORIGINAL_ENV: "2"}) == 2
    assert module.retention_days({CONVERSATION_ENV: "1", ORIGINAL_ENV: "9"}) == 1


@pytest.mark.parametrize("value", [None, "", " ", "0", "-1", "1.5", "one", "1d", "+1"])
def test_an_absent_or_unusable_period_means_nothing_is_deleted(value):
    env = {} if value is None else {CONVERSATION_ENV: value, ORIGINAL_ENV: value}
    assert _retention().retention_days(env) is None
    # One unusable value does not hide the usable one.
    assert _retention().retention_days({CONVERSATION_ENV: value or "", ORIGINAL_ENV: "4"}) == 4


@pytest.mark.parametrize("days", [0, -1, True, "1", 1.0])
def test_the_sweep_takes_a_whole_number_of_days(days):
    with pytest.raises(ValueError):
        _retention().sweep_script(days)
    assert _retention().sweep_script(None) == ""


def test_the_launch_script_is_what_it_was_when_no_period_is_named():
    job = "dsp_" + "a" * 32
    tag = detached.detached_envelope_tag(job, "n" * 32)
    plain = detached.detached_launch_script("Write-Output 1", job, envelope_tag=tag)
    assert detached.detached_launch_script("Write-Output 1", job, envelope_tag=tag, retention_days=None) == plain
    swept = detached.detached_launch_script("Write-Output 1", job, envelope_tag=tag, retention_days=1)
    assert "EnumerateDirectories" not in plain and "@@" not in plain
    assert swept.replace(_retention().sweep_script(1), "") == plain
    # The sweep runs once the new job is recorded, before the grace wait, so a short task still answers in it.
    assert swept.index("Move($temporary,$receipt)") < swept.index("EnumerateDirectories") < swept.index("WaitForExit")


def test_the_sweep_rule_in_the_script_text():
    text = _retention().sweep_script(1)
    # Only this lane's names, matched case-sensitively and in full, directly under the base folder.
    assert "'^Padiem-Shell-dsp_[0-9a-f]{16,64}$'" in text and "-cnotmatch" in text
    assert "EnumerateDirectories($base,'Padiem-Shell-dsp_*')" in text
    # Links are never entered, and nothing recurses: no Remove-Item, no recursive delete.
    assert "ReparsePoint" in text and "GetFileSystemInfos()" in text
    assert "Remove-Item" not in text and "Delete($true)" not in text and "-Recurse" not in text
    # The running test is the status script's own: the recorded pid with the recorded start time.
    assert "ToFileTimeUtc()" in text and "process.json" in text
    # A failure anywhere is swallowed and the sweep says nothing on the launch script's answer.
    assert text.count("catch {}") == 2
    assert "Write-Output" not in text and "Write-Host" not in text
    assert "Stopwatch" in text and "-ge %d){ break }" % _retention().SWEEP_BUDGET_MS in text


class _Exchanges:
    def __init__(self):
        self.commands = []

    def run_command(self, **options):
        self.commands.append(options["command"])
        state = b"started" if len(self.commands) == 1 else b"finished"
        return MeshCentralCommandOutcome("no_exit_code", None, b"PADIEM_DETACHED:" + state + b"\r\n")


def _launch_through_the_executor_path(monkeypatch, env):
    for name in (CONVERSATION_ENV, ORIGINAL_ENV):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    port = _Exchanges()
    monkeypatch.setattr(detached, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    detached.run_detached_shell(
        port, node_ref="fixture", dispatch_id="dsp_" + "b" * 32, nonce="c" * 32, command="Write-Output 1",
        console_lock=threading.Lock(), on_started=lambda: True,
        cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    return port.commands[0]


def test_the_executor_path_hands_the_host_setting_to_each_launch(monkeypatch):
    assert "EnumerateDirectories" not in _launch_through_the_executor_path(monkeypatch, {})
    launch = _launch_through_the_executor_path(monkeypatch, {CONVERSATION_ENV: "5", ORIGINAL_ENV: "1"})
    assert "EnumerateDirectories" in launch and "AddDays(-[double]'1')" in launch


# ---- the real launch script on a sandboxed base folder ------------------------------------------------------

NOW = time.time()


def _name(number: int) -> str:
    return "Padiem-Shell-dsp_%032x" % number


def _age(path, days: float) -> None:
    moment = NOW - days * 86400
    os.utime(path, (moment, moment))


def _folder(base: Path, name: str, files: dict | None = None, *, days: float) -> Path:
    folder = base / name
    folder.mkdir(parents=True)
    for file_name, data in (files or {}).items():
        (folder / file_name).write_bytes(data)
    for entry in list(folder.iterdir()):
        _age(entry, days)
    _age(folder, days)
    return folder


def _receipt(pid: int, created: int) -> bytes:
    return json.dumps({"pid": pid, "created": created}).encode("ascii")


# A pid of this machine that is not the recorded process, and one that nobody has.
REUSED = _receipt(os.getpid(), 1)
GONE = _receipt(4_000_001, 133_000_000_000_000_000)
DONE = {"partial.bin": b"x" * 64, "stdout.txt": b"reply", "worker.ps1": b"w"}


def _mklink_junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


def _run_job(retention_days, command="Write-Output 'ok'"):
    """Start one job through the launch script and return what the finished job answers."""
    job = "dsp_" + secrets.token_hex(16)
    tag = detached.detached_envelope_tag(job, secrets.token_hex(16))
    body = detached.detached_launch_script(_command(command), job, envelope_tag=tag, retention_days=retention_days)
    control = "dsp_" + secrets.token_hex(16)
    envelope = control + ":" + secrets.token_hex(16)
    termination, _, launched = _ps(_file_dispatch_console_script(body, control, None, envelope_tag=envelope),
                                   envelope=envelope)
    assert termination == "exited"
    first, _, transcript = launched.partition(b"\n")
    # Nothing but the launch script's own answer reaches its output.
    assert first.rstrip(b"\r") in (b"PADIEM_DETACHED:started", b"PADIEM_DETACHED:finished"), launched
    for _ in range(120):
        if first.rstrip(b"\r") == b"PADIEM_DETACHED:finished":
            return parse_transcript(transcript, tag)
        _, _, state = _ps(_wrap(detached.detached_status_script(job)))
        first, _, transcript = state.partition(b"\n")
        time.sleep(0.5)
    raise AssertionError("the job never finished")


@pytest.fixture(scope="module")
def swept(tmp_path_factory):
    patch = pytest.MonkeyPatch()
    root = tmp_path_factory.mktemp("job_folders")
    base = root / "local"
    base.mkdir()
    patch.setattr(detached, "_FILES", detached._FILES.replace(PROFILE, _literal(base)))
    outside = root / "elsewhere"
    outside.mkdir()
    folders: dict[str, Path] = {}

    # The first name sorts first: a folder that cannot be removed must not stop the ones after it.
    folders["locked"] = _folder(base, _name(1), {**DONE, "process.json": REUSED}, days=3)
    # Removed: ended long ago, in each way the PC can tell.
    folders["done"] = _folder(base, _name(0x10), {**DONE, "process.json": REUSED}, days=2)
    folders["stopped"] = _folder(base, _name(0x11), {"partial.bin": b"x", "stopped": b"", "process.json": GONE}, days=2)
    folders["crashed"] = _folder(base, _name(0x12), {"partial.bin": b"x", "process.json": GONE}, days=2)
    folders["marker_only"] = _folder(base, _name(0x13), {"stdout.txt": b"reply"}, days=2)
    folders["empty"] = _folder(base, _name(0x14), None, days=2)
    # Kept: inside the period, however it ended.
    folders["half_day"] = _folder(base, _name(0x20), {**DONE, "process.json": REUSED}, days=0.5)
    folders["fresh"] = _folder(base, _name(0x21), {**DONE, "process.json": REUSED}, days=0)
    # Kept: no sign that the job ended.
    sleeper = subprocess.Popen([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", "Start-Sleep -Seconds 600"],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        time.sleep(1)
        created = int(subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
             "(Get-Process -Id %d).StartTime.ToFileTimeUtc()" % sleeper.pid],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=60).stdout.strip())
        folders["running"] = _folder(base, _name(0x30), {"partial.bin": b"x" * 64, "process.json": _receipt(sleeper.pid, created)}, days=3)
        folders["no_sign"] = _folder(base, _name(0x31), {"launch": b"", "partial.bin": b"x"}, days=3)
        folders["bad_receipt"] = _folder(base, _name(0x32), {"partial.bin": b"x", "process.json": b"{broken"}, days=3)
        folders["zero_receipt"] = _folder(base, _name(0x33), {"partial.bin": b"x", "process.json": _receipt(0, 0)}, days=3)
        # Kept: not a plain job folder.
        folders["inner_dir"] = _folder(base, _name(0x40), {**DONE}, days=3)
        (folders["inner_dir"] / "kept").mkdir()
        (folders["inner_dir"] / "kept" / "file.txt").write_bytes(b"inner")
        _age(folders["inner_dir"] / "kept" / "file.txt", 3); _age(folders["inner_dir"] / "kept", 3); _age(folders["inner_dir"], 3)
        folders["read_only"] = _folder(base, _name(0x41), {**DONE}, days=3)
        os.chmod(folders["read_only"] / "stdout.txt", stat.S_IREAD)
        # Links: the folder itself, and one inside a folder. Their targets are somebody else's files.
        target_a = outside / "target_a"
        target_a.mkdir()
        (target_a / "stdout.txt").write_bytes(b"not ours")
        _age(target_a / "stdout.txt", 5); _age(target_a, 5)
        _mklink_junction(base / _name(0x50), target_a)
        folders["link_folder"] = base / _name(0x50)
        folders["inner_link"] = _folder(base, _name(0x51), {**DONE}, days=3)
        target_b = outside / "target_b"
        target_b.mkdir()
        (target_b / "precious.txt").write_bytes(b"not ours either")
        _age(target_b / "precious.txt", 5); _age(target_b, 5)
        _mklink_junction(folders["inner_link"] / "link", target_b)
        _age(folders["inner_link"], 3)
        # Kept: names that are not this lane's, a file with the lane's name, other places.
        for key, name in (("name_note", "Padiem-Shell-notes"), ("name_upper", "Padiem-Shell-DSP_%032x" % 0x60),
                          ("name_lower", "padiem-shell-dsp_%032x" % 0x61), ("name_tail", _name(0x62) + "-old"),
                          ("name_other", "Other-dsp_%032x" % 0x63), ("name_short", "Padiem-Shell-dsp_%015x" % 0x64)):
            folders[key] = _folder(base, name, {**DONE, "process.json": REUSED}, days=3)
        (base / _name(0x65)).write_bytes(b"a file")
        _age(base / _name(0x65), 3)
        folders["plain_file"] = base / _name(0x65)
        folders["outside"] = _folder(outside, _name(0x66), {**DONE, "process.json": REUSED}, days=3)
        folders["nested"] = _folder(base / "sub", _name(0x67), {**DONE, "process.json": REUSED}, days=3)

        before = {key: path.exists() for key, path in folders.items()}
        assert all(before.values())
        held = open(folders["locked"] / "stdout.txt", "rb")  # an open handle: a delete of it fails
        try:
            first_job = _run_job(1)
            after_first = {key: path.exists() for key, path in folders.items()}
            locked_files = sorted(entry.name for entry in folders["locked"].iterdir()) if folders["locked"].exists() else None
        finally:
            held.close()
        second_job = _run_job(1)
        after_second = {key: path.exists() for key, path in folders.items()}
        patch.undo()  # a module fixture lives on until the module ends: the other tests patch the base themselves
        yield SimpleNamespace(base=base, folders=folders, first=after_first, second=after_second,
                              first_job=first_job, second_job=second_job, locked_files=locked_files,
                              target_a=target_a, target_b=target_b)
    finally:
        sleeper.kill()
        patch.undo()
        for path in base.rglob("*"):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
            except OSError:
                pass


@requires_powershell
def test_ended_folders_older_than_the_period_are_removed(swept):
    for key in ("done", "stopped", "crashed", "marker_only", "empty"):
        assert swept.first[key] is False, key


@requires_powershell
def test_folders_inside_the_period_or_still_running_or_without_a_sign_of_ending_stay(swept):
    for key in ("half_day", "fresh", "running", "no_sign", "bad_receipt", "zero_receipt"):
        assert swept.first[key] is True and swept.second[key] is True, key
    assert (swept.folders["running"] / "partial.bin").read_bytes() == b"x" * 64


@requires_powershell
def test_folders_that_are_not_this_lanes_or_not_under_the_base_stay(swept):
    for key in ("name_note", "name_upper", "name_lower", "name_tail", "name_other", "name_short",
                "plain_file", "outside", "nested"):
        assert swept.first[key] is True and swept.second[key] is True, key
        if key != "plain_file":
            assert (swept.folders[key] / "stdout.txt").read_bytes() == b"reply", key


@requires_powershell
def test_links_are_not_followed_and_their_targets_are_untouched(swept):
    assert swept.first["link_folder"] is True and swept.second["link_folder"] is True
    assert (swept.target_a / "stdout.txt").read_bytes() == b"not ours"
    # A folder that holds a link is not a plain job folder: it stays, with the link and what it points to.
    assert swept.first["inner_link"] is True and swept.second["inner_link"] is True
    assert (swept.folders["inner_link"] / "link" / "precious.txt").read_bytes() == b"not ours either"
    assert (swept.target_b / "precious.txt").read_bytes() == b"not ours either"


@requires_powershell
def test_folders_that_hold_a_directory_or_a_read_only_file_stay(swept):
    for key in ("inner_dir", "read_only"):
        assert swept.first[key] is True and swept.second[key] is True, key
    assert (swept.folders["inner_dir"] / "kept" / "file.txt").read_bytes() == b"inner"
    assert (swept.folders["read_only"] / "stdout.txt").read_bytes() == b"reply"


@requires_powershell
def test_a_folder_that_cannot_be_removed_does_not_fail_the_job_or_stop_the_sweep(swept):
    # The folder with an open handle is still there, and the ones sorted after it were removed anyway.
    assert swept.first["locked"] is True and swept.first["done"] is False and swept.first["crashed"] is False
    assert swept.first_job == ("exited", 0, b"ok\r\n")
    # What is left of it still says that its job ended, so the next launch finishes the removal.
    assert "stdout.txt" in swept.locked_files and "partial.bin" not in swept.locked_files
    assert "worker.ps1" not in swept.locked_files
    assert swept.second["locked"] is False
    assert swept.second_job == ("exited", 0, b"ok\r\n")


@requires_powershell
def test_the_new_job_folder_and_what_ran_are_untouched(swept):
    fresh = [entry for entry in swept.base.iterdir() if entry.name.startswith("Padiem-Shell-dsp_") and entry.is_dir()
             and entry.name not in {path.name for path in swept.folders.values()}]
    assert len(fresh) == 2
    for entry in fresh:
        assert (entry / "stdout.txt").exists() and (entry / "process.json").exists()


@requires_powershell
def test_without_a_period_nothing_is_deleted(tmp_path, monkeypatch):
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(PROFILE, _literal(tmp_path)))
    old = _folder(tmp_path, _name(0x10), {**DONE, "process.json": REUSED}, days=30)
    assert _run_job(None) == ("exited", 0, b"ok\r\n")
    assert (old / "stdout.txt").read_bytes() == b"reply"


@requires_powershell
def test_a_spent_budget_stops_the_sweep_and_the_job_still_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(PROFILE, _literal(tmp_path)))
    monkeypatch.setattr(_retention(), "SWEEP_BUDGET_MS", 0)
    old = _folder(tmp_path, _name(0x10), {**DONE, "process.json": REUSED}, days=30)
    assert _run_job(1) == ("exited", 0, b"ok\r\n")
    assert (old / "stdout.txt").read_bytes() == b"reply"


class _LocalConsole:
    """This machine's console: each exchange is one PowerShell run, as the PC's console would do."""

    _host_tag = None

    def run_command(self, *, command, **_options):
        encoded = base64.b64encode(command.encode("utf-16-le")).decode("ascii")
        reply = subprocess.run(
            [POWERSHELL, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=90,
        )
        return MeshCentralCommandOutcome("exited", 0, reply.stdout)


@requires_powershell
def test_the_executor_path_cleans_a_pc_with_the_host_setting(tmp_path, monkeypatch):
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(PROFILE, _literal(tmp_path)))
    monkeypatch.setattr(detached, "LAUNCH_GRACE_MS", 20000)
    monkeypatch.setenv(CONVERSATION_ENV, "5")
    monkeypatch.setenv(ORIGINAL_ENV, "1")
    old = _folder(tmp_path, _name(0x10), {**DONE, "process.json": REUSED}, days=2)
    recent = _folder(tmp_path, _name(0x11), {**DONE, "process.json": REUSED}, days=0.5)
    outcome = detached.run_detached_shell(
        _LocalConsole(), node_ref="fixture", dispatch_id="dsp_" + secrets.token_hex(16), nonce=secrets.token_hex(16),
        command=_command("Write-Output 'kept going'; exit 3"), console_lock=threading.Lock(),
        on_started=lambda: True, cancel_probe=lambda: False, phase_observer=lambda _: None,
    )
    assert (outcome.termination, outcome.exit_code) == ("exited", 3) and b"kept going" in outcome.output
    assert not old.exists() and recent.exists()
