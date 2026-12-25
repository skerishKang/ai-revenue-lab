"""The one sentence for a connected PC whose helper does not answer.

Only a PC that holds a live direct-path key is spoken about here: its row says so itself
(``mesh_presence_rule.judged_by_helper``). The server knows that this helper stopped asking for
work, not why: the PC may be off, nobody may be signed in to it, or the helper may have stopped.
The three are named together because no record tells them apart. Nothing here decides whether a PC
is connected, and a PC on the old path keeps the words it had.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .mesh_presence_rule import judged_by_helper, mesh_presence_connected

#: ``offline_reason`` of a link whose helper stopped asking; the screen maps it to the same sentence.
REASON_HELPER_AWAY = "helper_away"
HELPER_AWAY_TEXT = "PC가 꺼져 있거나, 로그인하지 않았거나, 연결 프로그램이 멈춰 있어요."


def row_says_helper_away(row: Any, *, device_id: str, now: datetime) -> bool:
    """Whether this presence row is an offline verdict made from the helper's own requests."""
    return (judged_by_helper(row) and row.get("device_id") == device_id
            and not mesh_presence_connected(row, device_id=device_id, now=now))


async def helper_is_away(state: Any, device_id: str) -> bool:
    """The same question for a PC whose row the caller does not hold."""
    from .pc_presence_instant import _load

    row = await _load(state, device_id)
    return row_says_helper_away(row, device_id=device_id, now=datetime.now(timezone.utc))


async def offline_words(
    state: Any, device_id: str, otherwise: str, *, away: str = HELPER_AWAY_TEXT,
) -> str:
    """The words for a PC that was just refused as offline: ``otherwise`` unless its helper is away."""
    return away if await helper_is_away(state, device_id) else otherwise


__all__ = ["HELPER_AWAY_TEXT", "REASON_HELPER_AWAY", "helper_is_away", "offline_words", "row_says_helper_away"]
