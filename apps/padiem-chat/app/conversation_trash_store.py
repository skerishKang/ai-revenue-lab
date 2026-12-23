"""Owner-scoped conversation trash store operations (#9911).

Deleting a conversation marks ``deleted_at`` (30-day retention). These helpers
add the user-facing trash list, restore, permanent delete with full-context R2
cleanup, and the project hard-delete cleanup. The trashed-project page lives
here too, next to the conversation page that shares its cursor. The public methods on
``ConversationStore`` are thin forwarders kept for the D1 store contract.
"""
from __future__ import annotations

import inspect
import logging
from typing import Any

from .chat_attachment_links import (
    attachment_row_delete_statements,
    link_delete_statement,
    released_attachments,
    released_object_keys,
)
from .conversation_purge import full_context_keys_for_rows
from .history_constants import _require_product_scope
from .history_constants import MAX_PROJECTS
from .history_errors import HistoryError
from .history_rows import _project_from_row
from .history_text import _now_iso
from .project_files import _changed_row_count, original_object_missing, project_file_trash_expired
from .purged_conversation_text import leftover_text_statements
from .trash_cursor import trash_after_sql, trash_page

_LOG = logging.getLogger(__name__)


def _public_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row.get("id", "")),
        "title": str(row.get("title", "")),
        "project_id": str(row.get("project_id")) if row.get("project_id") is not None else None,
        "created_at": str(row.get("created_at", "")),
        "updated_at": str(row.get("updated_at", "")),
        "deleted_at": str(row.get("deleted_at", "")),
    }


async def _trashed_row(store: Any, user_id: str, conversation_id: str, *, scope: str) -> dict[str, Any] | None:
    return await store._first(
        "SELECT id, title, project_id, created_at, updated_at, deleted_at, purging_at FROM conversations "
        "WHERE id=? AND user_id=? AND product_scope=? AND deleted_at IS NOT NULL",
        conversation_id, user_id, scope,
    )


async def list_trashed_conversations(
    store: Any, user_id: str, *, product_scope: str, limit: int | None = None,
) -> list[dict[str, Any]]:
    rows, _ = await list_trashed_conversations_page(
        store, user_id, product_scope=product_scope, limit=limit,
    )
    return rows


async def list_trashed_conversations_page(
    store: Any, user_id: str, *, product_scope: str,
    limit: int | None = None, cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """One trash page, newest deletion first, and the next (deleted_at, id) cursor."""
    scope = _require_product_scope(product_scope)
    bounded = 50 if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50 else limit
    after, values = trash_after_sql(cursor)
    rows = await store._all(
        "SELECT id, title, project_id, created_at, updated_at, deleted_at FROM conversations "
        "WHERE user_id=? AND product_scope=? AND deleted_at IS NOT NULL" + after
        + " ORDER BY deleted_at DESC, id DESC LIMIT ?",
        user_id, scope, *values, bounded + 1,
    )
    page, next_cursor = trash_page(rows, bounded)
    return [_public_row(row) for row in page], next_cursor


async def list_trashed_projects_page(
    store: Any, user_id: str, *, limit: int = MAX_PROJECTS, cursor: str | None = None,
) -> tuple[list[Any], str | None]:
    """Trashed projects one page at a time, on the project list's own page size."""
    size = MAX_PROJECTS if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else min(limit, MAX_PROJECTS)
    after, values = trash_after_sql(cursor)
    rows = await store._all(
        "SELECT id, name, instructions, created_at, updated_at, deleted_at, purging_at FROM projects "
        "WHERE user_id=? AND deleted_at IS NOT NULL" + after
        + " ORDER BY deleted_at DESC, id DESC LIMIT ?",
        user_id, *values, size + 1,
    )
    page, next_cursor = trash_page(rows, size)
    return [_project_from_row(row) for row in page], next_cursor


async def get_trashed_conversation(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str,
) -> dict[str, Any] | None:
    scope = _require_product_scope(product_scope)
    row = await _trashed_row(store, user_id, conversation_id, scope=scope)
    return _public_row(row) | {"purging_at": row.get("purging_at")} if row else None


async def trash_conversation(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str,
) -> bool:
    scope = _require_product_scope(product_scope)
    owned = await store._first(
        "SELECT id, deleted_at FROM conversations WHERE id=? AND user_id=? AND product_scope=?",
        conversation_id, user_id, scope,
    )
    if not owned:
        return False
    if owned.get("deleted_at") is None:
        await store._run(
            "UPDATE conversations SET deleted_at=? "
            "WHERE id=? AND user_id=? AND product_scope=? AND deleted_at IS NULL",
            _now_iso(), conversation_id, user_id, scope,
        )
    # The R2 originals outlive the marker: the trash window keeps them and the
    # purge pass deletes them with the rows.
    return True


async def restore_conversation(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str,
) -> bool:
    scope = _require_product_scope(product_scope)
    record = await _trashed_row(store, user_id, conversation_id, scope=scope)
    if record is None or record.get("purging_at") or project_file_trash_expired(record.get("deleted_at")):
        return False
    await store._run(
        "UPDATE conversations SET deleted_at=NULL WHERE id=? AND user_id=? AND product_scope=? "
        "AND deleted_at=? AND purging_at IS NULL",
        conversation_id, user_id, scope, record.get("deleted_at"),
    )
    live = await store._first(
        "SELECT id FROM conversations WHERE id=? AND user_id=? AND product_scope=? AND deleted_at IS NULL",
        conversation_id, user_id, scope,
    )
    return live is not None


async def mark_conversation_purging(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str,
) -> str | None:
    scope = _require_product_scope(product_scope)
    marked_at = _now_iso()
    result = await store._run(
        "UPDATE conversations SET purging_at=? WHERE id=? AND user_id=? AND product_scope=? "
        "AND deleted_at IS NOT NULL AND purging_at IS NULL",
        marked_at, conversation_id, user_id, scope,
    )
    changed = _changed_row_count(result)
    if changed is not None:
        return marked_at if changed == 1 else None
    record = await _trashed_row(store, user_id, conversation_id, scope=scope)
    return marked_at if record is not None and record.get("purging_at") == marked_at else None


async def unmark_conversation_purging(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str,
    purging_at: str | None = None,
) -> bool:
    scope = _require_product_scope(product_scope)
    if purging_at is None:
        await store._run(
            "UPDATE conversations SET purging_at=NULL WHERE id=? AND user_id=? AND product_scope=? "
            "AND purging_at IS NOT NULL",
            conversation_id, user_id, scope,
        )
    else:
        await store._run(
            "UPDATE conversations SET purging_at=NULL WHERE id=? AND user_id=? AND product_scope=? "
            "AND purging_at=?",
            conversation_id, user_id, scope, purging_at,
        )
    record = await _trashed_row(store, user_id, conversation_id, scope=scope)
    return record is not None and not record.get("purging_at")


async def _delete_full_keys(store: Any, keys: list[str]) -> None:
    if not keys:
        return
    bucket = getattr(store, "full_context_bucket", None)
    if bucket is None or not callable(getattr(bucket, "delete", None)):
        raise RuntimeError("full context bucket unavailable")
    for key in keys:
        try:
            result = bucket.delete(key)
            if inspect.isawaitable(result):
                await result
        except Exception as exc:
            if original_object_missing(exc):
                continue
            raise


async def purge_conversation(
    store: Any, user_id: str, conversation_id: str, *, product_scope: str, marked_at: str | None = None,
) -> bool:
    scope = _require_product_scope(product_scope)
    record = await _trashed_row(store, user_id, conversation_id, scope=scope)
    if record is None or not record.get("purging_at"):
        return False
    claim = record.get("purging_at")
    if marked_at is not None and claim != marked_at:
        return False
    messages = await store._all(
        "SELECT id, content FROM messages WHERE conversation_id=?", conversation_id,
    )
    keys = full_context_keys_for_rows(conversation_id, messages)
    # #10018: attachments no other conversation links go with this one.
    released = await released_attachments(getattr(store, "db", None), [conversation_id])
    keys.extend(released_object_keys(released))
    try:
        await _delete_full_keys(store, keys)
    except Exception:
        _LOG.warning("conversation original delete failed keys=%d", len(keys))
        return False
    claimed = (
        " AND EXISTS (SELECT 1 FROM conversations WHERE id=? AND user_id=? AND product_scope=? "
        "AND deleted_at IS NOT NULL AND purging_at=?)"
    )
    attachment_rows = [] if released is None else [
        link_delete_statement(conversation_id, claimed, (conversation_id, user_id, scope, claim)),
        *attachment_row_delete_statements(released),
    ]
    try:
        # Read while the messages are still here; run once the row is gone.
        leftover = await leftover_text_statements(
            getattr(store, "db", None), user_id, [conversation_id])
        await store._batch_run([
            *attachment_rows,
            (
                "DELETE FROM messages WHERE conversation_id=? AND EXISTS ("
                "SELECT 1 FROM conversations WHERE id=? AND user_id=? AND product_scope=? "
                "AND deleted_at IS NOT NULL AND purging_at=?)",
                (conversation_id, conversation_id, user_id, scope, claim),
            ),
            (
                "DELETE FROM conversations WHERE id=? AND user_id=? AND product_scope=? "
                "AND deleted_at IS NOT NULL AND purging_at=?",
                (conversation_id, user_id, scope, claim),
            ),
            *leftover,
        ])
    except Exception:
        _LOG.warning("conversation permanent delete failed")
        return False
    return await store._first(
        "SELECT id, deleted_at FROM conversations WHERE id=?", conversation_id,
    ) is None


async def delete_project_conversations(store: Any, user_id: str, project_id: str) -> int:
    rows = await store._all(
        "SELECT id FROM conversations WHERE user_id=? AND project_id=?",
        user_id, project_id,
    )
    keys: list[str] = []
    for row in rows:
        cid = str(row.get("id") or "")
        messages = await store._all(
            "SELECT id, content FROM messages WHERE conversation_id=?", cid,
        )
        keys.extend(full_context_keys_for_rows(cid, messages))
    conversation_ids = [str(row.get("id") or "") for row in rows]
    released = await released_attachments(getattr(store, "db", None), conversation_ids)
    keys.extend(released_object_keys(released))
    try:
        await _delete_full_keys(store, keys)
    except Exception as exc:
        _LOG.warning("project conversation original delete failed keys=%d", len(keys))
        raise HistoryError("project conversation originals could not be deleted") from exc
    statements: list[tuple[str, tuple[Any, ...]]] = []
    if released is not None:
        statements.extend(link_delete_statement(cid) for cid in conversation_ids)
        statements.extend(attachment_row_delete_statements(released))
    statements.extend(
        ("DELETE FROM messages WHERE conversation_id=?", (str(row.get("id")),))
        for row in rows
    )
    statements.append(
        ("DELETE FROM conversations WHERE user_id=? AND project_id=?", (user_id, project_id))
    )
    statements.extend(await leftover_text_statements(
        getattr(store, "db", None), user_id, conversation_ids))
    await store._batch_run(statements)
    return len(rows)
