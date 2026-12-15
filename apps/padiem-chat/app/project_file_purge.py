"""Retention purge for owner-trashed project files (#9911).

Deleting a project file marks its row for 30 days, following the conversation
retention in `app.conversation_purge`. This pass removes one bounded batch of
expired rows and, for binary/image rows, their stored originals. The row
is claimed (`purging_at`) before its original is deleted, so a restore
racing the delete is refused; a claim left by an interrupted run is
reclaimed once it goes stale. A failed object delete (other than an
already-absent answer) releases the claim, is counted in `failed_keys`,
and the next round retries the row. The row statements carry the same
marker predicate, so a file restored after the read is not deleted.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from .conversation_purge import DEFAULT_BATCH as _DEFAULT_BATCH
from .conversation_purge import DEFAULT_RETENTION_DAYS, retention_days_from_env
from .project_files import original_object_missing, project_file_trash_expired

_ORIGINAL_MEDIA = frozenset({
    "extracted/pdf", "extracted/docx", "extracted/hwpx",
    "image/png", "image/jpeg", "image/webp",
})
_ORPHAN_ERROR = "no such column: deleted_at"
_PURGING_STALE_AFTER = timedelta(hours=1)  # tier-limit-keep: 1 삭제 중 표시가 1시간 넘게 남으면 다음 회차가 다시 시도한다(시간)


def _rows(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    rows = result.get("results")
    return list(rows) if isinstance(rows, list) else []


def _changes(result: Any) -> int:
    if not isinstance(result, dict):
        return 0
    changes = (result.get("meta") or {}).get("changes")
    return int(changes) if changes is not None else 0


def _cutoff(now: datetime, retention_days: int) -> str:
    deadline = now.astimezone(timezone.utc) - timedelta(days=retention_days)
    return deadline.replace(microsecond=0).isoformat().replace("+00:00", "Z")


async def _has_marker_column(binding: Any) -> bool:
    try:
        await binding.prepare(
            "SELECT 1 FROM project_files WHERE deleted_at IS NOT NULL LIMIT 1"
        ).all()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: project_files" in str(exc):
            return False
        raise
    return True


async def purge_expired_project_files(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
    delete_object_keys: Callable[[list[str]], Awaitable[None]] | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of files whose trash window has closed."""
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"project_files": 0, "r2_keys": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    if not await _has_marker_column(binding):
        return result
    cutoff = _cutoff(current, retention_days)
    listed = await binding.prepare(
        "SELECT id, user_id, project_id, media_type, deleted_at FROM project_files "
        "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
        "ORDER BY deleted_at ASC LIMIT ?"
    ).bind(cutoff, batch_size).run()
    for row in _rows(listed):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        if dry_run:
            result["project_files"] += 1
            if str(row.get("media_type") or "") in _ORIGINAL_MEDIA:
                result["r2_keys"] += 1
            continue
        needs_original = (
            delete_object_keys is not None
            and str(row.get("media_type") or "") in _ORIGINAL_MEDIA
        )
        if needs_original:
            # Claim the row before its original goes, reclaiming a claim
            # left by an interrupted run. A fresh claim by another attempt
            # (or a restore after the read) skips this row for this round.
            marked_at = _cutoff(current, 0)
            stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
            claim = await binding.prepare(
                "UPDATE project_files SET purging_at=? WHERE id=? AND user_id=? AND project_id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(
                marked_at, row.get("id"), row.get("user_id"),
                row.get("project_id"), cutoff, stale_before,
            ).run()
            if _changes(claim) < 1:
                continue
            key = "projects/%s/%s/originals/%s" % (
                row.get("user_id"), row.get("project_id"), row.get("id"))
            try:
                await delete_object_keys([key])
            except Exception as exc:
                if not original_object_missing(exc):
                    # Release the claim; the row stays queued for the next round.
                    await binding.prepare(
                        "UPDATE project_files SET purging_at=NULL WHERE id=? AND user_id=? "
                        "AND project_id=? AND purging_at=?"
                    ).bind(
                        row.get("id"), row.get("user_id"),
                        row.get("project_id"), marked_at,
                    ).run()
                    result["failed_keys"] += 1
                    continue
        outcome = await binding.prepare(
            "DELETE FROM project_files WHERE id=? AND user_id=? AND project_id=? "
            "AND deleted_at IS NOT NULL AND deleted_at < ?"
        ).bind(row.get("id"), row.get("user_id"), row.get("project_id"), cutoff).run()
        if _changes(outcome) < 1:
            continue
        result["project_files"] += 1
        if needs_original:
            result["r2_keys"] += 1
    return result


__all__ = ["purge_expired_project_files", "retention_days_from_env"]
