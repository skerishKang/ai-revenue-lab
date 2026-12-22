"""Pick the PC page command using the server-verified caller's limits."""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import PcToolLimits
from padiem_ai_core.pc_walk_arguments import SEARCH_PAGE_ROWS, WALK_CURSOR, valid_list_page, valid_search_page

from .claw_pc_search_command import pc_search_roots
from .claw_pc_search_pager import pc_search_cancel_command, pc_search_page_command, search_identity
from .claw_pc_walk import pc_walk_command
from .oracle_mesh_pc_paths import PC_FILES_LIST_PAGE_SIZE
from .oracle_mesh_pc_read import _pc_files_command, _pc_files_windows_folder
from .pc_file_direct import list_header
from .pc_share_timeout import share_command_prefix, share_roots_of


def search_pc_page(
    *, payload: dict, roots: list[dict], query: str, mode: str, limits: PcToolLimits,
    owner: str, device: str, legacy_device: str, request_ref: str,
    parser_ready: bool = False,
) -> str:
    if not valid_search_page(payload):
        raise ValueError("invalid search page")
    cursor = payload.get("cursor")
    cancel = payload.get("cancel", False)
    size = payload.get("page_size", SEARCH_PAGE_ROWS)
    pairs = pc_search_roots(roots)
    if pairs is None:
        raise ValueError("invalid search roots")
    # A verified administrator has no bound of ours, and a member's *multi-root*
    # search is served by the same bounded walk: its pages, stop/resume cursor
    # and 50-row page come from the walk checkpoint, and the grade row supplies
    # the whole-search totals (None for the administrator). A member's
    # single-root search keeps its established pager.
    multiple = bool(pairs[1:])
    # #8037: a command that touches a registered share names it before any
    # folder operation, so the connector can time the share call. The walk
    # lane carries the same declaration as the one-shot command it replaces.
    prefix = share_command_prefix(roots)
    if ((multiple or limits.legacy_search_max_results is None)
            and (cursor is None or WALK_CURSOR.fullmatch(cursor))):
        seconds = limits.search_session_seconds
        return prefix + pc_walk_command(
            roots=pairs, mode=mode, query=query, owner=owner, device=device, request_ref=request_ref,
            cursor=cursor, page_size=size, cancel=cancel, parser_ready=parser_ready,
            max_results=limits.search_max_results,
            total_scan_cap=limits.search_total_scan_cap,
            session_seconds=seconds,
            content_max_bytes=limits.search_max_content_file_bytes,
        )
    if cursor is not None and WALK_CURSOR.fullmatch(cursor):
        raise ValueError("search page not available at this grade")
    if multiple:
        # Every multi-root page is a walk page, so a remaining multi-root request
        # carries a cursor that cannot name one of these roots.
        raise ValueError("invalid search cursor")
    shares = share_roots_of(roots)
    if cancel:
        # An existing single-root session still uses its original marker.
        return pc_search_cancel_command(
            search_id=cursor, owner_id=search_identity(owner), device_id=search_identity(legacy_device),
        )
    seconds, duration = limits.search_page_seconds, limits.search_session_seconds
    root = pairs[0][1]
    if len(root) == 2 and root[1] == ":":
        root += "/"
    command = pc_search_page_command(
        root=root, query=query, mode=mode,
        owner_id=search_identity(owner), device_id=search_identity(legacy_device),
        cursor=cursor, page_size=size, allow_share=bool(shares),
        page_scan_cap=limits.search_page_scan_cap, total_scan_cap=limits.search_total_scan_cap,
        max_results=limits.search_max_results, max_content_file_bytes=limits.search_max_content_file_bytes,
        page_time_ms=None if seconds is None else seconds * 1000,
        session_time_ms=None if duration is None else duration * 1000,
        parser_ready=parser_ready,
    )
    return prefix + command


def list_pc_page(
    *, payload: dict, root: str, relative: str, limits: PcToolLimits,
    owner: str, device: str, request_ref: str,
) -> str:
    if not valid_list_page(payload, limits):
        raise ValueError("invalid listing page")
    depth = payload.get("depth", 1)
    if depth > 1 and limits.list_max_rows is None:
        return pc_walk_command(
            roots=[("", _pc_files_windows_folder(root, relative))], mode="list",
            owner=owner, device=device, request_ref=request_ref,
            cursor=payload.get("cursor"), depth=depth,
            registered_share_roots=share_roots_of([root]),
        )
    offset = payload.get("offset", 0)
    # #9124: one page of one folder may also say what it asks for, so a helper can do it itself.
    header = list_header(root=root, relative=relative, offset=offset,
                         page_size=PC_FILES_LIST_PAGE_SIZE) if depth == 1 else ""
    return share_command_prefix([root]) + header + _pc_files_command(
        op="list", root=root, relative=relative, depth=depth, offset=offset,
        limits=limits,
    )
