"""Shared argument checks for PC search and listing continuations."""
from __future__ import annotations

import re
from collections.abc import Mapping

from .pc_tool_limits import ADMIN_LIMITS, PcToolLimits


WALK_CURSOR_PATTERN = r"^walk_[0-9a-f]{32}$"
SEARCH_CURSOR_PATTERN = r"^(?:walk_)?[0-9a-f]{32}$"
WALK_CURSOR = re.compile(WALK_CURSOR_PATTERN)
SEARCH_CURSOR = re.compile(SEARCH_CURSOR_PATTERN)
SEARCH_PAGE_ROWS = 50  # tier-limit-keep: 4 receiving-side page rows; cursor carries remaining results


def valid_search_page(arguments: Mapping) -> bool:
    cursor = arguments.get("cursor")
    size = arguments.get("page_size")
    return (
        ("cursor" not in arguments or (
            isinstance(cursor, str) and SEARCH_CURSOR.fullmatch(cursor) is not None))
        and ("page_size" not in arguments or type(size) is int and 1 <= size <= SEARCH_PAGE_ROWS)
        and ("cancel" not in arguments or (
            type(arguments["cancel"]) is bool and (not arguments["cancel"] or cursor is not None)))
    )


def valid_list_page(arguments: Mapping, limits: PcToolLimits = ADMIN_LIMITS) -> bool:
    depth = arguments.get("depth", 1)
    offset = arguments.get("offset", 0)
    cursor = arguments.get("cursor")
    return (
        type(depth) is int and depth >= 1
        and (limits.list_max_depth is None or depth <= limits.list_max_depth)
        and type(offset) is int and offset >= 0
        and (limits.list_max_offset is None or offset <= limits.list_max_offset)
        and (depth == 1 or offset == 0)
        and ("cursor" not in arguments or (
            limits.list_max_rows is None and depth > 1 and isinstance(cursor, str)
            and WALK_CURSOR.fullmatch(cursor) is not None))
    )
