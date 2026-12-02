"""The user-session helper's own facts, read with one ordinary remote command on a PC that was asked for.

The helper report has two halves. Its release, digest and update record are read from the status file
the helper writes (the private read port). Whether the helper can take a command right now cannot be
read from a file: it is the helper's pipe being open, the helper's task being registered and somebody
being signed in to Windows. The old round got those three from an agent console expression, which needs
the operator account's agent console right that this deployment does not grant, so they came back unknown
and nothing could say a PC was ready.

This module reads them the way the drive list is read (local_agent_mesh_drive_command): one short
PowerShell command, sent through the same command port and the same per-PC console line, only for a PC a
reader asked for. It lists file names and a process table; it opens no pipe, starts no process, writes
nothing and leaves nothing behind. A value it could not read is null, which the server treats as not known,
never as not ready.

A PC whose console line is held, a PC that does not answer and an answer that is not this report give no
row, and the file half is still read and reported.
"""
from __future__ import annotations

import base64
import inspect
import json
from typing import Any, Callable, Iterable, Optional

from padiem_ai_core.pc_helper_ready import HelperReadyError, validate_helper_ready

from .local_agent_mesh_console_minute import console_exchange

HELPER_MARKER = "PADIEM_HELPER_READY="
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
                # A PC whose console line is held is not asked; its file half is still read.
                if self._busy is not None and self._busy(node):
                    continue
                if self._on_command is not None:
                    self._on_command(1)
                state = parse_helper_output(self._run(node))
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


__all__ = ["HELPER_COMMAND_SCRIPT", "HELPER_COMMAND_SECONDS", "HELPER_MARKER",
           "MeshHelperCommandSource", "parse_helper_output", "run_helper_command"]
