"""Empty first-turn conversation cleanup (#10034 31차 후보).

A failed first turn must not leave an empty conversation row. The append path
deletes the row at once and retries once; when both attempts fail it logs the
failure, hides the row with ``deleted_at``, and the daily expired-purge pass
removes marked empty conversations in a bounded batch.
"""
from __future__ import annotations

import logging
from typing import Any

from .conversation_purge import purge_empty_conversations
from .history_text import _now_iso
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

_DELETE_MESSAGES_SQL = "DELETE FROM messages WHERE conversation_id=?"
_DELETE_CONVERSATION_SQL = (
    "DELETE FROM conversations WHERE id=? AND user_id=? AND product_scope=?"
)
_MARK_DELETED_SQL = (
    "UPDATE conversations SET deleted_at=? WHERE id=? AND user_id=? "
    "AND product_scope=? AND deleted_at IS NULL AND NOT EXISTS "
    "(SELECT 1 FROM messages WHERE conversation_id=conversations.id)"
)


async def discard_failed_first_turn(
    store: Any, conversation_id: str, user_id: str, scope: str,
) -> bool:
    """Remove the first-turn conversation whose exchange never landed.

    Two delete attempts; on persistent failure the error is logged and the row
    is marked deleted for the daily empty-conversation purge. Never raises, so
    the original append error is preserved.
    """
    last_exc: Exception | None = None
    for _attempt in range(2):
        try:
            await store._run(_DELETE_MESSAGES_SQL, conversation_id)
            await store._run(_DELETE_CONVERSATION_SQL, conversation_id, user_id, scope)
            return True
        except Exception as exc:
            last_exc = exc
    log_swallowed_failure(
        _LOG, event="history_store_conversations",
        stage="discard_failed_first_turn", exc=last_exc)
    last_exc = None
    for _attempt in range(2):
        try:
            await store._run(_MARK_DELETED_SQL, _now_iso(), conversation_id, user_id, scope)
            return False
        except Exception as exc:
            last_exc = exc
    log_swallowed_failure(
        _LOG, event="history_store_conversations",
        stage="mark_failed_first_turn_deleted", exc=last_exc)
    return False


__all__ = ["discard_failed_first_turn", "purge_empty_conversations"]
