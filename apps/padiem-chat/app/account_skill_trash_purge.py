"""Retention purge for trashed account skills (#9911, migration 182).

Mirrors the project-file, approved-memory and meeting purges: one bounded
batch of expired trashed rows, each claimed (`purging_at`, stale claims
reclaimed after one hour) before anything is deleted. A failed delete releases
the claim, is counted in `failed_keys`, and the next round retries the row.

An expired trashed skill is removed in usage -> proposals -> versions -> skill
order, because production D1 does not enforce ON DELETE CASCADE.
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


async def _release_claim(binding: Any, row: dict[str, Any], marked_at: str) -> None:
    try:
        await binding.prepare(
            "UPDATE claw_account_skills SET purging_at=NULL WHERE id=? AND user_id=? "
            "AND purging_at=?"
        ).bind(row.get("id"), row.get("user_id"), marked_at).run()
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="account_skill_trash_purge",
            stage="release_claim", exc=exc)


async def purge_expired_account_skills(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of account skills past their trash window."""
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"skills": 0, "versions": 0, "usage": 0, "proposals": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    cutoff = _cutoff(current, retention_days)
    marked_at = _cutoff(current, 0)
    stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
    try:
        listed = await binding.prepare(
            "SELECT id, user_id, deleted_at, purging_at "
            "FROM claw_account_skills "
            "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
            "ORDER BY deleted_at ASC LIMIT ?"
        ).bind(cutoff, batch_size).run()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: claw_account_skills" in str(exc):
            return result
        raise
    for row in _rows(listed):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        skill_id = str(row.get("id") or "")
        user_id = str(row.get("user_id") or "")
        if dry_run:
            result["skills"] += 1
            continue
        try:
            claim = await binding.prepare(
                "UPDATE claw_account_skills SET purging_at=? WHERE id=? AND user_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(marked_at, skill_id, user_id, cutoff, stale_before).run()
            if _changes(claim) < 1:
                continue
            # Required order: usage -> proposals -> versions -> skill.
            usage_outcome = await binding.prepare(
                "DELETE FROM claw_account_skill_usage WHERE user_id=? AND skill_id=?"
            ).bind(user_id, skill_id).run()
            proposals_outcome = await binding.prepare(
                "DELETE FROM claw_account_skill_proposals WHERE user_id=? AND skill_id=?"
            ).bind(user_id, skill_id).run()
            versions_outcome = await binding.prepare(
                "DELETE FROM claw_account_skill_versions WHERE user_id=? AND skill_id=?"
            ).bind(user_id, skill_id).run()
            outcome = await binding.prepare(
                "DELETE FROM claw_account_skills WHERE id=? AND user_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? AND purging_at=?"
            ).bind(skill_id, user_id, cutoff, marked_at).run()
        except Exception:
            result["failed_keys"] += 1
            await _release_claim(binding, row, marked_at)
            continue
        result["usage"] += _changes(usage_outcome)
        result["proposals"] += _changes(proposals_outcome)
        result["versions"] += _changes(versions_outcome)
        if _changes(outcome) >= 1:
            result["skills"] += 1
        else:
            await _release_claim(binding, row, marked_at)
    return result
