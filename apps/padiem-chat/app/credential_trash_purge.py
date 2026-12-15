"""Retention purge for owner-trashed custom keys (#9911 keys).

Deleting a custom key marks its row for 30 days, following the project
file trash in `app.project_file_purge`. This pass removes one bounded
batch of expired rows: each row is claimed with `purging_at` first, so a
restore racing the purge is refused instead of reviving a row that is
already being deleted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .conversation_purge import DEFAULT_BATCH as _DEFAULT_BATCH
from .conversation_purge import DEFAULT_RETENTION_DAYS
from .byok_credentials import _now_iso

_ORPHAN_ERROR = "no such column: deleted_at"


def _rows(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        return [row for row in result if isinstance(row, dict)]
    if not isinstance(result, dict):
        return []
    rows = result.get("results")
    return list(rows) if isinstance(rows, list) else []


def _cutoff(now: datetime, retention_days: int) -> str:
    deadline = now.astimezone(timezone.utc) - timedelta(days=retention_days)
    return deadline.replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def _has_marker_column(binding: Any) -> bool:
    try:
        await binding.prepare(
            "SELECT 1 FROM chat_custom_provider_credentials "
            "WHERE deleted_at IS NOT NULL LIMIT 1"
        ).all()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: chat_custom_provider_credentials" in str(exc):
            return False
        raise
    return True


async def purge_expired_credentials(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of keys whose trash window has closed."""
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"credentials": 0}
    current = now or datetime.now(timezone.utc)
    if not await _has_marker_column(binding):
        return result
    cutoff = _cutoff(current, retention_days)
    listed = await binding.prepare(
        "SELECT user_id, provider_id, deleted_at FROM chat_custom_provider_credentials "
        "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
        "ORDER BY deleted_at ASC LIMIT ?"
    ).bind(cutoff, batch_size).all()
    rows = [row for row in (_rows(listed)) if isinstance(row, dict)]
    if dry_run:
        result["credentials"] = len(rows)
        return result
    for row in rows:
        claimed_at = _now_iso()
        await binding.prepare(
            "UPDATE chat_custom_provider_credentials SET purging_at=? "
            "WHERE user_id=? AND provider_id=? "
            "AND deleted_at=? AND purging_at IS NULL"
        ).bind(claimed_at, row["user_id"], row["provider_id"], row["deleted_at"]).run()
        claimed = _rows(
            await binding.prepare(
                "SELECT purging_at FROM chat_custom_provider_credentials "
                "WHERE user_id=? AND provider_id=?"
            ).bind(row["user_id"], row["provider_id"]).all()
        )
        if not claimed or not isinstance(claimed[0], dict) or claimed[0].get("purging_at") != claimed_at:
            continue
        await binding.prepare(
            "DELETE FROM chat_custom_provider_credentials "
            "WHERE user_id=? AND provider_id=? AND purging_at=?"
        ).bind(row["user_id"], row["provider_id"], claimed_at).run()
        remaining = _rows(
            await binding.prepare(
                "SELECT 1 AS present FROM chat_custom_provider_credentials "
                "WHERE user_id=? AND provider_id=?"
            ).bind(row["user_id"], row["provider_id"]).all()
        )
        if not remaining:
            result["credentials"] += 1
    return result
