"""Build Windows commands for replayable PC search and listing pages."""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

from padiem_ai_core.pc_walk_arguments import SEARCH_PAGE_ROWS, WALK_CURSOR
from padiem_ai_core.powershell_literal import ps_utf8_literal

from .claw_pc_parser_exe import pc_parser_function_lines, pc_parser_search_lines
from .claw_pc_search_command import (
    PC_SEARCH_OFFICE_EXTENSIONS, PC_SEARCH_TEXT_EXTENSIONS, pc_search_query,
)
from .claw_pc_search_legacy import legacy_walk_document_function_lines
from .claw_pc_search_pager import _root_ok
from .pc_share_timeout import registered_share_search_path, share_roots_of

_SOURCE = Path(__file__).parent

#: One walk command's wall-clock share of the console (#9124 item 4). It is not a
#: limit on a search: the page ends with `next_cursor` and the caller continues, so a
#: long recursive search is served in slices and never holds the read-only worker
#: (or the PC's console turn) for one long stretch.
PC_WALK_SLICE_MS = 20_000  # tier-limit-keep: 2 console turn slice; the page ends with next_cursor and the walk continues, not a quota


def pc_walk_command(
    *, roots: list[tuple[str, str]], mode: str, owner: str, device: str,
    request_ref: str, cursor: str | None = None, query: str = "",
    depth: int = 1, page_size: int = SEARCH_PAGE_ROWS, cancel: bool = False,
    registered_share_roots: list[str] | None = None,
    test_state_root: str | None = None, slice_ms: int = PC_WALK_SLICE_MS,
    parser_ready: bool = False, max_results: int | None = None,
    total_scan_cap: int | None = None, session_time_ms: int | None = None,
    content_max_bytes: int | None = None,
) -> str:
    """The roots and identities come from the signed server-side PC grant."""
    if (mode not in {"list", "name", "content"} or not roots
            or not 1 <= page_size <= SEARCH_PAGE_ROWS or type(depth) is not int or depth < 1
            or (mode == "list" and cancel)
            or (mode != "list" and not pc_search_query(query))
            or (cursor is not None and WALK_CURSOR.fullmatch(cursor) is None)
            or (cancel and cursor is None)
            or type(slice_ms) is not int or not 1 <= slice_ms <= 600_000):  # tier-limit-keep: 2 콘솔 차례 조각(페이지가 next_cursor로 이어짐)
        raise ValueError("invalid PC walk")
    # A grade row's whole-search budget. None (the verified administrator row)
    # means our totals do not cut the search; the page still ends with
    # next_cursor, so an unbounded search is served in slices.
    for value in (max_results, total_scan_cap, session_time_ms, content_max_bytes):
        if value is not None and (type(value) is not int or value < 1):
            raise ValueError("invalid PC walk budget")
    shares = (
        share_roots_of(path for _, path in roots)
        if registered_share_roots is None else registered_share_roots
    )
    directories = []
    for label, path in roots:
        if len(path) == 2 and path[1] == ":":
            path += "/"
        if not _root_ok(path, allow_share=bool(shares)):
            raise ValueError("invalid PC walk root")
        if path.startswith(("//", "\\\\")):
            path = registered_share_search_path(path, shares)
            if path is None:
                raise ValueError("unregistered PC walk share")
        directories.append({"label": label, "path": path})
    binding = json.dumps(
        [owner, device, directories, mode, query, depth, parser_ready],
        ensure_ascii=False, separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(binding.encode("utf-8")).hexdigest()
    config = {
        "roots": directories, "mode": mode, "query": query, "depth": str(depth),
        "binding": fingerprint, "cursor": cursor,
        "start": "walk_" + hashlib.sha256(
            (fingerprint + "\n" + request_ref).encode("utf-8"),
        ).hexdigest()[:32],
        "page_size": page_size, "cancel": cancel, "test_state_root": test_state_root,
        "slice_ms": slice_ms, "parser_ready": parser_ready,
        "max_results": max_results, "total_scan_cap": total_scan_cap,
        "session_ms": session_time_ms, "content_max_bytes": content_max_bytes,
    }
    setup = "$config=" + ps_utf8_literal(json.dumps(config)) + "|ConvertFrom-Json"
    snippets = []
    if mode != "list":
        snippets.append((_SOURCE / "claw_pc_walk_search.ps1").read_text(encoding="utf-8"))
        snippets.append("$textExtensions=@(" + ",".join(map(ps_utf8_literal, PC_SEARCH_TEXT_EXTENSIONS)) + ")")
        snippets.append("$officeExtensions=@(" + ",".join(map(ps_utf8_literal, PC_SEARCH_OFFICE_EXTENSIONS)) + ")")
    if mode == "content":
        if parser_ready:
            snippets.extend(pc_parser_function_lines(source_max_bytes=content_max_bytes))
            snippets.extend(pc_parser_search_lines())
        else:
            source = (_SOURCE / "claw_pc_walk_document.py").read_bytes()
            snippets.append("$documentCode='" + base64.b64encode(source).decode("ascii") + "'")
            snippets.extend(legacy_walk_document_function_lines())
    walker = (_SOURCE / "claw_pc_walk.ps1").read_text(encoding="utf-8")
    # The signed walk config carries the verified UNC paths. The legacy timed
    # share declaration is for the member command, not administrator pages.
    # The Windows PowerShell stdin console needs a blank line after a block.
    return "\n".join(["& {", setup, *snippets, walker, "}"]) + "\n\n"
