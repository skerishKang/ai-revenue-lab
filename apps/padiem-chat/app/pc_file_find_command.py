"""The file panel's search by name, as the PowerShell command a PC runs.

Kept apart from the routes so that whoever compares the command with another reader of the same
folder (the PC helper, #9124 files) needs the command only, not the web server.
"""
from __future__ import annotations

from typing import Any

from .oracle_mesh_pc_paths import _pc_files_powershell_literal


def _ps_name_pattern(name: str) -> str:
    """#7560: the statement that sets ``$padiemFindPattern`` for one find command.

    The typed name travels as one quoted literal (all five PowerShell quote
    characters doubled), or past ASCII as its UTF-8 Base64, and is wildcard-escaped
    on the PC only after PowerShell has read it (``[WildcardPattern]::Escape``), so a
    name typed with `*`, `?` or `[` is that literal name and no quote character in it
    closes the string.
    """

    return ("$padiemFindPattern = '*' + [System.Management.Automation.WildcardPattern]::Escape("
            + _pc_files_powershell_literal(name) + ") + '*'; ")


_FOUND_TAIL = (" | Select-Object FullName, Name, Length, LastWriteTimeUtc, PSIsContainer"
               " | ConvertTo-Json -Compress")


def _seed_search_command(roots: list[dict[str, Any]], name: str) -> str:
    """The granted folders one level deep: what matches here, and what is left to look in.

    The cmdlet-only shape the existing listing command uses — no native program, so the
    reply keeps reporting no exit code — and deliberately no `-First`: an owner asking
    where a file is must not get an answer that silently stops at a number. The folder
    rows are the plan for the rest of the sweep, which is why they come back with the
    matches rather than being filtered away.
    """

    paths = ", ".join(_pc_files_powershell_literal(str(root["path"])) for root in roots)
    return (
        _ps_name_pattern(name)
        + "Get-ChildItem -LiteralPath @(" + paths + ")"
        + " -Force -ErrorAction SilentlyContinue"
        + " | Where-Object { $_.PSIsContainer -or $_.Name -like $padiemFindPattern }"
        + _FOUND_TAIL
    )


def _sweep_command(folder: str, name: str) -> str:
    """One whole subtree, by name — the next call asks for the next folder.

    Splitting the search this way is what keeps a PC usable: a single whole-drive
    command answers only at its end and nothing else runs on that PC until then, while
    every folder here is still swept, so no match is left out and no count is capped.
    """

    # The folder is a variable first: past ASCII its value is an expression, which a
    # bare command argument would read as text.
    return (
        _ps_name_pattern(name)
        + "$padiemFindFolder = " + _pc_files_powershell_literal(folder) + "; "
        + "Get-ChildItem -LiteralPath $padiemFindFolder"
        + " -Recurse -Force -ErrorAction SilentlyContinue"
        + " | Where-Object { $_.Name -like $padiemFindPattern }"
        + _FOUND_TAIL
    )
