"""#9124 - where a run's waiting PC command stands, for the Claw task card.

The card of a run that is waiting for its PC says "대기 중 · 앞에 N개 · N초째" and, when there is
something measured to go on, "예상 약 N분". The queue answers for the run's own waiting command:
the line in front of it and how long the owner's recent commands took on that PC. This module turns
that into the small block the card reads. Anything the queue cannot say stays ``None``: the estimate
is only ever computed from measured durations, never made up, and a queue that fails or does not
know the call leaves the run exactly as it was. Nothing but counts and seconds crosses.
"""
from __future__ import annotations

from typing import Any, Mapping

from .pc_queue_line import _instant, _seconds, line_fields


def estimate_seconds(answer: Any, dispatch_id: str) -> int | None:
    """How long the work in front is expected to take, from how long earlier commands took.

    Each waiting command in front counts as the typical duration; the one holding the console counts
    as what is left of it. A holder that already ran longer than typical has no measured end, so there
    is no estimate then. Nothing in front, or nothing measured, is no estimate.
    """
    if not isinstance(answer, Mapping):
        return None
    typical = answer.get("typical_seconds")
    if type(typical) is not int or typical <= 0:
        return None
    line = [entry for entry in answer.get("line") or [] if isinstance(entry, Mapping)]
    index = next((i for i, entry in enumerate(line) if entry.get("dispatch_id") == dispatch_id), None)
    if not index:
        return None
    as_of = _instant(answer.get("as_of"))
    total = 0
    for entry in line[:index]:
        if entry.get("state") != "running":
            total += typical
            continue
        elapsed = _seconds(as_of, _instant(entry.get("started_at")))
        if elapsed is None or elapsed >= typical:
            return None
        total += typical - elapsed
    return total


def queue_block(answer: Any) -> dict | None:
    """The card's block for one run's waiting command, or None when it is not waiting in the line."""
    if not isinstance(answer, Mapping):
        return None
    dispatch_id = answer.get("dispatch_id")
    if not isinstance(dispatch_id, str) or not dispatch_id:
        return None
    line = answer.get("line")
    mine = next((entry for entry in line if isinstance(entry, Mapping)
                 and entry.get("dispatch_id") == dispatch_id), None) if isinstance(line, list) else None
    if mine is None or mine.get("state") != "queued":
        return None
    fields = line_fields(answer, dispatch_id, status="queued")
    return {
        "state": "queued",
        "ahead": fields["queue_position"],
        "waited_seconds": fields["queued_seconds"],
        "estimate_seconds": estimate_seconds(answer, dispatch_id),
    }


async def run_queue_block(history: Any, *, user_id: str, run_id: str) -> dict | None:
    reader = getattr(history, "oracle_mesh_run_line", None)
    if not callable(reader):
        return None
    try:
        return queue_block(await reader(user_id=user_id, run_id=run_id))
    except Exception:
        return None
