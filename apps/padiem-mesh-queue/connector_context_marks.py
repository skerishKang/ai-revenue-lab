"""Owners the presence beat says need their connector context ensured.

The queue runs the presence beat but holds no identity authority, and its process
gets no identity secret. So the beat leaves one mark per owner here. The Chat host
takes the marks through the store RPC it already calls (take_connector_context_owners)
and runs the ensure under its own windows and retry rules.

A mark is an owner identifier and nothing else. Marks live in memory. A restart
loses them, and the next beat marks again, because a restart also clears the window.
"""

from __future__ import annotations

from collections import OrderedDict

#: An owner is marked at most once per window. The window equals the Chat host's
#: retry window, so a failed ensure is asked again on the same cadence.
MARK_WINDOW_SECONDS = 600.0  # tier-limit-keep: 2 an owner is marked once per retry window, so repeat beats do not re-mark
MAX_TRACKED_OWNERS = 10_000  # tier-limit-keep: 2 caps the in-memory owner table
TAKE_LIMIT_MAX = 50  # tier-limit-keep: 3 bounds how many marks one take RPC can return


class ConnectorContextMarks:
    def __init__(self) -> None:
        self._until: dict[str, float] = {}
        self._pending: OrderedDict[str, None] = OrderedDict()

    def mark(self, owner: object, *, now: float) -> bool:
        if not isinstance(owner, str) or not owner:
            return False
        if self._until.get(owner, 0.0) > now:
            return False
        if len(self._until) >= MAX_TRACKED_OWNERS:
            self._until.clear()
            self._pending.clear()
        self._until[owner] = now + MARK_WINDOW_SECONDS
        self._pending[owner] = None
        return True

    def pending_count(self) -> int:
        """How many owners wait to be taken; the store door reports it on its answers (#261202)."""
        return len(self._pending)

    def take_connector_context_owners(self, *, limit: int = 50) -> list[str]:  # tier-limit-keep: 3 default take size, same bound as the receiving side
        if type(limit) is not int or not 1 <= limit <= TAKE_LIMIT_MAX:
            raise ValueError("take limit out of range")
        taken: list[str] = []
        while self._pending and len(taken) < limit:
            owner, _ = self._pending.popitem(last=False)
            taken.append(owner)
        return taken
