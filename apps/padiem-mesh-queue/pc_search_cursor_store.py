"""#106: the search a PC search cursor belongs to, so a later page or a stop needs only the cursor.

The Chat server records each search call under its owner and tool call ref when it is
dispatched, and attaches the next_cursor the PC answers with. A walk answer also names the id of
the whole search (search_id), which is not the next_cursor: a stop is given that id. It is kept as
a second row of the same call, under the call's ref plus a suffix, so the table keeps its shape.
Every read and write is scoped to one owner: another owner's cursor, or one that was never
recorded, finds no record.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.history import _iso

SEARCH_CURSOR_METHODS = frozenset({"remember_search_call", "attach_search_cursor", "read_search_cursor"})
#: Removal calls, kept apart so a queue without them still answers the three above.
SEARCH_CURSOR_CLEANUP_METHODS = frozenset({"forget_search", "forget_stale_searches"})
_OWNER = re.compile(r"[\x21-\x7e]{1,128}")
_REF = re.compile(r"[\x21-\x7e]{1,128}")
_CURSOR = re.compile(r"(?:walk_)?[0-9a-f]{32}")
_QUERY = re.compile(r"[^\x00-\x1f]{1,200}")
_PATH = re.compile(r"[^\x00-\x1f]{0,2048}")
_MODES = frozenset({"name", "content"})
_STORED_AT = re.compile(r"\d{4}-\d{2}-\d{2}T[0-9:.]+Z")
#: The ref of the second row that answers to a search's own id.
_SEARCH_ID_ROW = "#id"


def _fits(pattern, value) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


class PcSearchCursorStore:
    def __init__(self, *, db):
        self.db = db

    async def remember_search_call(self, *, user_id, tool_call_ref, search_query, search_path, search_mode):
        """Record one dispatched search call; the first record of a call is kept."""
        if (not _fits(_OWNER, user_id) or not _fits(_REF, tool_call_ref) or not _fits(_QUERY, search_query)
                or not _fits(_PATH, search_path) or search_mode not in _MODES):
            return False
        await self.db.prepare(
            "INSERT OR IGNORE INTO pc_search_cursor(user_id, tool_call_ref, search_query, search_path, "
            "search_mode, cursor, stored_at) VALUES (?,?,?,?,?,NULL,?)"
        ).bind(user_id, tool_call_ref, search_query, search_path, search_mode,
               _iso(datetime.now(timezone.utc))).run()
        return True

    async def attach_search_cursor(self, *, user_id, tool_call_ref, cursor, search_id=None):
        """Name the cursor the PC answered a recorded call with, and the search's own id when it differs."""
        if not _fits(_OWNER, user_id) or not _fits(_REF, tool_call_ref) or not _fits(_CURSOR, cursor):
            return False
        if search_id is not None and not _fits(_CURSOR, search_id):
            return False
        await self.db.prepare(
            "UPDATE pc_search_cursor SET cursor=? WHERE user_id=? AND tool_call_ref=?"
        ).bind(cursor, user_id, tool_call_ref).run()
        if search_id is not None and search_id != cursor:
            # A copy of the recorded call that answers to the search id; nothing is copied for a call
            # that was never recorded.
            await self.db.prepare(
                "INSERT OR IGNORE INTO pc_search_cursor(user_id, tool_call_ref, search_query, search_path, "
                "search_mode, cursor, stored_at) SELECT user_id, ?, search_query, search_path, search_mode, "
                "?, stored_at FROM pc_search_cursor WHERE user_id=? AND tool_call_ref=?"
            ).bind(tool_call_ref + _SEARCH_ID_ROW, search_id, user_id, tool_call_ref).run()
        return True

    async def forget_search(self, *, user_id, tool_call_ref=None, cursor=None):
        """Drop one owner's rows of a search that is over: the call's own row, and the rows its cursor names."""
        if not _fits(_OWNER, user_id):
            return False
        ref = tool_call_ref if _fits(_REF, tool_call_ref) else None
        named = cursor if _fits(_CURSOR, cursor) else None
        if ref is None and named is None:
            return False
        await self.db.prepare(
            "DELETE FROM pc_search_cursor WHERE user_id=? AND (tool_call_ref=? OR tool_call_ref=? OR cursor=?)"
        ).bind(user_id, ref, None if ref is None else ref + _SEARCH_ID_ROW, named).run()
        return True

    async def forget_stale_searches(self, *, before):
        """Drop every owner's rows stored before this time: searches nobody finished or stopped."""
        if not _fits(_STORED_AT, before):
            return False
        await self.db.prepare("DELETE FROM pc_search_cursor WHERE stored_at<?").bind(before).run()
        return True

    async def read_search_cursor(self, *, user_id, cursor):
        """The recorded search a cursor of this owner belongs to, or None."""
        if not _fits(_OWNER, user_id) or not _fits(_CURSOR, cursor):
            return None
        row = await self.db.prepare(
            "SELECT search_query, search_path, search_mode FROM pc_search_cursor "
            "WHERE user_id=? AND cursor=? ORDER BY stored_at DESC LIMIT 1"
        ).bind(user_id, cursor).first()
        if row is None:
            return None
        return {key: row[key] for key in ("search_query", "search_path", "search_mode")}
