"""A drive list read with one ordinary remote command, not an agent console expression.

The queue lists a PC under ``requested`` when a person looked at its drives and the last
list is older than ten minutes. This source answers that request with exactly one remote
command to that PC: a short PowerShell read of the Windows logical disks, sent through the
same command port and the same per-PC console line the read lane uses. Nothing is installed
on the PC and nothing stays behind: the old agent watcher kept a timer and a message pump
inside the MeshAgent, and it needed the operator account's agent console right, which this
deployment does not grant.

A PC whose console line is held by a command, a PC that does not answer, and an answer that
is not a drive list all give no row. A failed read is never an empty disk list, and the
request is still open on the queue side, so the next round tries once more until the ask
expires.

Counting only: the line this module adds to ``pc_probe`` is how many such commands were
sent, never a PC name, id, path or label.
"""
from __future__ import annotations

import base64
import inspect
import json
from typing import Any, Callable, Iterable, Optional

from padiem_ai_core.pc_drive_inventory import DriveInventoryError, validate_drive_inventory

from .local_agent_mesh_console_minute import console_exchange
from .local_agent_pc_probe import STATS

DRIVE_MARKER = "PADIEM_PC_DRIVES="
#: How long one drive command may take before it is given up: the answer window of the
#: read lane's own path check, which runs the same kind of short PowerShell read.
DRIVE_COMMAND_SECONDS = 30  # tier-limit-keep: 4 one short PowerShell read, as long as the read lane's path check

# One line, single quotes only: the same shape as the read lane's scripts, so the console
# never parses it as several inputs. An unreadable disk table raises (ErrorActionPreference
# Stop) and prints no marker, so the failure is never read as an empty list.
DRIVE_COMMAND_SCRIPT = (
    "$ErrorActionPreference = 'Stop';"
    "$kinds = @{2='removable';3='fixed';4='network';5='cdrom';6='ramdisk'};"
    "$rows = @();"
    "foreach ($d in @(Get-CimInstance -ClassName Win32_LogicalDisk)) {"
    " $id = [string]$d.DeviceID;"
    " if ($id -notmatch '^[A-Za-z]:$') { continue };"
    " $path = $id.Substring(0,1).ToUpper() + ':/';"
    " $name = $path;"
    " if ($d.VolumeName -is [string]) { $name = [regex]::Replace($d.VolumeName, '[\\x00-\\x1f\\x7f]', '') };"
    " $free = $null; if ($null -ne $d.FreeSpace) { $free = [int64]$d.FreeSpace };"
    " $total = $null; if ($null -ne $d.Size) { $total = [int64]$d.Size };"
    " $kind = 'unknown'; if ($kinds.ContainsKey([int]$d.DriveType)) { $kind = $kinds[[int]$d.DriveType] };"
    " $rows += [ordered]@{path=$path; name=$name; kind=$kind; free_bytes=$free; total_bytes=$total}"
    "};"
    "$json = ConvertTo-Json -InputObject @($rows) -Compress;"
    "Write-Output ('" + DRIVE_MARKER + "' + [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)));"
)


def parse_drive_output(raw: Any) -> Optional[list[dict[str, Any]]]:
    """The validated drive list in one command's output, or ``None`` for anything else."""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    for line in bytes(raw).decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line.startswith(DRIVE_MARKER):
            continue
        try:
            value = json.loads(base64.b64decode(line[len(DRIVE_MARKER):], validate=True))
            return validate_drive_inventory(value)
        except (ValueError, TypeError, DriveInventoryError):
            return None
    return None


class MeshDriveCommandSource:
    """Callable ``source(device_ids)`` for the drive reporter: one command per requested PC."""

    def __init__(self, *, run: Callable[[str], Any],
                 busy: Optional[Callable[[str], bool]] = None) -> None:
        if not callable(run) or (busy is not None and not callable(busy)):
            raise ValueError("a drive command source needs a run callable")
        self._run = run
        self._busy = busy

    def __call__(self, device_ids: Iterable[str]) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for node in sorted({value for value in device_ids if isinstance(value, str) and value}):
            try:
                # A PC whose console line is held is not asked: the next round tries again.
                if self._busy is not None and self._busy(node):
                    continue
                STATS.record_on_demand(1)
                drives = parse_drive_output(self._run(node))
            except Exception:
                continue
            if drives is not None:
                rows.append({"device_id": node, "drives": drives})
        return rows


def run_drive_command(executor: Any, node_ref: str) -> Optional[bytes]:
    """One drive command on one PC through the executor's own command port and console line."""
    port = getattr(executor, "_command_port", None)
    if port is None:
        return None
    options: dict[str, Any] = {
        "node_ref": node_ref, "command": DRIVE_COMMAND_SCRIPT,
        "timeout_seconds": DRIVE_COMMAND_SECONDS,
    }
    # A drive list never ends a process on the PC, so it never asks the port to reap one.
    if "reap_idle_on_timeout" in inspect.signature(port.run_command).parameters:
        options["reap_idle_on_timeout"] = False
    with executor._console_lock(node_ref), console_exchange("read", node_ref):
        outcome = port.run_command(**options)
    if getattr(outcome, "termination", None) not in ("exited", "no_exit_code"):
        return None
    output = getattr(outcome, "output", None)
    return bytes(output) if isinstance(output, (bytes, bytearray)) else None


__all__ = ["DRIVE_COMMAND_SCRIPT", "DRIVE_COMMAND_SECONDS", "DRIVE_MARKER",
           "MeshDriveCommandSource", "parse_drive_output", "run_drive_command"]
