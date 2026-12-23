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

from .chat_attachment_links import (
    attachment_row_delete_statements,
    link_delete_statement,
    released_attachments,
    released_object_keys,
)
from .conversation_purge import DEFAULT_BATCH as _DEFAULT_BATCH
from .conversation_purge import DEFAULT_RETENTION_DAYS, full_context_keys_for_rows, retention_days_from_env
from .project_files import original_object_missing, project_file_trash_expired
from .purged_conversation_text import leftover_text_statements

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


async def purge_expired_trashed_projects(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = _DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
    delete_object_keys: Callable[[list[str]], Awaitable[None]] | None = None,
) -> dict[str, int]:
    """Remove one bounded batch of projects whose trash window has closed.

    #9911: the project row is claimed (`purging_at`, stale claims reclaimed)
    before anything inside it goes, mirroring the file purge. Each file
    original is deleted before its row follows; a failed object delete
    releases the claim, counts in `failed_keys`, and the next round retries
    the whole project. Conversations and their messages go with the project
    row when it is finally deleted.
    """
    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"projects": 0, "conversations": 0, "project_files": 0, "r2_keys": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    try:
        listed = await binding.prepare(
            "SELECT id, user_id, deleted_at, purging_at FROM projects "
            "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
            "ORDER BY deleted_at ASC LIMIT ?"
        ).bind(_cutoff(current, retention_days), batch_size).run()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: projects" in str(exc):
            return result
        raise
    cutoff = _cutoff(current, retention_days)
    for row in _rows(listed):
        deleted_at = str(row.get("deleted_at") or "")
        if not deleted_at or not project_file_trash_expired(deleted_at, now=current):
            continue
        project_id = str(row.get("id") or "")
        user_id = str(row.get("user_id") or "")
        if dry_run:
            result["projects"] += 1
            continue
        marked_at = _cutoff(current, 0)
        stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
        claim = await binding.prepare(
            "UPDATE projects SET purging_at=? WHERE id=? AND user_id=? "
            "AND deleted_at IS NOT NULL AND deleted_at < ? "
            "AND (purging_at IS NULL OR purging_at < ?)"
        ).bind(marked_at, project_id, user_id, cutoff, stale_before).run()
        if _changes(claim) < 1:
            continue
        conversations = _rows(await binding.prepare(
            "SELECT id FROM conversations WHERE user_id=? AND project_id=?"
        ).bind(user_id, project_id).run())
        conversation_keys: list[str] = []
        for conversation in conversations:
            message_rows = _rows(await binding.prepare(
                "SELECT id, content FROM messages WHERE conversation_id=?"
            ).bind(conversation.get("id")).run())
            conversation_keys.extend(full_context_keys_for_rows(str(conversation.get("id")), message_rows))
        # #10018: attachments only these conversations link go with the project.
        conversation_ids = [str(conversation.get("id") or "") for conversation in conversations]
        released = await released_attachments(binding, conversation_ids)
        if delete_object_keys is not None:
            conversation_keys.extend(released_object_keys(released))
        failed = False
        if delete_object_keys is not None:
            for key in conversation_keys:
                try:
                    await delete_object_keys([key])
                    result["r2_keys"] += 1
                except Exception as exc:
                    if not original_object_missing(exc):
                        result["failed_keys"] += 1
                        failed = True
                        break
        if failed:
            await binding.prepare(
                "UPDATE projects SET purging_at=NULL WHERE id=? AND user_id=? AND purging_at=?"
            ).bind(project_id, user_id, marked_at).run()
            continue
        files = _rows(await binding.prepare(
            "SELECT id, media_type FROM project_files WHERE user_id=? AND project_id=? "
            "ORDER BY created_at ASC"
        ).bind(user_id, project_id).run())
        for item in files:
            if (
                delete_object_keys is not None
                and str(item.get("media_type") or "") in _ORIGINAL_MEDIA
            ):
                key = "projects/%s/%s/originals/%s" % (user_id, project_id, item.get("id"))
                try:
                    await delete_object_keys([key])
                    result["r2_keys"] += 1
                except Exception as exc:
                    if not original_object_missing(exc):
                        result["failed_keys"] += 1
                        failed = True
                        break
            outcome = await binding.prepare(
                "DELETE FROM project_files WHERE id=? AND user_id=? AND project_id=?"
            ).bind(item.get("id"), user_id, project_id).run()
            if _changes(outcome) >= 1:
                result["project_files"] += 1
        if failed:
            await binding.prepare(
                "UPDATE projects SET purging_at=NULL WHERE id=? AND user_id=? AND purging_at=?"
            ).bind(project_id, user_id, marked_at).run()
            continue
        if released is not None:
            cleanup = [link_delete_statement(cid) for cid in conversation_ids]
            if delete_object_keys is not None:
                cleanup.extend(attachment_row_delete_statements(released))
            for sql, values in cleanup:
                await binding.prepare(sql).bind(*values).run()
        # One batch: the leftovers are found through the messages it deletes.
        await binding.batch([binding.prepare(sql).bind(*values) for sql, values in (
            *(("DELETE FROM messages WHERE conversation_id=?", (cid,)) for cid in conversation_ids),
            ("DELETE FROM conversations WHERE user_id=? AND project_id=?", (user_id, project_id)),
            *await leftover_text_statements(binding, user_id, conversation_ids),
        )])
        result["conversations"] += len(conversations)
        outcome = await binding.prepare(
            "DELETE FROM projects WHERE id=? AND user_id=? "
            "AND deleted_at IS NOT NULL AND deleted_at < ? AND purging_at=?"
        ).bind(project_id, user_id, cutoff, marked_at).run()
        if _changes(outcome) >= 1:
            result["projects"] += 1
        else:
            await binding.prepare(
                "UPDATE projects SET purging_at=NULL WHERE id=? AND user_id=? AND purging_at=?"
            ).bind(project_id, user_id, marked_at).run()
    return result


__all__ = [
    "purge_expired_project_files",
    "purge_expired_trashed_projects",
    "retention_days_from_env",
]
