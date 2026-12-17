"""Periodic cleanup of orphan chat attachments (#10018 다).

An orphan is a ``chat_attachments`` row that no ``chat_attachment_links`` row
points at and whose upload is older than the grace window (default 7 days):
an upload the user never sent, or one whose conversations all went while it
was still linked elsewhere and was later unlinked. Uploads made before
migration 184 have no row, so this pass never sees them.

Two switches, both read by the daily ``app.expired_purge`` run:

* ``PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE`` — unset (or any other value): off,
  nothing is read or deleted. ``count``: the status line carries how many
  orphans there are and their total bytes; nothing is deleted. ``delete``:
  one bounded batch is deleted.
* ``PADIEM_CHAT_ORPHAN_ATTACHMENT_GRACE_DAYS`` — whole days, default 7. Zero,
  a negative or a non-number falls back to the default, so the window is
  never shorter than one day.

Delete order matches the conversation purge (#10027): claim the row
(``purging_at``, migration 185) under the "still unlinked" predicate, delete
the stored ``body`` and ``meta.json``, then delete the row with the same
predicate. A claimed row refuses new links, and a failed object delete
releases the claim and keeps the row for the next run. The result names only
counts and bytes: never an attachment id, a user id or a storage key.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable

from .chat_attachment_links import attachment_object_keys
from .conversation_purge import (
    _PURGING_STALE_AFTER,
    _changes,
    _cutoff,
    _positive_int,
    _rows,
)

MODE_ENV = "PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE"
GRACE_DAYS_ENV = "PADIEM_CHAT_ORPHAN_ATTACHMENT_GRACE_DAYS"
DEFAULT_GRACE_DAYS = 7  # tier-limit-keep: 1 대표가 정한 고아 첨부 유예 기간(일), 사용 한도 아님
MODES = ("count", "delete")

_UNLINKED = (
    "NOT EXISTS (SELECT 1 FROM chat_attachment_links l WHERE l.attachment_id = a.id)"
)
_MISSING = (
    "no such table: chat_attachments",
    "no such table: chat_attachment_links",
    "no such column: purging_at",
)


def mode_from_env(env: dict[str, str] | None = None) -> str:
    """``count`` or ``delete`` when the switch says so, otherwise ``off``."""

    source = os.environ if env is None else env
    value = str(source.get(MODE_ENV, "") or "").strip().lower()
    return value if value in MODES else "off"


def grace_days_from_env(env: dict[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return _positive_int(source.get(GRACE_DAYS_ENV), DEFAULT_GRACE_DAYS)


def _empty() -> dict[str, int]:
    return {
        "found": 0, "deleted": 0, "failed_keys": 0,
        "found_bytes": 0, "deleted_bytes": 0,  # tier-limit-keep: 3 빈 결과의 용량 합계 0, 한도 아님
    }


async def _ready(binding: Any) -> bool:
    """Migrations 184 and 185 present; an older schema reports zero."""

    try:
        await binding.prepare(
            "SELECT a.purging_at FROM chat_attachments a WHERE " + _UNLINKED + " LIMIT 1"
        ).all()
    except Exception as exc:
        if any(marker in str(exc) for marker in _MISSING):
            return False
        raise
    return True


async def _release(binding: Any, attachment_id: str, marked_at: str) -> None:
    await binding.prepare(
        "UPDATE chat_attachments SET purging_at=NULL WHERE id=? AND purging_at=?"
    ).bind(attachment_id, marked_at).run()


async def purge_orphan_attachments(
    binding: Any,
    *,
    mode: str,
    grace_days: int = DEFAULT_GRACE_DAYS,
    batch_size: int,
    now: datetime | None = None,
    delete_object_keys: Callable[[list[str]], Awaitable[None]] | None = None,
) -> dict[str, int]:
    """Count, or delete one bounded batch of, orphan attachments.

    ``mode`` other than ``count``/``delete`` does nothing. ``delete`` without
    an object deleter also does nothing: a row is never removed while its
    stored objects stay behind.
    """

    from .project_files import original_object_missing

    result = _empty()
    if mode not in MODES:
        return result
    if grace_days < 1:
        raise ValueError("grace_days must be at least one day")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    if mode == "delete" and delete_object_keys is None:
        return result
    if not await _ready(binding):
        return result

    current = now or datetime.now(timezone.utc)
    cutoff = _cutoff(current, grace_days)
    orphan = "a.created_at < ? AND " + _UNLINKED

    if mode == "count":
        row = await binding.prepare(
            "SELECT COUNT(*) AS n, COALESCE(SUM(a.size_bytes), 0) AS bytes "
            "FROM chat_attachments a WHERE " + orphan
        ).bind(cutoff).first()
        result["found"] = int((row or {}).get("n") or 0)
        result["found_bytes"] = int((row or {}).get("bytes") or 0)
        return result

    marked_at = _cutoff(current, 0)
    stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
    unclaimed = "(a.purging_at IS NULL OR a.purging_at < ?)"
    listed = await binding.prepare(
        "SELECT a.id, a.user_id, a.size_bytes FROM chat_attachments a WHERE "
        + orphan + " AND " + unclaimed + " ORDER BY a.created_at ASC LIMIT ?"
    ).bind(cutoff, stale_before, batch_size).run()

    for row in _rows(listed):
        attachment_id = str(row.get("id") or "")
        user_id = str(row.get("user_id") or "")
        if not attachment_id or not user_id:
            continue
        # The claim re-checks "still unlinked" in the same statement, so a
        # link written after the listing keeps the attachment.
        claim = await binding.prepare(
            "UPDATE chat_attachments AS a SET purging_at=? WHERE a.id=? AND a.user_id=? AND "
            + orphan + " AND " + unclaimed
        ).bind(marked_at, attachment_id, user_id, cutoff, stale_before).run()
        if _changes(claim) < 1:
            continue
        try:
            await delete_object_keys(attachment_object_keys(user_id, attachment_id))
        except Exception as exc:
            if not original_object_missing(exc):
                result["failed_keys"] += len(attachment_object_keys(user_id, attachment_id))
                await _release(binding, attachment_id, marked_at)
                continue
        removed = await binding.prepare(
            "DELETE FROM chat_attachments AS a WHERE a.id=? AND a.purging_at=? AND " + _UNLINKED
        ).bind(attachment_id, marked_at).run()
        if _changes(removed) < 1:
            await _release(binding, attachment_id, marked_at)
            continue
        result["deleted"] += 1
        result["deleted_bytes"] += int(row.get("size_bytes") or 0)
    return result


__all__ = [
    "DEFAULT_GRACE_DAYS",
    "GRACE_DAYS_ENV",
    "MODE_ENV",
    "grace_days_from_env",
    "mode_from_env",
    "purge_orphan_attachments",
]
