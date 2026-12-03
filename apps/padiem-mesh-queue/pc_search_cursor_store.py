"""#106: the search a PC search cursor belongs to, so a later page or a stop needs only the cursor.

The Chat server records each search call under its owner and tool call ref when it is
dispatched, and attaches the next_cursor the PC answers with. Every read and write is scoped
to one owner: another owner's cursor, or one that was never recorded, finds no record.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from app.history import _iso

SEARCH_CURSOR_METHODS = frozenset({"remember_search_call", "attach_search_cursor", "read_search_cursor"})
_OWNER = re.compile(r"[\x21-\x7e]{1,128}")
_REF = re.compile(r"[\x21-\x7e]{1,128}")
_CURSOR = re.compile(r"(?:walk_)?[0-9a-f]{32}")
_QUERY = re.compile(r"[^\x00-\x1f]{1,200}")
_PATH = re.compile(r"[^\x00-\x1f]{0,2048}")
_MODES = frozenset({"name", "content"})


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

    async def attach_search_cursor(self, *, user_id, tool_call_ref, cursor):
        """Name the cursor the PC answered a recorded call with."""
        if not _fits(_OWNER, user_id) or not _fits(_REF, tool_call_ref) or not _fits(_CURSOR, cursor):
            return False
        await self.db.prepare(
            "UPDATE pc_search_cursor SET cursor=? WHERE user_id=? AND tool_call_ref=?"
        ).bind(cursor, user_id, tool_call_ref).run()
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
