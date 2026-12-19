from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol

from .history import (
    ProjectCursorError as ListCursorError,
    decode_project_cursor as decode_list_cursor,
    encode_project_cursor as encode_list_cursor,
)
from .project_files import project_file_trash_expired
from .trash_cursor import trash_after_sql, trash_page

# 목록 한 페이지 크기. 전체 상한이 아니다 — 
# 더 있으면 응답의 next_cursor 로 이어 받는다 (#5882 · #5895-C). 저장 개수는
# 이 수와 무관하다.
MAX_OUTPUT_LIST = 100  # tier-limit-keep: 5 회원 기본 페이지 크기
# D1 row size 한계(약 2MB) — the storage engine's own physical bound, not a
# PADIEM ceiling. The row also carries the id, title and timestamps, so a
# content guard at exactly this number stays on the conservative side.
MAX_OUTPUT_ROW_BYTES = 2_000_000
MAX_OUTPUT_TITLE_CHARS = 100  # tier-limit-keep: 2 migration 004 title CHECK


class SavedOutputError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class SavedOutputRecord:
    id: str
    title: str
    content_text: str = field(repr=False)
    conversation_id: str | None = None
    project_id: str | None = None
    created_at: str = ""
    updated_at: str = ""
    deleted_at: str | None = None
    purging_at: str | None = None

    def summary_dict(self) -> dict[str, Any]:
        data = {
            "id": self.id,
            "title": self.title,
            "conversation_id": self.conversation_id,
            "project_id": self.project_id,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }
        if self.deleted_at:
            data["deleted_at"] = self.deleted_at
        return data

    def detail_dict(self) -> dict[str, Any]:
        return {**self.summary_dict(), "content": self.content_text}


class SavedOutputStore(Protocol):
    async def list_outputs(self, user_id: str, limit: int = MAX_OUTPUT_LIST) -> list[SavedOutputRecord]: ...
    async def list_outputs_page(
        self, user_id: str, limit: int = MAX_OUTPUT_LIST, cursor: str | None = None,
        *, max_limit: int | None = MAX_OUTPUT_LIST,
    ) -> tuple[list[SavedOutputRecord], str | None]: ...
    async def get_output(self, user_id: str, output_id: str) -> SavedOutputRecord | None: ...
    async def create_output(
        self,
        user_id: str,
        title: str,
        content: str,
        conversation_id: str | None = None,
        project_id: str | None = None,
    ) -> SavedOutputRecord: ...
    async def update_output_title(self, user_id: str, output_id: str, title: str) -> SavedOutputRecord | None: ...
    async def delete_output(self, user_id: str, output_id: str) -> bool: ...
    async def trash_output(self, user_id: str, output_id: str) -> bool: ...
    async def get_trashed_output(self, user_id: str, output_id: str) -> SavedOutputRecord | None: ...
    async def list_trashed_outputs(self, user_id: str, limit: int = MAX_OUTPUT_LIST) -> list[SavedOutputRecord]: ...
    async def list_trashed_outputs_page(self, user_id: str, limit: int = MAX_OUTPUT_LIST, cursor: str | None = None) -> tuple[list[SavedOutputRecord], str | None]: ...
    async def restore_output(self, user_id: str, output_id: str) -> bool: ...
    async def mark_output_purging(self, user_id: str, output_id: str) -> bool: ...
    async def unmark_output_purging(self, user_id: str, output_id: str, *, purging_at: str | None = None) -> bool: ...
    async def purge_output(self, user_id: str, output_id: str) -> bool: ...


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _output_id() -> str:
    return "out_" + uuid.uuid4().hex


def validate_output_id(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("output_id 형식이 올바르지 않습니다.")
    text = value.strip()
    if len(text) != 36 or not text.startswith("out_"):
        raise ValueError("output_id 형식이 올바르지 않습니다.")
    if any(ch not in "0123456789abcdef" for ch in text[4:]):
        raise ValueError("output_id 형식이 올바르지 않습니다.")
    return text


def validate_output_title(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("저장한 답변 제목 형식이 올바르지 않습니다.")
    title = " ".join(value.split())
    if not 1 <= len(title) <= MAX_OUTPUT_TITLE_CHARS:
        raise ValueError("저장한 답변 제목은 1자 이상 100자 이하로 입력해 주세요.")
    return title


def validate_output_content(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("저장할 답변 형식이 올바르지 않습니다.")
    content = value.strip()
    # #5895-C: no character ceiling. A saved answer is the answer the owner
    # already received, so the store must not shrink it (see #6054, which
    # removed the PADIEM output size ceiling). The storage layer's own row
    # bound is the only real limit here.
    if not content:
        raise ValueError("저장할 답변을 입력해 주세요.")
    if len(content.encode("utf-8")) > MAX_OUTPUT_ROW_BYTES:
        raise ValueError("답변이 너무 커서 저장할 수 없어요. 파일로 내려받아 주세요.")
    if "\x00" in content:
        raise ValueError("저장할 답변에 지원하지 않는 문자가 있습니다.")
    return content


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
    out: list[dict[str, Any]] = []
    for row in rows:
        converted = _row_to_dict(row)
        if converted is not None:
            out.append(converted)
    return out


def _changed_row_count(result: Any) -> int | None:
    meta = result.get("meta") if isinstance(result, dict) else getattr(result, "meta", None)
    changes = meta.get("changes") if isinstance(meta, dict) else getattr(meta, "changes", None)
    if isinstance(changes, bool) or not isinstance(changes, int) or changes < 0:
        return None
    return changes


def _from_row(row: dict[str, Any]) -> SavedOutputRecord:
    return SavedOutputRecord(
        id=str(row.get("id", "")),
        title=str(row.get("title", "")),
        content_text=str(row.get("content_text", "")),
        conversation_id=str(row.get("conversation_id")) if row.get("conversation_id") is not None else None,
        project_id=str(row.get("project_id")) if row.get("project_id") is not None else None,
        created_at=str(row.get("created_at", "")),
        updated_at=str(row.get("updated_at", "")),
        deleted_at=str(row.get("deleted_at")) if row.get("deleted_at") is not None else None,
        purging_at=str(row.get("purging_at")) if row.get("purging_at") is not None else None,
    )


class D1SavedOutputStore:
    """Owner-scoped D1 Saved Outputs store. Dynamic values always use binds."""

    def __init__(self, db: Any):
        if db is None:
            raise ValueError("D1 binding is required")
        self.db = db
        self._trash_columns: bool | None = None

    async def _has_trash_columns(self) -> bool:
        # #9911: discovered like the BYOK trash columns so a database that
        # has not taken migration 180 keeps today's hard delete and never
        # reads a column that is not there.
        if self._trash_columns is None:
            try:
                rows = await self._all("PRAGMA table_info(saved_outputs)")
                names = {row.get("name") for row in rows}
                self._trash_columns = {"deleted_at", "purging_at"} <= names
            except Exception:
                self._trash_columns = False
        return self._trash_columns

    async def _live_clause(self) -> str:
        return " AND deleted_at IS NULL" if await self._has_trash_columns() else ""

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

    async def list_outputs(self, user_id: str, limit: int = MAX_OUTPUT_LIST) -> list[SavedOutputRecord]:
        """첫 페이지. 예전 호출자는 이대로 100건을 받는다."""

        page, _ = await self.list_outputs_page(user_id, limit=limit)
        return page

    async def list_outputs_page(
        self, user_id: str, limit: int = MAX_OUTPUT_LIST, cursor: str | None = None,
        *, max_limit: int | None = MAX_OUTPUT_LIST,
    ) -> tuple[list[SavedOutputRecord], str | None]:
        """최근 순 한 페이지와 다음 위치(없으면 None).

        정렬은 지금 목록과 같은 최근 수정 시각 내림차순이고, 같은 시각은 id 로
        동점을 끊는다. 계정 조건은 이어 받기에서도 똑같이 들어간다.
        """

        bounded = MAX_OUTPUT_LIST if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else limit
        if max_limit is not None:
            bounded = min(bounded, max_limit)
        where = "user_id=?" + await self._live_clause()
        params: list[Any] = [user_id]
        if cursor is not None:
            updated_at, output_id = decode_list_cursor(cursor)
            where += " AND (updated_at < ? OR (updated_at = ? AND id < ?))"
            params.extend([updated_at, updated_at, output_id])
        rows = await self._all(
            "SELECT id, title, '' AS content_text, conversation_id, project_id, created_at, updated_at "
            f"FROM saved_outputs WHERE {where} ORDER BY updated_at DESC, id DESC LIMIT ?",
            *params, bounded + 1,
        )
        page = rows[:bounded]
        next_cursor = None
        if len(rows) > bounded and page:
            last = page[-1]
            next_cursor = encode_list_cursor(str(last["updated_at"]), str(last["id"]))
        return [_from_row(row) for row in page], next_cursor

    async def get_output(self, user_id: str, output_id: str) -> SavedOutputRecord | None:
        row = await self._first(
            "SELECT id, title, content_text, conversation_id, project_id, created_at, updated_at "
            f"FROM saved_outputs WHERE id=? AND user_id=?{await self._live_clause()}",
            output_id, user_id,
        )
        return _from_row(row) if row else None

    async def create_output(
        self,
        user_id: str,
        title: str,
        content: str,
        conversation_id: str | None = None,
        project_id: str | None = None,
    ) -> SavedOutputRecord:
        clean_title = validate_output_title(title)
        clean_content = validate_output_content(content)
        oid = _output_id()
        now = _now_iso()
        await self._run(
            "INSERT INTO saved_outputs (id, user_id, conversation_id, project_id, title, content_text, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            oid, user_id, conversation_id, project_id, clean_title, clean_content, now, now,
        )
        return SavedOutputRecord(
            id=oid,
            title=clean_title,
            content_text=clean_content,
            conversation_id=conversation_id,
            project_id=project_id,
            created_at=now,
            updated_at=now,
        )

    async def update_output_title(self, user_id: str, output_id: str, title: str) -> SavedOutputRecord | None:
        current = await self.get_output(user_id, output_id)
        if current is None:
            return None
        clean_title = validate_output_title(title)
        now = _now_iso()
        await self._run(
            "UPDATE saved_outputs SET title=?, updated_at=? WHERE id=? AND user_id=?"
            + await self._live_clause(),
            clean_title, now, output_id, user_id,
        )
        return SavedOutputRecord(
            id=current.id,
            title=clean_title,
            content_text=current.content_text,
            conversation_id=current.conversation_id,
            project_id=current.project_id,
            created_at=current.created_at,
            updated_at=now,
        )

    async def delete_output(self, user_id: str, output_id: str) -> bool:
        existing = await self.get_output(user_id, output_id)
        if existing is None:
            return False
        await self._run("DELETE FROM saved_outputs WHERE id=? AND user_id=?", output_id, user_id)
        return True

    async def trash_output(self, user_id: str, output_id: str) -> bool:
        if not await self._has_trash_columns():
            return await self.delete_output(user_id, output_id)
        existing = await self.get_output(user_id, output_id)
        if existing is None:
            return False
        await self._run(
            "UPDATE saved_outputs SET deleted_at=? WHERE id=? AND user_id=? AND deleted_at IS NULL",
            _now_iso(), output_id, user_id,
        )
        return True

    async def get_trashed_output(self, user_id: str, output_id: str) -> SavedOutputRecord | None:
        if not await self._has_trash_columns():
            return None
        row = await self._first(
            "SELECT id, title, content_text, conversation_id, project_id, created_at, updated_at, "
            "deleted_at, purging_at FROM saved_outputs "
            "WHERE id=? AND user_id=? AND deleted_at IS NOT NULL",
            output_id, user_id,
        )
        return _from_row(row) if row else None

    async def list_trashed_outputs(self, user_id: str, limit: int = MAX_OUTPUT_LIST) -> list[SavedOutputRecord]:
        page, _ = await self.list_trashed_outputs_page(user_id, limit)
        return page

    async def list_trashed_outputs_page(
        self, user_id: str, limit: int = MAX_OUTPUT_LIST, cursor: str | None = None,
    ) -> tuple[list[SavedOutputRecord], str | None]:
        """One trash page, newest deletion first, and the next (deleted_at, id) cursor."""
        if not await self._has_trash_columns():
            return [], None
        bounded = MAX_OUTPUT_LIST if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 else limit
        after, values = trash_after_sql(cursor)
        rows = await self._all(
            "SELECT id, title, '' AS content_text, conversation_id, project_id, created_at, updated_at, "
            "deleted_at, purging_at FROM saved_outputs "
            "WHERE user_id=? AND deleted_at IS NOT NULL" + after
            + " ORDER BY deleted_at DESC, id DESC LIMIT ?",
            user_id, *values, bounded + 1,
        )
        page, next_cursor = trash_page(rows, bounded)
        return [_from_row(row) for row in page], next_cursor

    async def restore_output(self, user_id: str, output_id: str) -> bool:
        if not await self._has_trash_columns():
            return False
        record = await self.get_trashed_output(user_id, output_id)
        if record is None or record.purging_at or project_file_trash_expired(record.deleted_at):
            return False
        await self._run(
            "UPDATE saved_outputs SET deleted_at=NULL WHERE id=? AND user_id=? "
            "AND deleted_at=? AND purging_at IS NULL",
            output_id, user_id, record.deleted_at,
        )
        return await self.get_output(user_id, output_id) is not None

    async def mark_output_purging(self, user_id: str, output_id: str) -> bool:
        if not await self._has_trash_columns():
            return False
        marked_at = _now_iso()
        result = await self._run(
            "UPDATE saved_outputs SET purging_at=? WHERE id=? AND user_id=? "
            "AND deleted_at IS NOT NULL AND purging_at IS NULL",
            marked_at, output_id, user_id,
        )
        changed = _changed_row_count(result)
        if changed is not None:
            return changed == 1
        record = await self.get_trashed_output(user_id, output_id)
        return record is not None and record.purging_at == marked_at

    async def unmark_output_purging(self, user_id: str, output_id: str, *, purging_at: str | None = None) -> bool:
        if not await self._has_trash_columns():
            return False
        if purging_at is None:
            await self._run(
                "UPDATE saved_outputs SET purging_at=NULL WHERE id=? AND user_id=? "
                "AND purging_at IS NOT NULL",
                output_id, user_id,
            )
        else:
            await self._run(
                "UPDATE saved_outputs SET purging_at=NULL WHERE id=? AND user_id=? "
                "AND purging_at=?",
                output_id, user_id, purging_at,
            )
        record = await self.get_trashed_output(user_id, output_id)
        return record is not None and not record.purging_at

    async def purge_output(self, user_id: str, output_id: str) -> bool:
        if not await self._has_trash_columns():
            return await self.delete_output(user_id, output_id)
        if await self.get_trashed_output(user_id, output_id) is None:
            return False
        await self._run(
            "DELETE FROM saved_outputs WHERE id=? AND user_id=? AND deleted_at IS NOT NULL",
            output_id, user_id,
        )
        return await self.get_trashed_output(user_id, output_id) is None
