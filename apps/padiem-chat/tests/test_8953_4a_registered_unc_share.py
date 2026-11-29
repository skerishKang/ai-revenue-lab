"""#8953 4A / #8037: a registered UNC share is searchable, not a new grant.

The PowerShell tests mock Get-Item; they never contact a network share.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

import pytest

from app.claw_pc_search_command import pc_search_command
from app.claw_pc_search_safety import safe_search_gate_lines
from app.oracle_mesh_pc_read import _pc_files_command
from app.pc_share_timeout import (
    PC_SHARE_COMMAND_TIMEOUT_SECONDS,
    registered_share_search_path,
    share_command_prefix,
    share_roots_of,
)


SHARE = "//fileserver/share"
SHARE_WIN = "\\\\fileserver\\share"
OTHER = "//fileserver/share-other"
POWERSHELL = shutil.which("powershell.exe")


@pytest.mark.parametrize("path,approved", [
    (SHARE, SHARE_WIN),
    (SHARE_WIN + "\\reports", SHARE_WIN),
    ("\\\\FILESERVER\\SHARE\\reports\\2026", SHARE_WIN),
    ("//fileserver/share/team", SHARE_WIN),
])
def test_registered_share_and_children_keep_windows_spelling(path, approved):
    assert registered_share_search_path(path, [approved]) == (
        "\\\\" + path.replace("\\", "/").lstrip("/").replace("/", "\\")
    )
    command = pc_search_command(
        roots=[{"label": "share", "path": path}], query="report",
        mode="name", registered_share_roots=[approved],
    )
    assert command.isascii()
    assert "Test-SafeSearchItem" in command
    assert "$timeLimit=180" in command


@pytest.mark.parametrize("path,approved", [
    (SHARE, []),
    (SHARE, ["//fileserver/other"]),
    (OTHER, [SHARE_WIN]),
    ("//other/share", [SHARE_WIN]),
    ("//fileserver", [SHARE_WIN]),
    ("//fileserver/share/../outside", [SHARE_WIN]),
    ("\\\\?\\C:\\users", [SHARE_WIN]),
])
def test_unregistered_share_is_refused_even_with_a_matching_prefix(path, approved):
    assert registered_share_search_path(path, approved) is None
    with pytest.raises(ValueError, match="(registered|roots)"):
        pc_search_command(
            roots=[{"label": "share", "path": path}],
            query="file", mode="content", registered_share_roots=approved,
        )


def test_registered_share_search_keeps_8037_declaration_and_20_second_bound():
    assert PC_SHARE_COMMAND_TIMEOUT_SECONDS == 20
    declared = share_roots_of([{"path": SHARE}])
    assert declared == [SHARE_WIN]
    prefix = share_command_prefix([{"path": SHARE}])
    command = pc_search_command(
        roots=[{"label": "share", "path": SHARE}],
        query="report", mode="content",
        registered_share_roots=declared,
    )
    assert prefix.startswith("$padiemShareTargets=@(")
    assert "Test-SafeSearchItem" in command
    assert command.count("$roots=@(") == 1
    assert (prefix + command).isascii()


def test_filtered_listing_accepts_only_an_explicit_registered_share():
    args = dict(op="list", root=SHARE, relative="reports", filter_term="annual")
    with pytest.raises(ValueError, match="registered"):
        _pc_files_command(**args)
    with pytest.raises(ValueError, match="registered"):
        _pc_files_command(**args, registered_share_roots=["//fileserver/share-other"])
    script = _pc_files_command(**args, registered_share_roots=[SHARE_WIN])
    assert script.isascii()
    assert "$needle=" in script
    assert "guardRoot" in script


def _test_gate(
    tmp_path, *, declared: str, candidate: str,
    item_flags: int = 32, parent_flags: int = 16,
    root: str = SHARE_WIN,
) -> bool:
    def ps_literal(text: str) -> str:
        return "'" + text.replace("'", "''") + "'"

    gate = safe_search_gate_lines()
    script = "\n".join([
        "$ErrorActionPreference='Stop'",
        "$padiemShareTargets=@(" + ps_literal(declared) + ")",
        "$mockParentFlags=" + str(parent_flags),
        "function Get-Item {",
        "  [CmdletBinding()] param([string]$LiteralPath,[switch]$Force)",
        "  # All returned nodes are synthetic. No UNC network access is made.",
        "  $attribute=16",
        "  if($LiteralPath -like '*\\hidden'){$attribute=$mockParentFlags}",
        "  [pscustomobject]@{FullName=$LiteralPath; PSIsContainer=$true; Attributes=$attribute}",
        "}",
        *gate,
        "$item=[pscustomobject]@{FullName=" + ps_literal(candidate) +
        "; Attributes=" + str(item_flags) + "; Length=10}",
        "Test-SafeSearchItem $item " + ps_literal(root) + " | ConvertTo-Json -Compress",
        "",
    ])
    file = tmp_path / "unc-search-safety.ps1"
    file.write_text(script, encoding="utf-8-sig")
    run = subprocess.run(
        [POWERSHELL, "-NoProfile", "-NonInteractive", "-File", str(file)],
        capture_output=True, text=True, timeout=8,
    )
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip())


@pytest.mark.skipif(sys.platform != "win32" or not POWERSHELL, reason="Windows-only")
def test_unc_share_gate_enforces_scope_and_path_attributes_without_network(tmp_path):
    base = SHARE_WIN
    good = base + "\\dept\\visible.txt"
    assert _test_gate(tmp_path, declared=base, candidate=good) is True
    assert _test_gate(tmp_path, declared="\\\\fileserver\\other", candidate=good) is False
    assert _test_gate(tmp_path, declared=base, candidate=
                      "\\\\fileserver\\share-other\\dept\\visible.txt") is False
    assert _test_gate(tmp_path, declared=base, candidate=base+"\\dept\\hidden.txt",
                      item_flags=2) is False
    assert _test_gate(tmp_path, declared=base, candidate=base+"\\dept\\system.txt",
                      item_flags=4) is False
    assert _test_gate(tmp_path, declared=base, candidate=base+"\\dept\\junction",
                      item_flags=1024) is False
    assert _test_gate(tmp_path, declared=base, candidate=base+"\\hidden\\secret.txt",
                      parent_flags=18) is False
    assert _test_gate(tmp_path, declared=base, candidate=good,
                      root=base+"\\other") is False
