"""A "being deleted" marker that outlived the request that wrote it (#10034, 12th batch).

A permanent delete writes `purging_at` on the trashed row, deletes, and writes the marker
away again when the delete fails. When writing the marker away fails too, the row keeps a
marker no request owns: restore and a second permanent delete both answer "being deleted"
until the retention purge reclaims the row after its retention window.

The retention purge already treats a marker older than its reclaim window as abandoned
(`conversation_purge._PURGING_STALE_AFTER`, reused by every trash purge). These helpers apply
the same window on the request paths, so the next restore or permanent delete can release a
leftover marker instead of being refused. A marker younger than the window is never touched:
it may belong to a delete that is still running. A failed release is logged and the request
keeps its old answer.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from .conversation_purge import _PURGING_STALE_AFTER
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def purging_marker_is_stale(marker: Any, *, now: datetime | None = None) -> bool:
    """Whether a marker is older than the retention purge's reclaim window.

    A value that is not a readable time is never stale: it stays as it is.
    """
    if isinstance(marker, datetime):
        marked = marker
    elif isinstance(marker, str) and marker:
        try:
            marked = datetime.fromisoformat(marker.replace("Z", "+00:00"))
        except ValueError:
            return False
    else:
        return False
    if marked.tzinfo is None:
        marked = marked.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return marked < current - _PURGING_STALE_AFTER


async def unmark_after_failure(unmark: Any, *args: Any, event: str, stage: str, **kwargs: Any) -> None:
    """Release the marker this request wrote; a failure is logged, never raised."""
    if not callable(unmark):
        return
    try:
        await unmark(*args, **kwargs)
    except Exception as exc:
        log_swallowed_failure(_LOG, event=event, stage=stage, exc=exc)


async def release_stale_marker(
    marker: Any, unmark: Any, *args: Any, event: str, stage: str,
    now: datetime | None = None, **kwargs: Any,
) -> bool:
    """True when no live marker stands: none was set, or a stale one was released.

    A fresh marker, a marker that cannot be released here, and a failed release all
    answer False so the caller keeps its "being deleted" answer.
    """
    if not marker:
        return True
    if not callable(unmark) or not purging_marker_is_stale(marker, now=now):
        return False
    try:
        released = await unmark(*args, **kwargs)
    except Exception as exc:
        log_swallowed_failure(_LOG, event=event, stage=stage, exc=exc)
        return False
    return bool(released)
