"""Durable explicitly user-approved Claw memory persistence (#2331).

Authority boundary:
- P01/Core owns generic Memory trust/write-policy semantics (not reimplemented here).
- B54 owns proposal meaning and user-approval UX semantics.
- B62 persists/presents only explicitly user-approved, bounded public-safe records.
- Control Plane remains canonical identity/tenant authority.

This module stores only bounded public-safe proposal fields that the signed-in
owner explicitly approves. Pending/unapproved proposals are never written here.
Rejection never creates a row. Storage reuses the existing PADIEM_CHAT_DB D1
binding; no new database authority is introduced and no DDL runs at request
time (schema lives in migrations/011_claw_approved_memory.sql only).

Persisted columns are limited to: id, user_id, workspace_id, memory_type,
name, note, source_channel, status, created_at, updated_at. Request text,
provider/internal material, session material, OAuth material, object keys and
artifact bytes are never persisted or projected.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from .history import (
    ProjectCursorError as ListCursorError,
    decode_project_cursor as decode_list_cursor,
    encode_project_cursor as encode_list_cursor,
)
from .project_files import project_file_trash_expired
from .trash_cursor import trash_after_sql, trash_page

# 목록 한 페이지 크기. 전체 상한이 아니다 — 더 있으면 next_cursor 로 이어 받는다
# (#5882). 승인 개수 자체를 이 수로 막지 않는다.
MAX_APPROVED_MEMORIES = 30
MAX_MEMORY_TYPE_CHARS = 64
MAX_MEMORY_NAME_CHARS = 120
MAX_MEMORY_NOTE_CHARS = 500

_ALLOWED_CHANNELS = frozenset({"kakao", "sms", "email", "telegram", "discord", "web", "other"})
_MEMORY_TYPE_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
_MEMORY_ID_RE = re.compile(r"^mem_[0-9a-f]{32}$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Caller-supplied ownership fields are forbidden in the approve payload. The
# server always binds ownership from the signed-in session/tenant authority.
_FORBIDDEN_OWNER_KEYS = frozenset({
    "user_id", "owner", "owner_id", "tenant_id", "tenant", "workspace_id", "workspace",
})


_EDITABLE_KEYS = frozenset({"name", "note"})


class ApprovedMemoryError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class CanonicalApprovedProposal:
    memory_type: str
    name: str
    note: str | None
    source_channel: str | None


@dataclass(frozen=True, slots=True)
class CanonicalApprovedEdit:
    name: str
    note: str | None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _memory_id() -> str:
    return "mem_" + uuid.uuid4().hex


def _clean_bounded(value: object, *, label: str, limit: int, allow_empty: bool = False) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ApprovedMemoryError(f"{label} 형식이 올바르지 않습니다.")
    if _CONTROL_RE.search(value):
        raise ApprovedMemoryError(f"{label} 형식이 올바르지 않습니다.")
    text = " ".join(value.split())
    if not text:
        if allow_empty:
            return None
        raise ApprovedMemoryError(f"{label} 형식이 올바르지 않습니다.")
    if len(text) > limit:
        raise ApprovedMemoryError(f"{label} 형식이 올바르지 않습니다.")
    return text


def canonicalize_proposal(proposal: object) -> CanonicalApprovedProposal:
    """Validate a public-safe proposal echoed from preview/execute and canonicalize it.

    Only the bounded public-safe fields (type/name/note/source_channel) are
    accepted. Any ownership binding smuggled in the payload is rejected. Extra
    unknown keys are ignored and never persisted.
    """
    if not isinstance(proposal, dict):
        raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
    for key in _FORBIDDEN_OWNER_KEYS:
        if key in proposal:
            raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
    raw_type = proposal.get("type")
    if not isinstance(raw_type, str) or not _MEMORY_TYPE_RE.fullmatch(raw_type.strip()):
        raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
    memory_type = raw_type.strip()[:MAX_MEMORY_TYPE_CHARS]
    name = _clean_bounded(proposal.get("name"), label="proposal.name", limit=MAX_MEMORY_NAME_CHARS)
    if name is None:
        raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
    note = _clean_bounded(proposal.get("note"), label="proposal.note", limit=MAX_MEMORY_NOTE_CHARS, allow_empty=True)
    channel: str | None = None
    if proposal.get("source_channel") is not None:
        raw_channel = proposal.get("source_channel")
        if not isinstance(raw_channel, str):
            raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
        normalized = raw_channel.strip().lower()
        if normalized not in _ALLOWED_CHANNELS:
            raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
        channel = normalized
    return CanonicalApprovedProposal(memory_type=memory_type, name=name, note=note, source_channel=channel)


def canonicalize_edit(payload: object) -> CanonicalApprovedEdit:
    """Validate a user edit of an approved memory: only name and note may change.

    The same length and control-character rules as approval apply. Ownership
    keys are rejected, and so is any other key (including type): the memory
    type is fixed at approval time and cannot be edited.
    """
    if not isinstance(payload, dict):
        raise ApprovedMemoryError("수정 내용 형식이 올바르지 않습니다.")
    for key in payload:
        if key not in _EDITABLE_KEYS:
            raise ApprovedMemoryError("수정 내용 형식이 올바르지 않습니다.")
    name = _clean_bounded(payload.get("name"), label="edit.name", limit=MAX_MEMORY_NAME_CHARS)
    if name is None:
        raise ApprovedMemoryError("수정 내용 형식이 올바르지 않습니다.")
    note = _clean_bounded(payload.get("note"), label="edit.note", limit=MAX_MEMORY_NOTE_CHARS, allow_empty=True)
    return CanonicalApprovedEdit(name=name, note=note)


def validate_memory_id(value: object) -> str:
    if not isinstance(value, str) or not _MEMORY_ID_RE.fullmatch(value.strip()):
        raise ApprovedMemoryError("memory_id 형식이 올바르지 않습니다.")
    return value.strip()


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    if isinstance(row, dict):
        return dict(row)
    to_py = getattr(row, "to_py", None)
    if callable(to_py):
        converted = to_py()
        if isinstance(converted, dict):
            return dict(converted)
    try:
        return dict(row)
    except (TypeError, ValueError):
        return None


def _rows_from_result(result: Any) -> list[dict[str, Any]]:
    if result is None:
        return []
    rows = getattr(result, "results", None)
    if rows is None and isinstance(result, dict):
        rows = result.get("results")
    if rows is None:
        return []
    out = []
    for row in rows:
        item = _row_to_dict(row)
        if item is not None:
            out.append(item)
    return out


def _public_projection(row: dict[str, Any]) -> dict[str, Any]:
    payload = {
        "memory_id": str(row.get("id", "")),
        "workspace_id": str(row.get("workspace_id", "")),
        "memory_type": str(row.get("memory_type", "")),
        "name": str(row.get("name", "")),
        "note": row.get("note") if row.get("note") is not None else None,
        "source_channel": row.get("source_channel") if row.get("source_channel") is not None else None,
        "status": str(row.get("status", "approved")),
        "created_at": str(row.get("created_at", "")),
        "updated_at": str(row.get("updated_at", "")),
    }
    if row.get("deleted_at"):
        payload["deleted_at"] = str(row["deleted_at"])
        if row.get("purging_at"):
            payload["purging_at"] = str(row["purging_at"])
    return payload


# #9911: a pre-migration-174 database has no claw_approved_memory.deleted_at
# column. Live reads then run without the trash predicate, exactly like the
# trashed-project fallback for a pre-173 database in history_store_conversations.
_LIVE_MEMORY_SQL = " AND deleted_at IS NULL"


def _memory_trash_column_missing(exc: BaseException) -> bool:
    message = str(exc)
    return "no such column" in message and ("deleted_at" in message or "purging_at" in message)


class ApprovedMemoryStore(Protocol):
    async def approve_memory(self, *, user_id: str, workspace_id: str, proposal: CanonicalApprovedProposal) -> dict[str, Any]: ...
    async def list_approved_memories(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES) -> list[dict[str, Any]]: ...
    async def list_approved_memories_page(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]: ...
    async def get_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> dict[str, Any] | None: ...
    async def update_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str, edit: CanonicalApprovedEdit) -> dict[str, Any] | None: ...
    async def delete_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...
    async def trash_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...
    async def restore_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...
    async def get_trashed_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> dict[str, Any] | None: ...
    async def list_trashed_approved_memories(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES) -> list[dict[str, Any]]: ...
    async def list_trashed_approved_memories_page(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES, cursor: str | None = None) -> tuple[list[dict[str, Any]], str | None]: ...
    async def mark_approved_memory_purging(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...
    async def unmark_approved_memory_purging(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...
    async def purge_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool: ...


class D1ApprovedMemoryStore:
    """Cloudflare D1 adapter. All dynamic values use prepared statement binds."""

    def __init__(self, db: Any):
        if db is None:
            raise ValueError("D1 binding is required")
        self.db = db

    async def _first(self, sql: str, *values: Any) -> dict[str, Any] | None:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return _row_to_dict(await statement.first())

    async def _run(self, sql: str, *values: Any) -> Any:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return await statement.run()

    async def _all(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        statement = self.db.prepare(sql)
        if values:
            statement = statement.bind(*values)
        return _rows_from_result(await statement.run())

    async def _first_live(self, sql: str, *values: Any) -> dict[str, Any] | None:
        try:
            return await self._first(sql, *values)
        except Exception as exc:
            if _memory_trash_column_missing(exc):
                return await self._first(sql.replace(_LIVE_MEMORY_SQL, ""), *values)
            raise

    async def _all_live(self, sql: str, *values: Any) -> list[dict[str, Any]]:
        try:
            return await self._all(sql, *values)
        except Exception as exc:
            if _memory_trash_column_missing(exc):
                return await self._all(sql.replace(_LIVE_MEMORY_SQL, ""), *values)
            raise

    async def _run_live(self, sql: str, *values: Any) -> Any:
        try:
            return await self._run(sql, *values)
        except Exception as exc:
            if _memory_trash_column_missing(exc):
                return await self._run(sql.replace(_LIVE_MEMORY_SQL, ""), *values)
            raise

    async def approve_memory(self, *, user_id: str, workspace_id: str, proposal: CanonicalApprovedProposal) -> dict[str, Any]:
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        if not isinstance(proposal, CanonicalApprovedProposal):
            raise ApprovedMemoryError("proposal 형식이 올바르지 않습니다.")
        now = _now_iso()
        memory_id = _memory_id()
        await self._run(
            "INSERT INTO claw_approved_memory (id, user_id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'approved', ?, ?)",
            memory_id, user_id, workspace_id, proposal.memory_type, proposal.name,
            proposal.note, proposal.source_channel, now, now,
        )
        row = await self._first(
            "SELECT id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at "
            "FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=?",
            memory_id, user_id, workspace_id,
        )
        if not row:
            raise ApprovedMemoryError("approved memory write failed")
        return _public_projection(row)

    async def list_approved_memories(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES) -> list[dict[str, Any]]:
        """첫 페이지. 예전 호출자는 이대로 30건을 받는다."""

        page, _ = await self.list_approved_memories_page(
            user_id=user_id, workspace_id=workspace_id, limit=limit,
        )
        return page

    async def list_approved_memories_page(
        self, *, user_id: str, workspace_id: str,
        limit: int = MAX_APPROVED_MEMORIES, cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """최근 순 한 페이지와 다음 위치(없으면 None).

        정렬은 지금 목록과 같은 생성 시각 내림차순이고, 같은 시각은 id 로 동점을
        끊는다. 계정·워크스페이스 조건은 이어 받기에서도 똑같이 들어간다.
        """

        bounded = MAX_APPROVED_MEMORIES if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else min(limit, MAX_APPROVED_MEMORIES)
        where = "user_id=? AND workspace_id=?" + _LIVE_MEMORY_SQL
        params: list[Any] = [user_id, workspace_id]
        if cursor is not None:
            created_at, memory_id = decode_list_cursor(cursor)
            where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
            params.extend([created_at, created_at, memory_id])
        rows = await self._all_live(
            "SELECT id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at "
            f"FROM claw_approved_memory WHERE {where} ORDER BY created_at DESC, id DESC LIMIT ?",
            *params, bounded + 1,
        )
        page = rows[:bounded]
        next_cursor = None
        if len(rows) > bounded and page:
            last = page[-1]
            next_cursor = encode_list_cursor(str(last["created_at"]), str(last["id"]))
        return [_public_projection(row) for row in page], next_cursor

    async def get_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> dict[str, Any] | None:
        validated = validate_memory_id(memory_id)
        row = await self._first_live(
            "SELECT id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at "
            "FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=?" + _LIVE_MEMORY_SQL,
            validated, user_id, workspace_id,
        )
        return _public_projection(row) if row else None

    async def update_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str, edit: CanonicalApprovedEdit) -> dict[str, Any] | None:
        """Change name/note of one owner-scoped row. None when missing or foreign."""
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        if not isinstance(edit, CanonicalApprovedEdit):
            raise ApprovedMemoryError("수정 내용 형식이 올바르지 않습니다.")
        validated = validate_memory_id(memory_id)
        await self._run_live(
            "UPDATE claw_approved_memory SET name=?, note=?, updated_at=? WHERE id=? AND user_id=? AND workspace_id=?" + _LIVE_MEMORY_SQL,
            edit.name, edit.note, _now_iso(), validated, user_id, workspace_id,
        )
        row = await self._first_live(
            "SELECT id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at "
            "FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=?" + _LIVE_MEMORY_SQL,
            validated, user_id, workspace_id,
        )
        return _public_projection(row) if row else None

    async def delete_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        """Hard-delete one owner-scoped row. False when missing or foreign."""
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        existing = await self._first(
            "SELECT id, workspace_id, memory_type, name, note, source_channel, status, created_at, updated_at "
            "FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=?",
            validated, user_id, workspace_id,
        )
        if existing is None:
            return False
        await self._run(
            "DELETE FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=?",
            validated, user_id, workspace_id,
        )
        return True

    # #9911: 30-day trash for approved memories, mirroring project files.
    _COLUMNS = (
        "id, workspace_id, memory_type, name, note, source_channel, status, "
        "created_at, updated_at, deleted_at, purging_at"
    )

    async def _including_trashed(self, user_id: str, workspace_id: str, memory_id: str) -> dict[str, Any] | None:
        validated = validate_memory_id(memory_id)
        row = await self._first(
            f"SELECT {self._COLUMNS} FROM claw_approved_memory "
            "WHERE id=? AND user_id=? AND workspace_id=?",
            validated, user_id, workspace_id,
        )
        return _public_projection(row) if row else None

    async def get_trashed_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> dict[str, Any] | None:
        record = await self._including_trashed(user_id, workspace_id, memory_id)
        return record if record is not None and record.get("deleted_at") else None

    async def list_trashed_approved_memories(self, *, user_id: str, workspace_id: str, limit: int = MAX_APPROVED_MEMORIES) -> list[dict[str, Any]]:
        page, _ = await self.list_trashed_approved_memories_page(
            user_id=user_id, workspace_id=workspace_id, limit=limit,
        )
        return page

    async def list_trashed_approved_memories_page(
        self, *, user_id: str, workspace_id: str,
        limit: int = MAX_APPROVED_MEMORIES, cursor: str | None = None,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """One trash page, newest deletion first, and the next (deleted_at, id) cursor."""
        bounded = MAX_APPROVED_MEMORIES if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else min(limit, MAX_APPROVED_MEMORIES)
        after, values = trash_after_sql(cursor)
        rows = await self._all(
            f"SELECT {self._COLUMNS} FROM claw_approved_memory "
            "WHERE user_id=? AND workspace_id=? AND deleted_at IS NOT NULL" + after
            + " ORDER BY deleted_at DESC, id DESC LIMIT ?",
            user_id, workspace_id, *values, bounded + 1,
        )
        page, next_cursor = trash_page(rows, bounded)
        return [_public_projection(row) for row in page], next_cursor

    async def trash_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        """Move one live owner-scoped row to the 30-day trash."""
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        if await self.get_approved_memory(user_id=user_id, workspace_id=workspace_id, memory_id=validated) is None:
            # Already trashed is still success; the stamp stays as first set.
            return await self.get_trashed_approved_memory(
                user_id=user_id, workspace_id=workspace_id, memory_id=validated) is not None
        await self._run(
            "UPDATE claw_approved_memory SET deleted_at=? WHERE id=? AND user_id=? AND workspace_id=? AND deleted_at IS NULL",
            _now_iso(), validated, user_id, workspace_id,
        )
        return await self.get_trashed_approved_memory(
            user_id=user_id, workspace_id=workspace_id, memory_id=validated) is not None

    async def restore_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        record = await self._including_trashed(user_id, workspace_id, validated)
        if record is None or not record.get("deleted_at") or record.get("purging_at") \
                or project_file_trash_expired(str(record["deleted_at"])):
            return False
        await self._run(
            "UPDATE claw_approved_memory SET deleted_at=NULL WHERE id=? AND user_id=? AND workspace_id=? "
            "AND deleted_at=? AND purging_at IS NULL",
            validated, user_id, workspace_id, record["deleted_at"],
        )
        return await self.get_approved_memory(
            user_id=user_id, workspace_id=workspace_id, memory_id=validated) is not None

    async def mark_approved_memory_purging(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        """Claim a trashed row for permanent deletion, or report it taken."""
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        marked_at = _now_iso()
        await self._run(
            "UPDATE claw_approved_memory SET purging_at=? WHERE id=? AND user_id=? AND workspace_id=? "
            "AND deleted_at IS NOT NULL AND purging_at IS NULL",
            marked_at, validated, user_id, workspace_id,
        )
        record = await self._including_trashed(user_id, workspace_id, validated)
        return record is not None and record.get("purging_at") == marked_at

    async def unmark_approved_memory_purging(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        await self._run(
            "UPDATE claw_approved_memory SET purging_at=NULL WHERE id=? AND user_id=? AND workspace_id=? "
            "AND purging_at IS NOT NULL",
            validated, user_id, workspace_id,
        )
        record = await self._including_trashed(user_id, workspace_id, validated)
        return record is not None and record.get("deleted_at") and not record.get("purging_at")

    async def purge_approved_memory(self, *, user_id: str, workspace_id: str, memory_id: str) -> bool:
        """Hard-delete one trashed owner-scoped row (contents are the row itself)."""
        if not user_id or not workspace_id:
            raise ApprovedMemoryError("ownership is required")
        validated = validate_memory_id(memory_id)
        if await self.get_trashed_approved_memory(
                user_id=user_id, workspace_id=workspace_id, memory_id=validated) is None:
            return False
        await self._run(
            "DELETE FROM claw_approved_memory WHERE id=? AND user_id=? AND workspace_id=? AND deleted_at IS NOT NULL",
            validated, user_id, workspace_id,
        )
        return await self._including_trashed(user_id, workspace_id, validated) is None
