"""Retention purge for owner-deleted conversations (#7388, #9911).

Deleting a conversation marks ``conversations.deleted_at``; the user can see it
in the trash, restore it within the 30-day window, or permanently delete it.
This second pass removes one bounded batch of conversations whose retention
window closed, together with the messages and R2 full originals. A row is
claimed (`purging_at`) before its originals go, so a restore racing the delete
is refused; a stale claim is reclaimed on a later run. A failed object delete
releases the claim, counts in `failed_keys`, and the next round retries it.

The messages delete is explicit because the host connection does not enforce
``ON DELETE CASCADE``. Both row statements carry the marker predicate, so a
conversation restored after the read keeps its messages.

The result names only counts: never a conversation id, a message id or content.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Awaitable, Callable

from .chat_attachment_links import (
    attachment_row_delete_statements,
    link_delete_statement,
    released_attachments,
    released_object_keys,
)
from .history_store_core import _original_key_message_id
from .purged_conversation_text import leftover_text_statements

DEFAULT_RETENTION_DAYS = 30
DEFAULT_BATCH = 100

RETENTION_DAYS_ENV = "PADIEM_CHAT_CONVERSATION_RETENTION_DAYS"

#: Kept in step with ``app.history`` by
#: ``tests/test_7388_conversation_soft_delete.py``: the purge removes an R2
#: original only under the same "this row is a bounded preview" rule the store
#: used to write it.
MAX_HISTORY_MESSAGE_CHARS = 8000
HISTORY_PREVIEW_SUFFIX = "\n[저장 미리보기: 전체 내용 중 일부만 저장되었습니다.]"

_FULL_KEY_PREFIX = "claw-model-context/v1/"
_FULL_KEY_SUFFIX = ".utf8"
_PURGING_STALE_AFTER = timedelta(hours=1)  # tier-limit-keep: 1 삭제 중 표시가 1시간 넘게 남으면 다음 회차가 다시 시도한다(시간)

_ORPHAN_ERROR = "no such column: deleted_at"


def _positive_int(raw: str | None, default: int) -> int:
    try:
        value = int(str(raw or "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


def retention_days_from_env(env: dict[str, str] | None = None) -> int:
    """The retention window, in days. Off means "use 30"; there is no zero."""

    source = os.environ if env is None else env
    return _positive_int(source.get(RETENTION_DAYS_ENV), DEFAULT_RETENTION_DAYS)


def _cutoff(now: datetime, retention_days: int) -> str:
    deadline = now.astimezone(timezone.utc) - timedelta(days=retention_days)
    return deadline.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _full_key(conversation_id: str, message_id: str) -> str:
    canonical = _original_key_message_id(message_id)
    return f"{_FULL_KEY_PREFIX}{conversation_id}/{canonical}{_FULL_KEY_SUFFIX}"


def _is_bounded_preview(content: Any) -> bool:
    text = str(content or "")
    return (
        len(text) == MAX_HISTORY_MESSAGE_CHARS
        and text.endswith(HISTORY_PREVIEW_SUFFIX)
    )


def full_context_keys_for_rows(conversation_id: str, message_rows: Any) -> list[str]:
    """The full-context R2 keys for every bounded-preview message row."""

    keys: list[str] = []
    seen: set[str] = set()
    for row in message_rows:
        if isinstance(row, dict):
            message_id, content = row.get("id"), row.get("content")
        else:
            try:
                message_id, content = row["id"], row["content"]
            except Exception:
                message_id = getattr(row, "id", None)
                content = getattr(row, "content", None)
        if message_id is None or not _is_bounded_preview(content):
            continue
        key = _full_key(conversation_id, str(message_id))
        if key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _rows(result: Any) -> list[dict[str, Any]]:
    if not isinstance(result, dict):
        return []
    rows = result.get("results")
    return list(rows) if isinstance(rows, list) else []


def _changes(result: Any) -> int:
    if not isinstance(result, dict):
        return 0
    meta = result.get("meta") or {}
    changes = meta.get("changes")
    return int(changes) if changes is not None else 0


async def _has_marker_column(binding: Any) -> bool:
    """An environment behind migration 105 reports zero instead of failing.

    The purge is a timer, not a request: a schema one migration behind must not
    turn the daily pass into a red unit before the deploy that adds the column.
    """

    try:
        await binding.prepare(
            "SELECT 1 FROM conversations WHERE deleted_at IS NOT NULL LIMIT 1"
        ).all()
    except Exception as exc:
        if _ORPHAN_ERROR in str(exc) or "no such table: conversations" in str(exc):
            return False
        raise
    return True


async def _has_purging_column(binding: Any) -> bool:
    try:
        await binding.prepare(
            "SELECT 1 FROM conversations WHERE purging_at IS NOT NULL AND deleted_at IS NOT NULL LIMIT 1"
        ).all()
    except Exception as exc:
        if "no such column: purging_at" in str(exc) or "no such table: conversations" in str(exc):
            return False
        raise
    return True


async def _release_claim(binding: Any, conversation_id: str, marked_at: str) -> None:
    await binding.prepare(
        "UPDATE conversations SET purging_at=NULL WHERE id=? AND purging_at=?"
    ).bind(conversation_id, marked_at).run()


async def purge_deleted_conversations(
    binding: Any,
    *,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    batch_size: int = DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
    delete_full_keys: Callable[[list[str]], Awaitable[None]] | None = None,
) -> dict[str, int]:
    """Shed one bounded batch of conversations whose retention window closed.

    Returns ``{"conversations": n, "messages": n, "r2_keys": n, "failed_keys": n}``
    — rows deleted, or rows a dry run would delete. A dry run counts against the
    same marker predicate, so it reports what a real pass would shed and never
    deletes.
    """

    from .project_files import original_object_missing

    if retention_days < 0:
        raise ValueError("retention_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")

    result = {"conversations": 0, "messages": 0, "r2_keys": 0, "failed_keys": 0}
    current = now or datetime.now(timezone.utc)
    cutoff = _cutoff(current, retention_days)
    if not await _has_marker_column(binding):
        return result
    use_claims = await _has_purging_column(binding)

    listed_sql = (
        "SELECT id, user_id, purging_at FROM conversations "
        if use_claims else "SELECT id, user_id FROM conversations "
    )
    listed = await binding.prepare(
        listed_sql + "WHERE deleted_at IS NOT NULL AND deleted_at < ? "
        "ORDER BY deleted_at ASC LIMIT ?"
    ).bind(cutoff, batch_size).run()

    for row in _rows(listed):
        conversation_id = str(row.get("id"))
        messages = await binding.prepare(
            "SELECT id, content FROM messages WHERE conversation_id=?"
        ).bind(conversation_id).all()
        message_rows = list(messages)
        full_keys = full_context_keys_for_rows(conversation_id, message_rows)
        # #10018: attachments no other conversation links go with this one.
        released = await released_attachments(binding, [conversation_id])
        full_keys.extend(released_object_keys(released))
        if dry_run:
            result["conversations"] += 1
            result["messages"] += len(message_rows)
            result["r2_keys"] += len(full_keys)
            continue

        marked_at = ""
        if use_claims:
            marked_at = _cutoff(current, 0)
            stale_before = _cutoff(current - _PURGING_STALE_AFTER, 0)
            claim = await binding.prepare(
                "UPDATE conversations SET purging_at=? WHERE id=? "
                "AND deleted_at IS NOT NULL AND deleted_at < ? "
                "AND (purging_at IS NULL OR purging_at < ?)"
            ).bind(marked_at, conversation_id, cutoff, stale_before).run()
            if _changes(claim) < 1:
                continue

        if delete_full_keys is not None and full_keys:
            try:
                await delete_full_keys(full_keys)
            except Exception as exc:
                if not original_object_missing(exc):
                    result["failed_keys"] += len(full_keys)
                    if use_claims:
                        await _release_claim(binding, conversation_id, marked_at)
                    continue

        marker = "deleted_at IS NOT NULL AND deleted_at < ?"
        marker_values: list[Any] = [cutoff]
        if use_claims:
            marker += " AND purging_at = ?"
            marker_values.append(marked_at)
        # #10018: links and released rows go at the end of the batch, so the
        # message and conversation results keep their places. The links only
        # go once this batch has removed the conversation row.
        attachment_rows: list[tuple[str, tuple]] = []
        if released is not None:
            attachment_rows.append(link_delete_statement(
                conversation_id,
                " AND NOT EXISTS (SELECT 1 FROM conversations WHERE id=?)",
                (conversation_id,),
            ))
            if delete_full_keys is not None:
                attachment_rows.extend(attachment_row_delete_statements(released))
        try:
            leftover = await leftover_text_statements(
                binding, row.get("user_id"), [conversation_id])
            outcome = await binding.batch([
                binding.prepare(
                    "DELETE FROM messages WHERE conversation_id=? AND EXISTS ("
                    "SELECT 1 FROM conversations WHERE id=? AND " + marker + ")"
                ).bind(conversation_id, conversation_id, *marker_values),
                binding.prepare(
                    "DELETE FROM conversations WHERE id=? AND " + marker
                ).bind(conversation_id, *marker_values),
                *(binding.prepare(sql).bind(*values) for sql, values in (*attachment_rows, *leftover)),
            ])
        except Exception:
            if use_claims:
                await _release_claim(binding, conversation_id, marked_at)
            raise
        conversation_changes = _changes(outcome[1] if len(outcome) > 1 else None)
        if conversation_changes < 1:
            if use_claims:
                await _release_claim(binding, conversation_id, marked_at)
            continue
        result["conversations"] += conversation_changes
        result["messages"] += _changes(outcome[0])
        if delete_full_keys is not None and full_keys:
            result["r2_keys"] += len(full_keys)

    return result


async def purge_empty_conversations(
    binding: Any, *, batch_size: int = DEFAULT_BATCH, dry_run: bool = False,
) -> dict[str, int]:
    """Delete marked empty conversations in one bounded batch (#10034 31차 후보).

    The failed-first-turn cleanup marks the row deleted; the next daily pass
    removes it with its messages in the same delete unit, the same shape the
    permanent conversation delete uses.
    """
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    result = {"conversations": 0}
    if not await _has_marker_column(binding):
        return result
    listed = await binding.prepare(
        "SELECT c.* FROM conversations c WHERE c.deleted_at IS NOT NULL AND "
        "NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = c.id) "
        "ORDER BY c.deleted_at ASC LIMIT ?"
    ).bind(int(batch_size)).run()
    for row in _rows(listed):
        conversation_id = row.get("id")
        if not isinstance(conversation_id, str) or not conversation_id:
            continue
        if dry_run:
            result["conversations"] += 1
            continue
        leftover = await leftover_text_statements(binding, row.get("user_id"), [conversation_id])
        outcome = await binding.batch([
            binding.prepare(
                "DELETE FROM messages WHERE conversation_id=? AND EXISTS ("
                "SELECT 1 FROM conversations WHERE id=? AND deleted_at IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id=conversations.id))"
            ).bind(conversation_id, conversation_id),
            binding.prepare(
                "DELETE FROM conversations WHERE id=? AND deleted_at IS NOT NULL AND "
                "NOT EXISTS (SELECT 1 FROM messages m WHERE m.conversation_id = conversations.id)"
            ).bind(conversation_id),
            *(binding.prepare(sql).bind(*values) for sql, values in leftover),
        ])
        result["conversations"] += _changes(outcome[1])
    return result
