"""Chat attachments follow the conversations that used them (#10018).

The tus lane stores each upload under ``chat-attachments/<user>/<file_id>/``
(``body`` and ``meta.json``). Migration 184 records that upload as one
``chat_attachments`` row and ties it to every conversation whose saved turn
carried it through ``chat_attachment_links``.

* Trash keeps everything: a restored conversation finds its file again.
* Permanent delete, the 30-day purge and the project purge drop the
  conversation's links. An attachment that no other conversation links loses
  its two objects first and then its row. The callers reuse their own
  ``purging_at`` claim, so a failed object delete leaves every row in place
  and the next attempt retries the same keys.
* Account deletion keeps clearing the whole user prefix and removes these rows
  by ``user_id``.

An environment behind migration 184 answers "no table": recording and linking
then do nothing, and the purge paths behave exactly as before.

Every helper takes a D1-style binding (``prepare().bind().run()``). Nothing
here reads conversation rows except the owner check inside the link insert.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Iterable

from .swallowed_failure_log import log_swallowed_failure

ATTACHMENT_ROOT = "chat-attachments"
ATTACHMENT_ID = re.compile(r"file_[a-f0-9]{32}\Z")
_MISSING_TABLE = ("no such table: chat_attachments", "no such table: chat_attachment_links")
_NO_CLAIM_COLUMN = "no such column: a.purging_at"
_NO_PURGING_COLUMN = "no such column: purging_at"
_LINK_SQL = (
    "INSERT OR REPLACE INTO chat_attachment_links "
    "(attachment_id, conversation_id, user_id, created_at) "
    "SELECT a.id, c.id, a.user_id, ? FROM chat_attachments a "
    "JOIN conversations c ON c.id=? AND c.user_id=a.user_id AND c.deleted_at IS NULL "
    "WHERE a.id=?"
)

_LOG = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _rows(result: Any) -> list[dict[str, Any]]:
    if isinstance(result, list):
        return [dict(row) for row in result]
    if not isinstance(result, dict):
        return []
    rows = result.get("results")
    return [dict(row) for row in rows] if isinstance(rows, list) else []


def _missing_table(exc: BaseException) -> bool:
    text = str(exc)
    return any(marker in text for marker in _MISSING_TABLE)


async def _run(binding: Any, sql: str, *values: Any) -> Any:
    statement = binding.prepare(sql)
    if values:
        statement = statement.bind(*values)
    return await statement.run()


def storage_key(user_id: str, attachment_id: str) -> str:
    return f"{ATTACHMENT_ROOT}/{user_id}/{attachment_id}"


def attachment_object_keys(user_id: str, attachment_id: str) -> list[str]:
    base = storage_key(user_id, attachment_id)
    return [base + "/body", base + "/meta.json"]


def attachment_ids_from(attachments: Any) -> list[str]:
    """The stored-upload ids a turn carried, in order, without repeats.

    Accepts the resolved attachment objects (``file_id`` attribute) or the raw
    request items (``{"type": "file", "file_id": ...}``). Anything that is not
    a lane id is skipped; the link insert checks ownership on its own.
    """

    ids: list[str] = []
    for item in attachments or ():
        value = item.get("file_id") if isinstance(item, dict) else getattr(item, "file_id", None)
        if isinstance(value, str) and ATTACHMENT_ID.fullmatch(value) and value not in ids:
            ids.append(value)
    return ids


async def record_attachment(
    binding: Any, *, attachment_id: str, user_id: str, size_bytes: int,
) -> bool:
    """Write the upload's row. ``False`` only when migration 184 is absent."""

    try:
        await _run(
            binding,
            "INSERT OR IGNORE INTO chat_attachments (id, user_id, storage_key, size_bytes, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            attachment_id, user_id, storage_key(user_id, attachment_id), int(size_bytes), _now(),
        )
    except Exception as exc:
        if _missing_table(exc):
            return False
        raise
    return True


async def link_conversation_attachments(
    binding: Any, conversation_id: Any, attachments: Any,
) -> int:
    """Tie a saved turn's attachments to its conversation. Never raises.

    The insert copies the owner from the attachment row and requires the live
    conversation to belong to that same owner, so a foreign or unknown id links
    nothing. Reattaching replaces only that conversation's unique link, so
    its timestamp and insertion order reflect the most recent saved turn.
    """

    ids = attachment_ids_from(attachments)
    if binding is None or not ids or not isinstance(conversation_id, str) or not conversation_id:
        return 0
    linked = 0
    created_at = _now()
    # An attachment the orphan cleanup has claimed takes no new link.
    claim_guard = " AND a.purging_at IS NULL"
    for attachment_id in ids:
        try:
            try:
                result = await _run(binding, _LINK_SQL + claim_guard,
                                    created_at, conversation_id, attachment_id)
            except Exception as exc:
                if not claim_guard or _NO_CLAIM_COLUMN not in str(exc):
                    raise
                claim_guard = ""  # migration 185 not applied yet
                result = await _run(binding, _LINK_SQL, created_at, conversation_id, attachment_id)
            meta = result.get("meta") if isinstance(result, dict) else None
            linked += int((meta or {}).get("changes") or 0)
        except Exception as exc:
            if _missing_table(exc):
                return 0
            _LOG.warning("chat attachment link failed")
    return linked


async def attachment_claimed(binding: Any, user_id: Any, attachment_id: Any) -> bool:
    """True when the orphan cleanup has claimed this owner's attachment.

    Such an attachment takes no new link and its stored objects are going, so
    a turn that names it is refused as expired. Never raises: an older schema
    (no ``purging_at``) answers False because no claim can exist there. Any
    other read failure is retried once; when it still fails the answer is
    True (fail closed) and the failure is logged, so a turn never uses an
    attachment that may be on its way out.
    """

    if binding is None or not isinstance(attachment_id, str) or not ATTACHMENT_ID.fullmatch(attachment_id):
        return False
    for attempt in range(2):
        try:
            rows = _rows(await _run(
                binding,
                "SELECT 1 AS claimed FROM chat_attachments WHERE id=? AND user_id=? AND purging_at IS NOT NULL",
                attachment_id, str(user_id or ""),
            ))
        except Exception as exc:
            if _NO_PURGING_COLUMN in str(exc):
                return False  # migration 185 not applied yet
            if attempt == 0:
                continue
            log_swallowed_failure(
                _LOG, event="chat_attachment_links",
                stage="attachment_claimed", exc=exc)
            return True
        return bool(rows)
    return True


async def link_saved_turn(store: Any, conversation_id: Any, attachments: Any) -> int:
    """``link_conversation_attachments`` against a history store's binding."""

    if not attachments:
        return 0
    return await link_conversation_attachments(getattr(store, "db", None), conversation_id, attachments)


async def keep_saved_turn(result: dict, store: Any, saved_id: Any, attachments: Any) -> None:
    """Put a saved turn's conversation id on the answer and link its attachments."""

    if saved_id is None:
        return
    result["conversation_id"] = saved_id
    expected = set(attachment_ids_from(attachments))
    if not expected:
        return
    try:
        # INSERT OR IGNORE reports zero for existing links. A lost write reply
        # can also hide a successful insert. Only the owner-scoped read decides.
        await link_saved_turn(store, saved_id, attachments)
        slots = ",".join("?" for _ in expected)
        rows = _rows(await _run(
            store.db,
            "SELECT l.attachment_id FROM chat_attachment_links l "
            "JOIN conversations c ON c.id=l.conversation_id AND c.user_id=l.user_id "
            "JOIN chat_attachments a ON a.id=l.attachment_id AND a.user_id=c.user_id "
            "WHERE c.id=? AND c.deleted_at IS NULL AND l.attachment_id IN (" + slots + ")",
            saved_id, *expected,
        ))
        present = expected.intersection(row["attachment_id"] for row in rows)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="chat_attachment_links", stage="verify", exc=exc)
        result["save_notice"] = "첨부 파일이 대화에 연결됐는지 확인하지 못했습니다."
        return
    if present != expected:
        result["save_notice"] = ("첨부 파일 일부가 대화에서 빠졌습니다." if present
                                 else "첨부 파일이 대화에서 빠졌습니다.")


async def released_attachments(binding: Any, conversation_ids: Iterable[str]) -> list[dict[str, str]] | None:
    """Attachments that only these conversations link.

    ``None`` when migration 184 is absent, so the caller adds no statement for
    tables that do not exist. Each row is ``{"id", "user_id"}``.
    """

    if binding is None:
        return None
    targets = [str(cid) for cid in conversation_ids if cid]
    target_set = set(targets)
    try:
        candidates: list[str] = []
        for cid in targets:
            for row in _rows(await _run(
                binding,
                "SELECT attachment_id FROM chat_attachment_links WHERE conversation_id=? "
                "ORDER BY attachment_id",
                cid,
            )):
                aid = str(row.get("attachment_id") or "")
                if aid and aid not in candidates:
                    candidates.append(aid)
        released: list[dict[str, str]] = []
        for aid in candidates:
            users = _rows(await _run(
                binding,
                "SELECT conversation_id FROM chat_attachment_links WHERE attachment_id=?",
                aid,
            ))
            if any(str(row.get("conversation_id")) not in target_set for row in users):
                continue
            owner = _rows(await _run(
                binding, "SELECT id, user_id FROM chat_attachments WHERE id=?", aid,
            ))
            if owner:
                released.append({"id": aid, "user_id": str(owner[0].get("user_id") or "")})
    except Exception as exc:
        if _missing_table(exc):
            return None
        raise
    return released


def released_object_keys(released: list[dict[str, str]] | None) -> list[str]:
    keys: list[str] = []
    for row in released or ():
        if row.get("user_id") and row.get("id"):
            keys.extend(attachment_object_keys(row["user_id"], row["id"]))
    return keys


def link_delete_statement(conversation_id: str, guard_sql: str = "", guard_values: tuple = ()) -> tuple[str, tuple]:
    """Drop one conversation's links; ``guard_sql`` is the caller's marker clause."""

    return (
        "DELETE FROM chat_attachment_links WHERE conversation_id=?" + guard_sql,
        (conversation_id, *guard_values),
    )


def attachment_row_delete_statements(released: list[dict[str, str]] | None) -> list[tuple[str, tuple]]:
    """Delete released rows that are still unlinked; run after the link deletes."""

    return [
        (
            "DELETE FROM chat_attachments WHERE id=? AND user_id=? AND NOT EXISTS ("
            "SELECT 1 FROM chat_attachment_links WHERE attachment_id=?)",
            (row["id"], row["user_id"], row["id"]),
        )
        for row in released or ()
    ]


__all__ = [
    "ATTACHMENT_ROOT",
    "attachment_ids_from",
    "attachment_object_keys",
    "attachment_row_delete_statements",
    "keep_saved_turn",
    "attachment_claimed",
    "link_conversation_attachments",
    "link_delete_statement",
    "link_saved_turn",
    "record_attachment",
    "released_attachments",
    "released_object_keys",
    "storage_key",
]
