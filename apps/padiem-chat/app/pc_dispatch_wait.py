"""#25 — the wait block a PC tool answer carries.

`status` and `answer` stay exactly what they were; this adds machine-readable
fields so an agent can tell "still queued" from "expired, safe to resend".

Queue position, queue size and ETA are queue facts. Chat's database is not
touched for them: a caller passes whatever the queue returned, and anything the
queue cannot answer stays ``None`` (design rule 3).
"""
from __future__ import annotations

from datetime import datetime, timezone
from collections.abc import Mapping
from typing import Any

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS as _PC_MEMBER_LIMITS

WAIT_STATES = ("queued", "running", "expired")
WAIT_REASONS = ("pc_busy", "pc_offline", "approval_pending", "turn_budget")

#: The termination of a row that a Chat turn staged and that nobody claimed before the turn ended.
SKIPPED_TURN_ENDED = "skipped_turn_ended"
SKIPPED_TURN_ENDED_ANSWER = "PC가 늦게 켜져서 이 작업은 하지 않았어요"

#: One Chat turn's wait ceiling for a member; a verified admin row is None (no ceiling).
ASK_USER_WAIT_SECONDS = _PC_MEMBER_LIMITS.ask_user_wait_seconds


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def turn_ended(dispatch: Mapping[str, Any]) -> bool:
    """The queue settled this row unstarted because the turn that asked for it was over."""
    return dispatch.get("state") == "failed" and dispatch.get("termination") == SKIPPED_TURN_ENDED


def dispatch_expired(dispatch: dict[str, Any], *, now: datetime | None = None) -> bool:
    """A row that was never handed to a PC: its turn ended first, or a pending row ran past expiry.

    The row is read only; expiry is a read-time judgment, never a write.
    """
    if turn_ended(dispatch):
        return True
    if dispatch.get("state") != "pending":
        return False
    expires = _parse_time(dispatch.get("expires_at"))
    if expires is None:
        return False
    return (now or datetime.now(timezone.utc)) >= expires


def expires_in_seconds(dispatch: dict[str, Any], *, now: datetime | None = None) -> int | None:
    expires = _parse_time(dispatch.get("expires_at"))
    if expires is None:
        return None
    remaining = (expires - (now or datetime.now(timezone.utc))).total_seconds()
    return max(0, int(remaining))


def pc_wait_block(
    dispatch: dict[str, Any],
    *,
    queue: dict[str, Any] | None = None,
    now: datetime | None = None,
    ask_user_after: float | None = ASK_USER_WAIT_SECONDS,
) -> dict[str, Any]:
    """The ``wait`` block for one dispatched PC job.

    ``queue`` is what the mesh-queue answered for this owner/device: at most
    ``position``, ``queue_size`` and ``eta_seconds``. A missing or malformed
    answer leaves that field ``None`` — never a guess.
    """
    state = str(dispatch.get("state") or "")
    expired = dispatch_expired(dispatch, now=now)
    if expired:
        wait_state = "expired"
    elif state == "pending" and dispatch.get("claimed") is True:
        wait_state = "running"
    elif state == "pending":
        wait_state = "queued"
    elif state in {"done", "failed", "received", "store_failed"}:
        wait_state = "running"
    else:
        wait_state = "queued"

    position = queue_size = eta = None
    if isinstance(queue, dict) and wait_state == "queued":
        position = queue.get("position") if type(queue.get("position")) is int else None
        queue_size = queue.get("queue_size") if type(queue.get("queue_size")) is int else None
        eta = queue.get("eta_seconds") if type(queue.get("eta_seconds")) is int else None
    reason = dispatch.get("wait_reason")
    if reason not in WAIT_REASONS:
        reason = None
    ask_user = bool(
        wait_state == "queued" and ask_user_after is not None
        and isinstance(eta, int) and eta > ask_user_after
    )
    return {
        **({"code": SKIPPED_TURN_ENDED} if turn_ended(dispatch) else {}),
        "state": wait_state,
        "position": position,
        "queue_size": queue_size,
        "eta_seconds": eta,
        "expires_in_seconds": expires_in_seconds(dispatch, now=now),
        "reason": reason,
        "ask_user": ask_user,
    }
