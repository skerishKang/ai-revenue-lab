"""Pick the PC page command using the server-verified caller's limits."""
from __future__ import annotations

from padiem_ai_core.pc_tool_limits import PcToolLimits
from padiem_ai_core.pc_walk_arguments import SEARCH_PAGE_ROWS, WALK_CURSOR, valid_list_page, valid_search_page

from .claw_pc_search_command import pc_search_command, pc_search_roots
from .claw_pc_search_pager import pc_search_cancel_command, pc_search_page_command, search_identity
from .claw_pc_walk import pc_walk_command
from .oracle_mesh_pc_read import _pc_files_command, _pc_files_windows_folder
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
    if limits.legacy_search_max_results is None and (cursor is None or WALK_CURSOR.fullmatch(cursor)):
        return pc_walk_command(
            roots=pairs, mode=mode, query=query, owner=owner, device=device, request_ref=request_ref,
            cursor=cursor, page_size=size, cancel=cancel, parser_ready=parser_ready,
        )
    if cursor is not None and WALK_CURSOR.fullmatch(cursor):
        raise ValueError("search page not available at this grade")
    shares = share_roots_of(roots)
    if len(pairs) == 1:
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
    elif cursor is None:
        command = pc_search_command(
            roots=roots, query=query, mode=mode, limit=limits.legacy_search_max_results,
            time_limit_seconds=limits.legacy_search_seconds,
            office_file_limit=limits.legacy_search_max_office_files,
            registered_share_roots=shares, parser_ready=parser_ready,
            content_file_bytes=limits.search_max_content_file_bytes,
        )
    else:
        raise ValueError("invalid search cursor")
    return share_command_prefix(roots) + command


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
    return share_command_prefix([root]) + _pc_files_command(
        op="list", root=root, relative=relative, depth=depth, offset=payload.get("offset", 0),
        limits=limits,
    )
