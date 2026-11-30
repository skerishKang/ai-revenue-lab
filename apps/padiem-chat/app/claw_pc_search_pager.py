"""#8953 4A/4B: reviewed bounded PC-side search script and checkpoint contract.

The PC script enumerates one approved folder per session, one page at a time.
Callers never choose an owner, device or state directory: the trusted Chat
server supplies the owner and device, and the state directory is the fixed
PC-side folder. Hidden, system and reparse items are always excluded by the
shared safety gate (claw_pc_search_safety), exactly as the legacy search does.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import re

from padiem_ai_core.powershell_literal import ps_utf8_literal
from padiem_ai_core.pc_tool_limits import (
    MEMBER_LIMITS,
    SEARCH_PAGE_SECONDS_MEMBER,
    SEARCH_SESSION_SECONDS_MEMBER,
)
from .claw_pc_parser_exe import pc_parser_function_lines, pc_parser_search_lines
from .claw_pc_search_safety import safe_search_gate_lines

_ID = re.compile(r"[A-Za-z0-9_.:@-]{1,128}\Z")
_CURSOR = re.compile(r"[0-9a-f]{32}\Z")
MAX_PAGE = 50
MAX_RESULTS = 2000
MAX_SCAN_PER_PAGE = 5000
MAX_SCANNED_TOTAL = 100000
MAX_PAGE_TIME_MS = SEARCH_PAGE_SECONDS_MEMBER * 1000
MAX_SESSION_TIME_MS = SEARCH_SESSION_SECONDS_MEMBER * 1000
RETENTION_SECONDS = SEARCH_SESSION_SECONDS_MEMBER


def _checked_id(value: str, field: str) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise ValueError(field + " invalid")
    return value


def _root_ok(root: object, allow_share: bool) -> bool:
    if not isinstance(root, str) or not root or len(root) > 2048:
        return False
    if any(ord(c) < 32 for c in root):
        return False
    if root.startswith(("\\\\", "//")):
        # A registered share root only; the caller has already matched it
        # against the #8037 declarations (registered_share_search_path).
        parts = root.replace("/", "\\").strip("\\").split("\\")
        return (
            allow_share and len(parts) >= 2
            and all(p and p not in (".", "..", "?") for p in parts)
        )
    return (
        len(root) >= 3 and root[0].lower() in "abcdefghijklmnopqrstuvwxyz"
        and root[1] == ":" and root[2] in "\\/"
        and ".." not in root.replace("/", "\\").split("\\")
    )


def pc_search_page_command(
    *, root: str, query: str, mode: str, owner_id: str, device_id: str,
    cursor: str | None = None, page_size: int = MAX_PAGE,
    page_scan_cap: int | None = 4000, total_scan_cap: int | None = 50000,
    page_time_ms: int | None = MAX_PAGE_TIME_MS,
    session_time_ms: int | None = MAX_SESSION_TIME_MS,
    max_results: int | None = MAX_RESULTS,
    max_content_file_bytes: int | None = MEMBER_LIMITS.search_max_content_file_bytes,
    allow_share: bool = False,
    parser_ready: bool = False,
    test_state_root: str | None = None, test_only: bool = False,
) -> str:
    """Render PC PowerShell with trusted validated values and no arbitrary shell."""
    if (not _root_ok(root, allow_share)
            or not isinstance(query, str) or not 0 < len(query) <= 200
            or any(ord(c) < 32 for c in query) or mode not in ("name", "content")
            or type(allow_share) is not bool):
        raise ValueError("invalid search input")
    _checked_id(owner_id, "owner")
    _checked_id(device_id, "device")
    if cursor is not None and (
            not isinstance(cursor, str) or _CURSOR.fullmatch(cursor) is None):
        raise ValueError("invalid cursor")
    if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE:
        raise ValueError("invalid search limits")
    for value, hi in (
        (page_scan_cap, MAX_SCAN_PER_PAGE),
        (total_scan_cap, MAX_SCANNED_TOTAL),
        (max_results, MAX_RESULTS),
        (max_content_file_bytes, 64 * 1024 * 1024),
    ):
        if value is not None and (type(value) is not int or not 1 <= value <= hi):
            raise ValueError("invalid search limits")
    for value, hi in (
        (page_time_ms, MAX_PAGE_TIME_MS),
        (session_time_ms, MAX_SESSION_TIME_MS),
    ):
        if value is not None and (type(value) is not int or not 1 <= value <= hi):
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
        "$AllowShare=" + ("$true" if allow_share else "$false"),
        "$ParserReady=" + ("$true" if parser_ready else "$false"),
        "$PageSize=" + str(page_size),
        "$PageScanCap=" + ("$null" if page_scan_cap is None else str(page_scan_cap)),
        "$TotalScanCap=" + ("$null" if total_scan_cap is None else str(total_scan_cap)),
        "$MaxResults=" + ("$null" if max_results is None else str(max_results)),
        "$MaxContentBytes=" + ("$null" if max_content_file_bytes is None else str(max_content_file_bytes)),
        "$PageTimeMs=" + ("$null" if page_time_ms is None else str(page_time_ms)),
        "$SessionTimeMs=" + ("$null" if session_time_ms is None else str(session_time_ms)),
    ]
    script = Path(__file__).with_name("claw_pc_search_pager.ps1").read_text(
        encoding="utf-8"
    )
    parts = assignments + safe_search_gate_lines()
    if mode == "content" and parser_ready:
        parts += pc_parser_function_lines(source_max_bytes=max_content_file_bytes)
        parts += pc_parser_search_lines()
    parts.append(script)
    return "\n".join(parts) + "\n"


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


def search_identity(value: str) -> str:
    """Opaque 32-hex owner/device token for the PC state; ids never reach PowerShell."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:32]
