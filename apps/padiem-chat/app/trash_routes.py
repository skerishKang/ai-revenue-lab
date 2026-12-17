"""One owner-scoped trash list over every 30-day trash kind.

GET /api/trash returns the signed-in owner's trashed rows in one shape,
newest deletion first. Restore and permanent delete stay on each kind's own
existing API. A store that fails for one kind is reported under ``failures``
and never turns the other kinds into a whole-request 503.

Every kind is read one store page at a time with the shared (deleted_at, id)
cursor of ``trash_cursor``, the same one its own ``?trashed=1`` list takes.
The kinds are merged newest first; a kind whose page runs out is read again
from where it stopped, so a page never skips a row a store did not return yet.
The list cursor is base64url JSON ``{kind: that kind's cursor}``: the position
after the last row of each kind already handed out. A kind it does not name is
read from its newest row.
"""
from __future__ import annotations

import base64
import binascii
from collections import deque
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .account_skill_store import AccountSkillStore
from .auth_routes import auth_ready, current_user_id
from .byok_credentials import CUSTOM_PROVIDERS
from .calendar_store import trash_position as calendar_trash_position
from .claw_memory_routes import _resolve_memory_workspace
from .conversation_purge import DEFAULT_RETENTION_DAYS
from .document_convert_store import MAX_DOCUMENT_JOBS_PAGE
from .document_convert_trash import Target
from .history import PRODUCT_SCOPE_CHAT
from .history_project_cursor import PROJECT_CURSOR_MAX_CHARS
from .saved_outputs import MAX_OUTPUT_LIST
from .trash_cursor import TrashCursorError, trash_after, trash_cursor

# Kinds with a 30-day trash that this list collects.
TRASH_TYPES = (
    "project",
    "project_file",
    "approved_memory",
    "byok_key",
    "document_convert_job",
    "document_convert_item",
    "calendar_appointment",
    "calendar_work_log",
    "saved_output",
    "conversation",
    "meeting_record",
    "account_skill",
)
TRASH_PAGE = 50  # tier-limit-keep: 3 받는 쪽 한계
TRASH_MAX_PAGE = 100  # tier-limit-keep: 3 받는 쪽 한계


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status_code)


def _parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text.removesuffix("Z") + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _iso_z(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


def _item(
    kind: str,
    item_id: Any,
    title: Any,
    deleted_at: Any,
    *,
    project_id: Any = None,
    confirm_name: Any = None,
) -> dict[str, Any] | None:
    moment = _parse_iso(deleted_at)
    if moment is None or not item_id:
        return None
    expires = moment + timedelta(days=DEFAULT_RETENTION_DAYS)
    row: dict[str, Any] = {
        "type": kind,
        "id": str(item_id),
        "title": str(title or ""),
        "deleted_at": _iso_z(moment),
        "expires_at": _iso_z(expires),
    }
    if project_id:
        row["project_id"] = str(project_id)
    if confirm_name:
        row["confirm_name"] = str(confirm_name)
    return row


class _Reader:
    """The request, the owner and the owner's workspace, resolved once."""

    def __init__(self, request: Request, uid: str):
        self.request, self.uid, self.state = request, uid, request.app.state
        self._workspace: str | None = None

    def method(self, store_name: str, name: str) -> Any:
        method = getattr(getattr(self.state, store_name, None), name, None)
        if not callable(method):
            raise RuntimeError("trash source unavailable")
        return method

    async def workspace(self) -> str:
        if self._workspace is None:
            self._workspace = await _resolve_memory_workspace(self.request, self.uid) or ""
        if not self._workspace:
            raise RuntimeError("workspace unavailable")
        return self._workspace


def _entry(kind: str, deleted_at: Any, item_id: Any, title: Any, **extra: Any):
    """(item or None, the cursor after this row, sort key). A row the list cannot
    show still moves the position past itself."""
    position = trash_cursor(deleted_at, item_id)
    item = _item(kind, item_id, title, deleted_at, **extra)
    if item is None:
        return None, position, None
    return item, position, (_parse_iso(deleted_at), kind, item["id"])


async def _read_projects(reader: _Reader, size: int, cursor: str | None):
    rows, following = await reader.method("history_store", "list_trashed_projects_page")(
        reader.uid, limit=size, cursor=cursor)
    return [_entry("project", row.deleted_at, row.id, row.name, confirm_name=row.name)
            for row in rows], following


async def _read_project_files(reader: _Reader, size: int, cursor: str | None):
    rows, following = await reader.method("project_file_store", "list_trashed_owner_files_page")(
        reader.uid, limit=size, cursor=cursor)
    return [_entry("project_file", row.deleted_at, row.id, row.name, project_id=row.project_id)
            for row in rows], following


async def _read_approved_memory(reader: _Reader, size: int, cursor: str | None):
    lister = reader.method("approved_memory_store", "list_trashed_approved_memories_page")
    rows, following = await lister(
        user_id=reader.uid, workspace_id=await reader.workspace(), limit=size, cursor=cursor)
    return [_entry("approved_memory", row.get("deleted_at"), row.get("memory_id"), row.get("name"),
                   confirm_name=row.get("name")) for row in rows], following


async def _read_byok_keys(reader: _Reader, size: int, cursor: str | None):
    rows, following = await reader.method("custom_credential_store", "trashed_status_page")(
        reader.uid, limit=size, cursor=cursor)
    entries = []
    for row in rows:
        provider = row.get("provider")
        spec = CUSTOM_PROVIDERS.get(provider)
        title = spec.display_name if spec is not None else str(provider)
        entries.append(_entry("byok_key", row.get("deleted_at"), provider, title))
    return entries, following


def _conversion_reader(target: Target, kind: str):
    async def read(reader: _Reader, size: int, cursor: str | None):
        trash = getattr(getattr(reader.state, "document_convert_store", None), "trash", None)
        ready, pager = getattr(trash, "ready", None), getattr(trash, "page", None)
        if not callable(ready) or not callable(pager):
            raise RuntimeError("trash source unavailable")
        if not await ready():
            return [], None
        rows, following = await pager(target, reader.uid, min(size, MAX_DOCUMENT_JOBS_PAGE), cursor)
        if target is Target.JOB:
            return [_entry(kind, row.get("deleted_at"), row.get("id"), "PDF→Markdown 작업")
                    for row in rows], following
        return [_entry(kind, row.get("deleted_at"), row.get("id"), row.get("name") or "PDF→Markdown 항목")
                for row in rows], following
    return read


def _calendar_reader(method: str, kind: str, key: str):
    async def read(reader: _Reader, size: int, cursor: str | None):
        lister = reader.method("calendar_store", method)
        rows, following = await lister(
            await reader.workspace(), owner_id=reader.uid, limit=size, cursor=cursor)
        entries = []
        for row in rows:
            deleted_at, item_id = calendar_trash_position(row, key)
            title = getattr(row, "title", None)
            entries.append(_entry(kind, deleted_at, item_id, title, confirm_name=title))
        return entries, following
    return read


async def _read_saved_outputs(reader: _Reader, size: int, cursor: str | None):
    rows, following = await reader.method("saved_output_store", "list_trashed_outputs_page")(
        reader.uid, size, cursor)
    return [_entry("saved_output", row.deleted_at, row.id, row.title,
                   project_id=row.project_id, confirm_name=row.title) for row in rows], following


async def _read_conversations(reader: _Reader, size: int, cursor: str | None):
    # The same rows GET /api/conversations?trashed=1 pages through. Its permanent
    # delete takes the exact title, so the title is the confirm name.
    rows, following = await reader.method("history_store", "list_trashed_conversations_page")(
        reader.uid, product_scope=PRODUCT_SCOPE_CHAT, limit=size, cursor=cursor)
    return [_entry("conversation", row.get("deleted_at"), row.get("id"), row.get("title"),
                   project_id=row.get("project_id"), confirm_name=row.get("title"))
            for row in rows], following


async def _read_meetings(reader: _Reader, size: int, cursor: str | None):
    # Its permanent delete takes the exact title (#9999).
    lister = reader.method("claw_meeting_store", "list_trashed_page")
    rows, following = await lister(
        owner_id=reader.uid, workspace_id=await reader.workspace(), limit=size, cursor=cursor)
    return [_entry("meeting_record", row.get("deleted_at"), row.get("meeting_ref"), row.get("title"),
                   confirm_name=row.get("title")) for row in rows], following


async def _read_account_skills(reader: _Reader, size: int, cursor: str | None):
    # Its permanent delete takes the exact name (#10000). The page size is the
    # skill list's own bound.
    db = getattr(reader.state, "account_data_db", None)
    if db is None:
        raise RuntimeError("trash source unavailable")
    rows, following = await AccountSkillStore(db).list_trashed(
        reader.uid, page_size=min(size, MAX_OUTPUT_LIST), cursor=cursor)
    return [_entry("account_skill", row.get("deleted_at"), row.get("skill_id"), row.get("name"),
                   confirm_name=row.get("name")) for row in rows], following


_READERS = {
    "project": _read_projects,
    "project_file": _read_project_files,
    "approved_memory": _read_approved_memory,
    "byok_key": _read_byok_keys,
    "document_convert_job": _conversion_reader(Target.JOB, "document_convert_job"),
    "document_convert_item": _conversion_reader(Target.ITEM, "document_convert_item"),
    "calendar_appointment": _calendar_reader(
        "list_trashed_appointments_page", "calendar_appointment", "appointment_id"),
    "calendar_work_log": _calendar_reader("list_trashed_work_logs_page", "calendar_work_log", "log_id"),
    "saved_output": _read_saved_outputs,
    "conversation": _read_conversations,
    "meeting_record": _read_meetings,
    "account_skill": _read_account_skills,
}


class _Stream:
    """One kind read page by page from its store, in the store's own order."""

    def __init__(self, kind: str, position: str | None):
        self.kind = kind
        self.position = position  # after the last row of this kind handed out
        self._next = position
        self._rows: deque = deque()
        self._more = True

    async def head(self, reader: _Reader, size: int) -> tuple[dict[str, Any], tuple] | None:
        while True:
            while self._rows and self._rows[0][0] is None:
                self.position = self._rows.popleft()[1]
            if self._rows:
                item, _, key = self._rows[0]
                return item, key
            if not self._more:
                return None
            rows, following = await _READERS[self.kind](reader, size, self._next)
            self._rows.extend(rows)
            self._next = following
            self._more = following is not None and bool(rows)

    def take(self) -> dict[str, Any]:
        item, self.position, _ = self._rows.popleft()
        return item

    def pending(self) -> bool:
        return bool(self._rows) or self._more


def _limit(request: Request) -> tuple[int | None, JSONResponse | None]:
    raw = request.query_params.get("limit")
    if raw is None:
        return TRASH_PAGE, None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None, _error(400, "invalid_limit", "limit 은 정수여야 합니다.")
    if value < 1:
        return None, _error(400, "invalid_limit", "limit 은 1 이상이어야 합니다.")
    return min(value, TRASH_MAX_PAGE), None


def _types(request: Request) -> tuple[list[str] | None, JSONResponse | None]:
    raw = request.query_params.get("type")
    if raw is None or not raw.strip() or raw.strip() == "all":
        return list(TRASH_TYPES), None
    names = [part.strip() for part in raw.split(",") if part.strip()]
    if not names or any(name not in TRASH_TYPES for name in names):
        return None, _error(400, "invalid_type", "지원하지 않는 휴지통 종류입니다.")
    wanted = set(names)
    return [kind for kind in TRASH_TYPES if kind in wanted], None


def _encode_cursor(positions: dict[str, str]) -> str:
    raw = json.dumps(positions, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> dict[str, str] | None:
    if len(token) > PROJECT_CURSOR_MAX_CHARS * len(TRASH_TYPES):
        return None
    padding = "=" * (-len(token) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(token + padding).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(data, dict) or not data:
        return None
    for kind, position in data.items():
        if kind not in TRASH_TYPES or not isinstance(position, str):
            return None
        try:
            trash_after(position)
        except TrashCursorError:
            return None
    return data


def _cursor(request: Request) -> tuple[dict[str, str], JSONResponse | None]:
    raw = request.query_params.get("cursor")
    token = raw.strip() if isinstance(raw, str) else ""
    if not token:
        return {}, None
    decoded = _decode_cursor(token)
    if decoded is None:
        return {}, _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다.")
    return decoded, None


async def trash_collection(request: Request) -> JSONResponse:
    """GET /api/trash — one owner-scoped trash list across every kind."""
    if not auth_ready(request):
        return _error(503, "trash_unavailable", "휴지통을 현재 사용할 수 없습니다.")
    uid = current_user_id(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    limit, verdict = _limit(request)
    if verdict is not None:
        return verdict
    selected, verdict = _types(request)
    if verdict is not None:
        return verdict
    positions, verdict = _cursor(request)
    if verdict is not None:
        return verdict

    reader = _Reader(request, uid)
    streams = [_Stream(kind, positions.get(kind)) for kind in selected]
    live = list(streams)
    failures: list[dict[str, str]] = []
    page: list[dict[str, Any]] = []
    while len(page) < limit:
        heads = []
        for stream in list(live):
            try:
                head = await stream.head(reader, limit)
            except Exception:
                # The kind keeps the position it came with, so a later page
                # reads it again from there.
                live.remove(stream)
                failures.append({"type": stream.kind, "code": "trash_source_unavailable"})
                continue
            if head is not None:
                heads.append((head[1], stream))
        if not heads:
            break
        _, newest = max(heads, key=lambda pair: pair[0])
        page.append(newest.take())
    has_more = any(stream.pending() for stream in live)
    carried = {stream.kind: stream.position for stream in streams if stream.position}
    next_cursor = _encode_cursor(carried) if has_more and carried else None
    failures.sort(key=lambda failure: selected.index(failure["type"]))
    return JSONResponse(
        {
            "items": page,
            "next_cursor": next_cursor,
            "limit": limit,
            "partial": bool(failures),
            "failures": failures,
        },
        headers={"Cache-Control": "no-store"},
    )
