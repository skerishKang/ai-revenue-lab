"""#8953 4A: reviewed bounded PC-side search script and checkpoint contract.

This is a staged PC implementation. The public MCP/Engine integration belongs
to 4B and must not accept caller-supplied owner, device or state directories.
"""
from __future__ import annotations

from pathlib import Path
import re

from padiem_ai_core.powershell_literal import ps_utf8_literal

_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,128}\Z")
_CURSOR = re.compile(r"[0-9a-f]{32}\Z")
MAX_PAGE = 50
MAX_RESULTS = 2000
MAX_SCAN_PER_PAGE = 5000
MAX_SCANNED_TOTAL = 100000
MAX_WALL_TIME_MS = 180000
RETENTION_SECONDS = 600


def _checked_id(value: str, field: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError(field + " invalid")
    return value


def pc_search_page_command(
    *, root: str, query: str, mode: str, owner_id: str, device_id: str,
    cursor: str | None = None, include_hidden: bool = False,
    page_size: int = MAX_PAGE, page_scan_cap: int = 4000,
    total_scan_cap: int = 50000, time_limit_ms: int = MAX_WALL_TIME_MS,
    test_state_root: str | None = None, test_only: bool = False,
) -> str:
    """Render PC PowerShell with trusted validated values and no arbitrary shell."""
    if (not isinstance(root, str) or not root or len(root) > 2048
            or len(root) < 3 or root[0].lower() not in "abcdefghijklmnopqrstuvwxyz"
            or root[1] != ":" or root[2] not in "\\/"
            or any(ord(c) < 32 for c in root) or root.startswith(("\\", "//"))
            or not isinstance(query, str) or not 0 < len(query) <= 200
            or any(ord(c) < 32 for c in query) or mode not in ("name", "content")
            or type(include_hidden) is not bool):
        raise ValueError("invalid search input")
    _checked_id(owner_id, "owner")
    _checked_id(device_id, "device")
    if cursor is not None and (
            not isinstance(cursor, str) or _CURSOR.fullmatch(cursor) is None):
        raise ValueError("invalid cursor")
    for value, lo, hi in (
        (page_size, 1, MAX_PAGE),
        (page_scan_cap, 1, MAX_SCAN_PER_PAGE),
        (total_scan_cap, 1, MAX_SCANNED_TOTAL),
        (time_limit_ms, 1, MAX_WALL_TIME_MS),
    ):
        if type(value) is not int or not lo <= value <= hi:
            raise ValueError("invalid search limits")
    if test_state_root is not None and (
            not test_only or not isinstance(test_state_root, str)
            or not test_state_root or len(test_state_root) > 2048):
        raise ValueError("state root override is test-only")
    state_root = (
        ps_utf8_literal(test_state_root)
        if test_state_root is not None else
        "([IO.Path]::Combine([Environment]::GetFolderPath('CommonApplicationData'),"
        " 'Padiem','search-sessions'))"
    )
    assignments = [
        "$Root=" + ps_utf8_literal(root),
        "$Query=" + ps_utf8_literal(query),
        "$Mode=" + ps_utf8_literal(mode),
        "$Owner=" + ps_utf8_literal(owner_id),
        "$Device=" + ps_utf8_literal(device_id),
        "$Cursor=" + ps_utf8_literal(cursor or ""),
        "$StateRoot=" + state_root,
        "$IncludeHidden=" + ("$true" if include_hidden else "$false"),
        "$PageSize=" + str(page_size),
        "$PageScanCap=" + str(page_scan_cap),
        "$TotalScanCap=" + str(total_scan_cap),
        "$TimeLimitMs=" + str(time_limit_ms),
    ]
    script = Path(__file__).with_name("claw_pc_search_pager.ps1").read_text(
        encoding="utf-8"
    )
    return "\n".join(assignments) + "\n" + script + "\n"


def pc_search_cancel_command(
    *, search_id: str, owner_id: str, device_id: str,
    test_state_root: str | None = None, test_only: bool = False,
) -> str:
    """Only mark cancellation of an existing owner/device-bound PC checkpoint."""
    if not isinstance(search_id, str) or _CURSOR.fullmatch(search_id) is None:
        raise ValueError("invalid search id")
    _checked_id(owner_id, "owner")
    _checked_id(device_id, "device")
    if test_state_root is not None and (not test_only or not test_state_root):
        raise ValueError("state root override is test-only")
    root = (ps_utf8_literal(test_state_root) if test_state_root is not None else
            "([IO.Path]::Combine([Environment]::GetFolderPath('CommonApplicationData'),"
            " 'Padiem','search-sessions'))")
    return "\n".join([
        "$ErrorActionPreference='Stop'",
        "$base=" + root,
        "$id=" + ps_utf8_literal(search_id),
        "$owner=" + ps_utf8_literal(owner_id),
        "$device=" + ps_utf8_literal(device_id),
        "$file=Join-Path $base ('search_'+$id+'.json')",
        "if(-not(Test-Path -LiteralPath $file -PathType Leaf)){"
        "'{\"ok\":false,\"error\":\"search_cursor_unknown\"}';return}",
        "$info=Get-Item -LiteralPath $file -Force",
        "if(($info.Attributes -band 1024) -ne 0){"
        "'{\"ok\":false,\"error\":\"search_cursor_invalid\"}';return}",
        "$state=Get-Content -LiteralPath $file -Raw -Encoding UTF8|ConvertFrom-Json",
        "if($state.owner -cne $owner -or $state.device -cne $device){"
        "'{\"ok\":false,\"error\":\"search_cursor_owner_mismatch\"}';return}",
        "if($state.status -cne 'running'){"
        "'{\"ok\":false,\"error\":\"search_already_finished\"}';return}",
        "$marker=Join-Path $base ('search_'+$id+'.cancel')",
        "if(-not(Test-Path -LiteralPath $marker)){"
        "[IO.File]::WriteAllText($marker,'cancel',[Text.UTF8Encoding]::new($false))}",
        "'{\"ok\":true,\"status\":\"cancellation_requested\"}'",
        "",
    ])
