"""Retention purge for trashed meeting records (#9911, migration 181).

Mirrors the project-file and approved-memory purge: one bounded batch of
expired trashed rows, each claimed (`purging_at`, stale claims reclaimed after
one hour) before anything is deleted. A failed delete releases the claim, is
counted in `failed_keys`, and the next round retries the row.

An expired trashed meeting is removed in actions -> artifacts -> meetings
order. Artifact references are metadata only; Google Drive files belong to the
user's Drive and are never deleted here.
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


async def _release_action_claim(binding: Any, row: dict[str, Any], marked_at: str) -> None:
    try:
        await binding.prepare(
            "UPDATE claw_meeting_actions SET purging_at=NULL WHERE action_ref=? "
            "AND user_id=? AND workspace_id=? AND purging_at=?"
        ).bind(row.get("action_ref"), row.get("user_id"), row.get("workspace_id"),
               marked_at).run()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="meeting_trash_purge", stage="release_action_claim", exc=exc)


async def _release_meeting_claim(binding: Any, row: dict[str, Any], marked_at: str) -> None:
    try:
        await binding.prepare(
            "UPDATE claw_meetings SET purging_at=NULL WHERE meeting_ref=? "
            "AND user_id=? AND workspace_id=? AND purging_at=?"
        ).bind(row.get("meeting_ref"), row.get("user_id"), row.get("workspace_id"),
               marked_at).run()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="meeting_trash_purge", stage="release_meeting_claim", exc=exc)


async def purge_expired_meetings(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of meeting rows past their trash window."""
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"meetings": 0, "actions": 0, "artifacts": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    cutoff = _cutoff(current, retention_days)
    marked_at = _cutoff(current, 0)
    stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)

    # Individually trashed actions expire on their own even while the parent
    # meeting is still live. A parent-trash purge below also removes the
    # remaining actions of that meeting in the required order.
    try:
        listed_actions = await binding.prepare(
            "SELECT action_ref, user_id, workspace_id, deleted_at, purging_at "
            "FROM claw_meeting_actions "
            "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
            "ORDER BY deleted_at ASC LIMIT ?"
        ).bind(cutoff, batch_size).run()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: claw_meeting_actions" in str(exc):
            listed_actions = None
        else:
            raise
    for row in _rows(listed_actions):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        if dry_run:
            result["actions"] += 1
            continue
        try:
            claim = await binding.prepare(
                "UPDATE claw_meeting_actions SET purging_at=? WHERE action_ref=? "
                "AND user_id=? AND workspace_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(marked_at, row.get("action_ref"), row.get("user_id"),
                   row.get("workspace_id"), cutoff, stale_before).run()
            if _changes(claim) < 1:
                continue
            outcome = await binding.prepare(
                "DELETE FROM claw_meeting_actions WHERE action_ref=? AND user_id=? "
                "AND workspace_id=? AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND purging_at=?"
            ).bind(row.get("action_ref"), row.get("user_id"), row.get("workspace_id"),
                   cutoff, marked_at).run()
        except Exception:
            result["failed_keys"] += 1
            await _release_action_claim(binding, row, marked_at)
            continue
        if _changes(outcome) >= 1:
            result["actions"] += 1
        else:
            await _release_action_claim(binding, row, marked_at)

    try:
        listed = await binding.prepare(
            "SELECT meeting_ref, user_id, workspace_id, deleted_at, purging_at "
            "FROM claw_meetings "
            "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
            "ORDER BY deleted_at ASC LIMIT ?"
        ).bind(cutoff, batch_size).run()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: claw_meetings" in str(exc):
            return result
        raise
    for row in _rows(listed):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        if dry_run:
            result["meetings"] += 1
            continue
        try:
            claim = await binding.prepare(
                "UPDATE claw_meetings SET purging_at=? WHERE meeting_ref=? "
                "AND user_id=? AND workspace_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(marked_at, row.get("meeting_ref"), row.get("user_id"),
                   row.get("workspace_id"), cutoff, stale_before).run()
            if _changes(claim) < 1:
                continue
            # Required order: actions -> artifacts -> meetings.
            actions_outcome = await binding.prepare(
                "DELETE FROM claw_meeting_actions WHERE meeting_ref=? AND user_id=? "
                "AND workspace_id=?"
            ).bind(row.get("meeting_ref"), row.get("user_id"),
                   row.get("workspace_id")).run()
            artifacts_outcome = await binding.prepare(
                "DELETE FROM claw_meeting_artifacts WHERE meeting_ref=? AND user_id=? "
                "AND workspace_id=?"
            ).bind(row.get("meeting_ref"), row.get("user_id"),
                   row.get("workspace_id")).run()
            meeting_outcome = await binding.prepare(
                "DELETE FROM claw_meetings WHERE meeting_ref=? AND user_id=? "
                "AND workspace_id=? AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND purging_at=?"
            ).bind(row.get("meeting_ref"), row.get("user_id"), row.get("workspace_id"),
                   cutoff, marked_at).run()
        except Exception:
            result["failed_keys"] += 1
            await _release_meeting_claim(binding, row, marked_at)
            continue
        result["actions"] += _changes(actions_outcome)
        result["artifacts"] += _changes(artifacts_outcome)
        if _changes(meeting_outcome) >= 1:
            result["meetings"] += 1
        else:
            await _release_meeting_claim(binding, row, marked_at)
    return result
