"""A browser that already opened the recent-conversations list (2026-12-02).

The list starts folded and is read from the server only when it is opened. A test that needs
the rows on the first screen starts the page the way a returning person's browser does: the
one remembered flag says "opened". The init script runs before any page script.
"""
from __future__ import annotations

OPEN_HISTORY_INIT = (
    "try { window.localStorage.setItem('padiem.chat.sidebar.historyExpanded', '1'); } catch (e) {}"
)

__all__ = ["OPEN_HISTORY_INIT"]
