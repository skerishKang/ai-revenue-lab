"""Retention purge for trashed approved memories (#9911, migration 174).

Mirrors the project-file purge: one bounded batch of expired trashed rows,
each claimed (`purging_at`, stale claims reclaimed) before its row is
deleted. A failed delete releases the claim, is counted in `failed_keys`,
and the next round retries the row.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from .conversation_purge import DEFAULT_BATCH as _DEFAULT_BATCH
from .conversation_purge import DEFAULT_RETENTION_DAYS
from .project_files import project_file_trash_expired
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

# tier-limit-keep: 1 삭제 중 표시가 1시간 넘게 남으면 다음 회차가 다시 시도한다(시간)
_PURGING_STALE_AFTER = timedelta(hours=1)
_ORPHAN_ERROR = "no such column: deleted_at"


def _cutoff(now: datetime, retention_days: int) -> str:
    deadline = now.astimezone(timezone.utc) - timedelta(days=retention_days)
    return deadline.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _rows(result: Any) -> list[dict[str, Any]]:
    rows = getattr(result, "results", None)
    if rows is None and isinstance(result, dict):
        rows = result.get("results")
    if rows is None:
        return []
    out = []
    for row in rows:
        try:
            out.append(dict(row))
        except (TypeError, ValueError):
            continue
    return out


def _changes(outcome: Any) -> int:
    meta = outcome.get("meta") if isinstance(outcome, dict) else getattr(outcome, "meta", None)
    if isinstance(meta, dict):
        try:
            return int(meta.get("changes") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


async def purge_expired_approved_memories(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of approved memories past their trash window."""
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"memories": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    try:
        listed = await binding.prepare(
            "SELECT id, user_id, workspace_id, deleted_at, purging_at "
            "FROM claw_approved_memory "
            "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
            "ORDER BY deleted_at ASC LIMIT ?"
        ).bind(_cutoff(current, retention_days), batch_size).run()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: claw_approved_memory" in str(exc):
            return result
        raise
    cutoff = _cutoff(current, retention_days)
    for row in _rows(listed):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        memory_id = str(row.get("id") or "")
        user_id = str(row.get("user_id") or "")
        workspace_id = str(row.get("workspace_id") or "")
        if dry_run:
            result["memories"] += 1
            continue
        marked_at = _cutoff(current, 0)
        stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
        try:
            claim = await binding.prepare(
                "UPDATE claw_approved_memory SET purging_at=? WHERE id=? AND user_id=? AND workspace_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(marked_at, memory_id, user_id, workspace_id, cutoff, stale_before).run()
            if _changes(claim) < 1:
                continue
            outcome = await binding.prepare(
                "DELETE FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? AND purging_at=?"
            ).bind(memory_id, user_id, workspace_id, cutoff, marked_at).run()
        except Exception:
            result["failed_keys"] += 1
            try:
                await binding.prepare(
                    "UPDATE claw_approved_memory SET purging_at=NULL WHERE id=? AND user_id=? "
                    "AND workspace_id=? AND purging_at=?"
                ).bind(memory_id, user_id, workspace_id, marked_at).run()
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="approved_memory_purge",
                    stage="purge_expired_approved_memories", exc=exc)
            continue
        if _changes(outcome) >= 1:
            result["memories"] += 1
        else:
            await binding.prepare(
                "UPDATE claw_approved_memory SET purging_at=NULL WHERE id=? AND user_id=? "
                "AND workspace_id=? AND purging_at=?"
            ).bind(memory_id, user_id, workspace_id, marked_at).run()
    return result
