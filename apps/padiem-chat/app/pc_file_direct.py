"""Chat's half of the file lane's direct path (#9124): the header a staged read may carry.

Only the part of the file lane that builds its command asks this module for a header. It answers
an empty text unless MESH_QUEUE_PC_HELPER_FILES=on in the Chat host AND the operation is one the
header can say (see padiem_ai_core.pc_file_op_wire: listings, name searches and text ranges on a
local approved drive). An empty text means the command is exactly the command it always was; that
is the only thing a switch that is off or a share gets.

A search page goes back to the lane its cursor came from: the first page may carry a header, and a
later one only when its cursor is one a helper gave out for this very search.

The header decides nothing. Who may read what is decided before the command exists (owner scope,
the account's own active link, its approved folders); whether a helper runs it is the queue's
decision when the row is staged. A header on a command nobody hands to a helper is a comment.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any, Iterable, Mapping

from padiem_ai_core.pc_file_op_wire import (
    OP_FIND_NAMES, OP_LIST, OP_LIST_DEEP, OP_LIST_NAMED, OP_READ_CHUNK, OP_READ_DOCUMENT, OP_READ_LINES, OP_SEARCH_CONTENT, OP_SEARCH_PAGE,
    OP_WALK, OP_WALK_CONTENT,
    SWITCH_ENV, checked_file_op, file_op_header,
)
from padiem_ai_core.pc_tool_limits import PcToolLimits


def files_switch_on(env: Mapping[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    return str(values.get(SWITCH_ENV, "") or "").strip().lower() == "on"


def _header(operation: dict[str, Any]) -> str:
    if not files_switch_on():
        return ""
    checked = checked_file_op(operation)
    return file_op_header(checked) if checked is not None else ""


def list_header(*, root: Any, relative: Any, offset: Any, page_size: Any) -> str:
    """The header of one folder page, or an empty text."""
    return _header({"v": 1, "op": OP_LIST, "root": root, "relative": relative,
                    "offset": offset, "page_size": page_size})


def read_chunk_header(*, root: Any, relative: Any, offset: Any, length: Any) -> str:
    """The header of one text byte range, or an empty text."""
    return _header({"v": 1, "op": OP_READ_CHUNK, "root": root, "relative": relative,
                    "offset": offset, "length": length})


def list_named_header(*, root: Any, relative: Any, offset: Any, page_size: Any, term: Any) -> str:
    """The header of one page of a folder's entries whose name holds ``term``, or an empty text."""
    return _header({"v": 1, "op": OP_LIST_NAMED, "root": root, "relative": relative,
                    "offset": offset, "page_size": page_size, "term": term})


def list_deep_header(*, root: Any, relative: Any, depth: Any, max_rows: Any) -> str:
    """The header of one bounded listing a few folders deep, or an empty text."""
    return _header({"v": 1, "op": OP_LIST_DEEP, "root": root, "relative": relative,
                    "depth": depth, "max_rows": max_rows})


def read_lines_header(*, root: Any, relative: Any, start_line: Any, line_count: Any) -> str:
    """The header of one range of whole text lines, or an empty text."""
    return _header({"v": 1, "op": OP_READ_LINES, "root": root, "relative": relative,
                    "start_line": start_line, "line_count": line_count})


def read_document_header(*, root: Any, relative: Any, max_bytes: Any, select: dict[str, Any]) -> str:
    """The header of one part of a PDF, Excel, Word or HWPX file, or an empty text.

    The helper only fetches the file; ``pc_document_result`` reads the part with the server's parser.
    """
    return _header({"v": 1, "op": OP_READ_DOCUMENT, "root": root, "relative": relative,
                    "max_bytes": max_bytes, "select": select})


def _approved_part(path: str, approved: Iterable[Any]) -> tuple[str, str] | None:
    """(approved folder, path below it) of a folder the server already resolved, or None."""
    best: tuple[str, str] | None = None
    for entry in approved:
        root = entry.get("path") if isinstance(entry, Mapping) else None
        if not isinstance(root, str) or not root:
            continue
        base = root.rstrip("/")
        if path in (root, base):
            return root, ""
        if path.startswith(base + "/") and (best is None or len(root) > len(best[0])):  # tier-limit-keep: 1 security: 가장 가까운 승인 폴더 고르기
            best = root, path[len(base) + 1:]
    return best


def _binding(*parts: Any) -> str:
    text = json.dumps(parts, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _ms(seconds: int | None) -> int | None:
    return None if seconds is None else seconds * 1000


def _content_bound(mode: str, limits: PcToolLimits | None) -> dict[str, int | None]:
    """How large a file a search inside files looks into; nothing for any other search."""
    return {"content_max_bytes": limits.search_max_content_file_bytes} if mode == "content" else {}


def find_header(*, roots: Iterable[Any], folder: str | None, term: str) -> str:
    """The header of the file panel's search by name, or an empty text.

    Without a folder it is the first look at the approved folders themselves, else everything below that one.
    """
    if not files_switch_on():
        return ""
    approved = list(roots)
    parts = [_approved_part(path, approved) for path in (
        [str(entry["path"]) for entry in approved] if folder is None else [folder])]
    if None in parts:
        return ""
    return _header({"v": 1, "op": OP_FIND_NAMES, "term": term, "deep": folder is not None,
                    "roots": [{"root": root, "relative": relative} for root, relative in parts]})


def walk_header(*, roots: Iterable[tuple[str, str]], approved: Iterable[Any], mode: str, query: str,
                depth: int, page_size: int, cursor: str | None, cancel: bool, owner: str, device: str,
                slice_ms: int, limits: PcToolLimits | None) -> str:
    """The header of one page of a deep listing or a search below folders, or an empty text."""
    if not files_switch_on():
        return ""
    approved = list(approved)
    folders = []
    for label, path in roots:
        part = _approved_part(path, approved)
        if part is None:
            return ""
        folders.append({"label": label, "root": part[0], "relative": part[1]})
    operation = OP_WALK_CONTENT if mode == "content" else OP_WALK
    return _header({
        "v": 1, "op": operation, "roots": folders, **_content_bound(mode, limits), "mode": mode, "query": query, "depth": depth,
        "page_size": page_size, "cursor": cursor, "cancel": cancel,
        "binding": _binding(operation, owner, device, folders, mode, query, depth), "slice_ms": slice_ms,
        "max_results": None if limits is None else limits.search_max_results,
        "total_scan_cap": None if limits is None else limits.search_total_scan_cap,
        "session_ms": None if limits is None else _ms(limits.search_session_seconds)})


def search_page_header(*, path: str, approved: Iterable[Any], mode: str, query: str, page_size: int,
                       cursor: str | None, cancel: bool, owner: str, device: str,
                       limits: PcToolLimits) -> str:
    """The header of one page of a search below one folder, or an empty text."""
    part = _approved_part(path, approved) if files_switch_on() else None
    if part is None:
        return ""
    operation = OP_SEARCH_CONTENT if mode == "content" else OP_SEARCH_PAGE
    return _header({
        "v": 1, "op": operation, **_content_bound(mode, limits), "root": part[0], "relative": part[1], "query": query,
        "page_size": page_size, "cursor": cursor, "cancel": cancel,
        "binding": _binding(operation, owner, device, part, query),
        "page_scan_cap": limits.search_page_scan_cap, "total_scan_cap": limits.search_total_scan_cap,
        "max_results": limits.search_max_results, "page_ms": _ms(limits.search_page_seconds),
        "session_ms": _ms(limits.search_session_seconds)})
