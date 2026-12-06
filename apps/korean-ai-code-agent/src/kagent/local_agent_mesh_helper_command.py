"""The whole helper report of a PC, read with one ordinary remote command.

The helper report has two halves. Whether the helper can take a command right now is the helper's pipe
being open, the helper's task being registered and somebody being signed in to Windows. Its release,
digest and update record are in the status file the helper writes, and the updater's script and task
say whether the updater is the released one.

Both halves are read by one short PowerShell command, sent the way the drive list is read
(local_agent_mesh_drive_command): through the same command port and the same per-PC console line. It
lists file names and a process table and reads two small files; it opens no pipe, starts no process,
writes nothing and leaves nothing behind. A value it could not read is null, which the server treats as
not known, never as not ready.

The two files are never fetched through the agent's file transfer. That transfer opens a file so that
nobody else may write, rename or delete it, and closes it only when the last block has gone out: a
transfer that is cut short (the executor restarts, the transfer stalls) leaves the file open inside the
agent until the agent itself restarts, and every later replacement of that file fails with "file in
use". That is how an updater script and a helper status file became impossible to replace on a PC
(2026-11-29 and 2026-11-30). The command instead opens each file allowing others to read, write, rename
and delete it, holds it for the few milliseconds the read takes, and runs in a process that ends with
the command, so nothing it opened can outlive it.

A PC whose console line is held, a PC that does not answer and an answer that is not this report give no
row, and nothing is reported for that PC.
"""
from __future__ import annotations

import base64
import binascii
import inspect
import json
import re
from typing import Any, Callable, Iterable, Optional

from padiem_ai_core.pc_helper_ready import (
    HelperReadyError, validate_helper_ready, validate_share_candidates,
)

from .local_agent_mesh_console_minute import console_exchange

HELPER_MARKER = "PADIEM_HELPER_READY="
#: The second line of the answer: what the helper's status file and the updater's script and task say.
HELPER_FILES_MARKER = "PADIEM_HELPER_FILES="
#: #7978: the user helper's own share-candidate file, read beside the status file.
#: It is the one file the signed-in user can write (the status record is read
#: only for that account), so the user session refreshes it on its existing tick.
SHARE_CANDIDATES_MARKER = "PADIEM_SHARE_CANDIDATES="
#: The status file is a few hundred bytes and the updater script some tens of kilobytes; a larger file is
#: not this file, and is left unread (the same bounds the file transfer used).
STATUS_FILE_MAX_BYTES = 8192  # tier-limit-keep: 4 a status record of a few hundred bytes, with room
UPDATER_SOURCE_MAX_BYTES = 131072  # tier-limit-keep: 4 an updater script of some tens of kilobytes, with room
_FILE_KEYS = ("status", "updater_source_sha256", "updater_task_present")
_SHA256 = re.compile(r"[0-9a-f]{64}")
#: How the command opens a file: others may read, write, rename and delete it meanwhile.
_OPEN_SHARED = "'Open', 'Read', 'ReadWrite,Delete'"
#: How long one such command may take: the same short PowerShell read as the drive list.
HELPER_COMMAND_SECONDS = 30  # tier-limit-keep: 4 one short PowerShell read, as long as the drive list command
_FLAGS = ("task_present", "install_dir_present", "pipe_open", "interactive_session")

# One line, single quotes only, like the drive command and the read lane's scripts. Every fact is read
# on its own, so one that cannot be read leaves null and never hides the others.
HELPER_COMMAND_SCRIPT = (
    "$ErrorActionPreference = 'SilentlyContinue';"
    "$o = [ordered]@{task_present=$null;install_dir_present=$null;pipe_open=$null;interactive_session=$null};"
    "$w = [string]$env:windir; $t = '\\Tasks\\Padiem\\PadiemUserSessionHelper';"
    "if ($w) { $o.task_present = [bool]((Test-Path -LiteralPath ($w + '\\System32' + $t)) -or"
    " (Test-Path -LiteralPath ($w + '\\Sysnative' + $t))) };"
    "if ($env:ProgramData) { $o.install_dir_present = [bool](Test-Path -LiteralPath ($env:ProgramData + '\\Padiem')) };"
    "$n = @([IO.Directory]::GetFiles('\\\\.\\pipe\\'));"
    "if ($n.Count -gt 0) { $o.pipe_open = [bool](@($n | Where-Object"
    " { ([IO.Path]::GetFileName([string]$_)).ToLower().StartsWith('padiem-user-helper-dev_') }).Count) };"
    "$p = @(Get-CimInstance -ClassName Win32_Process -Filter 'Name=''explorer.exe''');"
    "if ($?) { $o.interactive_session = [bool](@($p | Where-Object { $_.SessionId -ne 0 }).Count) };"
    "$json = ConvertTo-Json -InputObject $o -Compress;"
    "Write-Output ('" + HELPER_MARKER + "' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)));"
    # The file half. Each file is opened so that nobody is kept from replacing it, read, and closed at once.
    # Only what was read is said: a file that is missing or cannot be read leaves null (not known).
    "$f = [ordered]@{status=$null;updater_source_sha256=$null;updater_task_present=$null};"
    "$d = [string]$env:ProgramData;"
    "if ($d) {"
    " $s = $null;"
    " try { $s = [IO.File]::Open(($d + '\\Padiem\\helper-status.json'), " + _OPEN_SHARED + ");"
    " if ($s.Length -le " + str(STATUS_FILE_MAX_BYTES) + ") { $b = New-Object byte[] ([int]$s.Length);"
    " if ($s.Read($b, 0, $b.Length) -eq $b.Length) { $f.status = [Convert]::ToBase64String($b) } } }"
    " catch { } finally { if ($s) { $s.Dispose() } };"
    " $s = $null; $h = $null;"
    " try { $s = [IO.File]::Open(($d + '\\PadiemHelperUpdater\\update.ps1'), " + _OPEN_SHARED + ");"
    " if ($s.Length -le " + str(UPDATER_SOURCE_MAX_BYTES) + ") { $h = [Security.Cryptography.SHA256]::Create();"
    " $f.updater_source_sha256 = [BitConverter]::ToString($h.ComputeHash($s)).Replace('-', '').ToLower() } }"
    " catch { } finally { if ($h) { $h.Dispose() }; if ($s) { $s.Dispose() } } };"
    "if ($w) { $u = '\\Tasks\\Padiem\\PadiemUserHelperUpdater';"
    " foreach ($x in @(($w + '\\System32' + $u), ($w + '\\Sysnative' + $u))) {"
    " $i = New-Object IO.FileInfo $x; if ($i.Exists -and $i.Length -gt 0) { $f.updater_task_present = $true } } };"
    "$json = ConvertTo-Json -InputObject $f -Compress;"
    "Write-Output ('" + HELPER_FILES_MARKER + "' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)));"
    # #7978: the user-owned share-candidate file. The mapping itself is read in
    # the signed-in user's session by the helper; this command only carries the
    # resulting file. The path is the loaded user hive's own LOCALAPPDATA, never
    # the SYSTEM account's, and a profile without the file is skipped so a
    # service profile ahead of the active one cannot hide it.
    # A test may point at a temp file; production never sets this variable.
    "$sharePath = [string]$env:PADIEM_SHARE_CANDIDATES_FILE;"
    "if (-not $sharePath) { foreach ($h in @(Get-ChildItem Registry::HKEY_USERS -ErrorAction SilentlyContinue | Where-Object { $_.PSChildName -match '^S-1-5-21-' })) { try { $lad = (Get-ItemProperty -Path ($h.PSPath + '\\Volatile Environment') -Name LOCALAPPDATA -ErrorAction Stop).LOCALAPPDATA; $p = $lad + '\\Padiem\\share-candidates.json'; if ($lad -and (Test-Path -LiteralPath $p -PathType Leaf)) { $sharePath = $p; break } } catch { } } };"
    "$share = $null;"
    "if ($sharePath) { $fs = $null; try { $fs = [IO.File]::Open($sharePath, " + _OPEN_SHARED + "); if ($fs.Length -le " + str(STATUS_FILE_MAX_BYTES) + ") { $sb = New-Object byte[] ([int]$fs.Length); if ($fs.Read($sb, 0, $sb.Length) -eq $sb.Length) { $share = [Convert]::ToBase64String($sb) } } } catch { } finally { if ($fs) { $fs.Dispose() } } };"
    "Write-Output ('" + SHARE_CANDIDATES_MARKER + "' + [string]$share);"
)


def parse_helper_output(raw: Any) -> Optional[dict[str, Any]]:
    """The helper facts in one command's output as a readiness observation, or None for anything else."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    for line in bytes(raw).decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith(HELPER_MARKER):
            continue
        try:
            value = json.loads(base64.b64decode(line[len(HELPER_MARKER):], validate=True))
            if not isinstance(value, dict) or set(value) != set(_FLAGS):
                return None
            return validate_helper_ready({**{key: value[key] for key in _FLAGS}, "helper_build": None})
        except (ValueError, TypeError, HelperReadyError):
            return None
    return None


def parse_helper_files(raw: Any) -> Optional[dict[str, Any]]:
    """The file half of one command's output: the status file's bytes, the updater script's digest and
    whether the updater's task is there. None for anything that is not exactly that."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    for line in bytes(raw).decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith(HELPER_FILES_MARKER):
            continue
        try:
            value = json.loads(base64.b64decode(line[len(HELPER_FILES_MARKER):], validate=True))
            if not isinstance(value, dict) or set(value) != set(_FILE_KEYS):
                return None
            status, digest, task = (value[key] for key in _FILE_KEYS)
            if status is not None:
                if not isinstance(status, str):
                    return None
                status = base64.b64decode(status, validate=True)
                if len(status) > STATUS_FILE_MAX_BYTES:
                    return None
            if digest is not None and (not isinstance(digest, str) or _SHA256.fullmatch(digest) is None):
                return None
            if task is not None and task is not True:
                return None
            return {"status": status, "updater_source_sha256": digest, "updater_task_present": task}
        except (ValueError, TypeError, binascii.Error):
            return None
    return None


def parse_share_candidates(raw: Any) -> Optional[list[str]]:
    """The share units the user session wrote, or None when this answer has none.

    The file is the user's own record; a value it carries is still validated by
    the one wire grammar before it is allowed into a report. Anything malformed
    costs the share list only, never the rest of the readiness answer.
    """
    if not isinstance(raw, (bytes, bytearray)):
        return None
    for line in bytes(raw).decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith(SHARE_CANDIDATES_MARKER):
            continue
        encoded = line[len(SHARE_CANDIDATES_MARKER):].strip()
        if not encoded:
            return None
        try:
            value = json.loads(base64.b64decode(encoded, validate=True))
        except (ValueError, TypeError, binascii.Error):
            return None
        entries = value.get("share_candidates") if isinstance(value, dict) else value
        if not isinstance(entries, list):
            return None
        try:
            validate_share_candidates(entries)
        except HelperReadyError:
            return None
        return entries
    return None


def helper_observation(raw: Any) -> Optional[dict[str, Any]]:
    """One command's whole answer as one readiness observation, or None when it is not this report.

    The status file is read by the same rules as before (``_file_state``); the command's own four facts
    are laid over it. An answer with no file half (or a broken one) is the four facts alone.
    The share units ride beside the status facts and are validated by the reader
    (``_console_states``) with the same grammar the wire uses; this function
    deliberately returns the raw observation so a canonical value is never
    validated twice (the wire carries strings, not canonical objects).
    """
    flags = parse_helper_output(raw)
    files = parse_helper_files(raw) if flags is not None else None
    if flags is None or files is None:
        return flags
    from .local_agent_mesh_helper_ready import _file_state, _wire_share_candidates

    state: dict[str, Any] = dict(flags)
    if files["status"] is not None:
        state = {**_file_state(files["status"])[0], **{key: flags[key] for key in _FLAGS}}
        # _file_state hands back the wire's canonical entries; the observation
        # is a wire-shaped record, so put the old record's list back in strings.
        previous = _wire_share_candidates(state.get("share_candidates"))
        if previous:
            state["share_candidates"] = previous
        else:
            state.pop("share_candidates", None)
    if files["updater_source_sha256"] is not None:
        state.update(updater_source_present=True, updater_source_sha256=files["updater_source_sha256"])
    if files["updater_task_present"] is True:
        state["updater_task_present"] = True
    shares = parse_share_candidates(raw)
    # The user session's fresh file wins over a stale value in the status record.
    if shares:
        state["share_candidates"] = shares
    return state


class MeshHelperCommandSource:
    """Callable source(device_ids) -> rows for the helper report: one command per asked-for PC."""

    def __init__(self, *, run: Callable[[str], Any], busy: Optional[Callable[[str], bool]] = None,
                 on_command: Optional[Callable[[int], None]] = None) -> None:
        if not callable(run) or (busy is not None and not callable(busy)):
            raise ValueError("a helper command source needs a run callable")
        self._run = run
        self._busy = busy
        self._on_command = on_command

    def __call__(self, device_ids: Iterable[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for node in sorted({value for value in device_ids if isinstance(value, str) and value}):
            try:
                # A PC whose console line is held is not asked, and nothing is reported for it.
                if self._busy is not None and self._busy(node):
                    continue
                if self._on_command is not None:
                    self._on_command(1)
                state = helper_observation(self._run(node))
            except Exception:
                continue
            if state is not None:
                rows.append({"device_id": node, "helper": state})
        return rows


def run_helper_command(executor: Any, node_ref: str) -> Optional[bytes]:
    """One helper command on one PC through the executor's own command port and console line."""
    port = getattr(executor, "_command_port", None)
    if port is None:
        return None
    options: dict[str, Any] = {
        "node_ref": node_ref, "command": HELPER_COMMAND_SCRIPT,
        "timeout_seconds": HELPER_COMMAND_SECONDS,
    }
    # A status read never ends a process on the PC, so it never asks the port to reap one.
    if "reap_idle_on_timeout" in inspect.signature(port.run_command).parameters:
        options["reap_idle_on_timeout"] = False
    with executor._console_lock(node_ref), console_exchange("read", node_ref):
        outcome = port.run_command(**options)
    if getattr(outcome, "termination", None) not in ("exited", "no_exit_code"):
        return None
    output = getattr(outcome, "output", None)
    return bytes(output) if isinstance(output, (bytes, bytearray)) else None


__all__ = ["HELPER_COMMAND_SCRIPT", "HELPER_COMMAND_SECONDS", "HELPER_FILES_MARKER", "HELPER_MARKER",
           "SHARE_CANDIDATES_MARKER", "MeshHelperCommandSource", "helper_observation",
           "parse_helper_files", "parse_helper_output", "parse_share_candidates", "run_helper_command"]
