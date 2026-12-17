"""One owner-scoped trash list over every 30-day trash kind.

GET /api/trash returns the signed-in owner's trashed rows in one shape,
newest deletion first. Restore and permanent delete stay on each kind's own
existing API. A store that fails for one kind is reported under ``failures``
and never turns the other kinds into a whole-request 503.
"""
from __future__ import annotations

import base64
import binascii
from datetime import datetime, timedelta, timezone
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .byok_credentials import CUSTOM_PROVIDERS
from .claw_memory_routes import _resolve_memory_workspace
from .conversation_purge import DEFAULT_RETENTION_DAYS
from .document_convert_store import MAX_DOCUMENT_JOBS_PAGE
from .history import PRODUCT_SCOPE_CHAT

# Kinds with a 30-day trash that this list collects. Meeting records (181) and
# account skills (182) have their own trash on main but are not collected yet.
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


def _positive(rows: list[dict[str, Any] | None]) -> list[dict[str, Any]]:
    return [row for row in rows if row is not None]


async def _collect_projects(request: Request, uid: str) -> list[dict[str, Any]]:
    history = getattr(request.app.state, "history_store", None)
    lister = getattr(history, "list_trashed_projects", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    rows = await lister(uid)
    return _positive([
        _item("project", getattr(row, "id", None), getattr(row, "name", None),
              getattr(row, "deleted_at", None), confirm_name=getattr(row, "name", None))
        for row in rows
    ])


async def _collect_project_files(request: Request, uid: str) -> list[dict[str, Any]]:
    history = getattr(request.app.state, "history_store", None)
    file_store = getattr(request.app.state, "project_file_store", None)
    list_live = getattr(history, "list_projects", None)
    list_trashed = getattr(history, "list_trashed_projects", None)
    list_files = getattr(file_store, "list_trashed_files", None)
    if not callable(list_live) or not callable(list_trashed) or not callable(list_files):
        raise RuntimeError("trash source unavailable")
    seen_projects: set[str] = set()
    project_ids: list[str] = []
    for lister in (list_live, list_trashed):
        for project in await lister(uid):
            project_id = getattr(project, "id", None)
            if project_id and project_id not in seen_projects:
                seen_projects.add(project_id)
                project_ids.append(project_id)
    rows: list[dict[str, Any]] = []
    for project_id in project_ids:
        for record in await list_files(uid, project_id):
            row = _item(
                "project_file", getattr(record, "id", None), getattr(record, "name", None),
                getattr(record, "deleted_at", None), project_id=getattr(record, "project_id", project_id),
            )
            if row is not None:
                rows.append(row)
    return rows


async def _collect_approved_memory(request: Request, uid: str) -> list[dict[str, Any]]:
    store = getattr(request.app.state, "approved_memory_store", None)
    lister = getattr(store, "list_trashed_approved_memories", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        raise RuntimeError("workspace unavailable")
    rows = await lister(user_id=uid, workspace_id=workspace_id)
    return _positive([
        _item("approved_memory", row.get("memory_id"), row.get("name"), row.get("deleted_at"),
              confirm_name=row.get("name"))
        for row in rows
    ])


async def _collect_byok_keys(request: Request, uid: str) -> list[dict[str, Any]]:
    store = getattr(request.app.state, "custom_credential_store", None)
    lister = getattr(store, "trashed_status", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    rows = await lister(uid)
    items: list[dict[str, Any]] = []
    for row in rows:
        provider = row.get("provider")
        if not provider:
            continue
        spec = CUSTOM_PROVIDERS.get(provider)
        title = spec.display_name if spec is not None else str(provider)
        item = _item("byok_key", provider, title, row.get("deleted_at"))
        if item is not None:
            items.append(item)
    return items


async def _collect_document_conversions(
    request: Request, uid: str,
) -> list[dict[str, Any]]:
    ledger = getattr(request.app.state, "document_convert_store", None)
    trash = getattr(ledger, "trash", None)
    ready = getattr(trash, "ready", None)
    lister = getattr(trash, "list", None)
    if not callable(ready) or not callable(lister):
        raise RuntimeError("trash source unavailable")
    if not await ready():
        return []
    listed = await lister(uid, MAX_DOCUMENT_JOBS_PAGE)
    items: list[dict[str, Any]] = []
    for job in listed.get("jobs", []) or []:
        item = _item("document_convert_job", job.get("id"), "PDF→Markdown 작업", job.get("deleted_at"))
        if item is not None:
            items.append(item)
    for entry in listed.get("items", []) or []:
        item = _item("document_convert_item", entry.get("id"),
                     entry.get("name") or "PDF→Markdown 항목", entry.get("deleted_at"))
        if item is not None:
            items.append(item)
    return items


async def _collect_calendar_appointments(request: Request, uid: str) -> list[dict[str, Any]]:
    store = getattr(request.app.state, "calendar_store", None)
    lister = getattr(store, "list_trashed_appointments", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        raise RuntimeError("workspace unavailable")
    rows = await lister(workspace_id, owner_id=uid)
    return _positive([
        _item("calendar_appointment", getattr(row, "appointment_id", None),
              getattr(row, "title", None), getattr(row, "deleted_at", None),
              confirm_name=getattr(row, "title", None))
        for row in rows
    ])


async def _collect_calendar_work_logs(request: Request, uid: str) -> list[dict[str, Any]]:
    store = getattr(request.app.state, "calendar_store", None)
    lister = getattr(store, "list_trashed_work_logs", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if not workspace_id:
        raise RuntimeError("workspace unavailable")
    rows = await lister(workspace_id, owner_id=uid)
    return _positive([
        _item("calendar_work_log", getattr(row, "log_id", None),
              getattr(row, "title", None), getattr(row, "deleted_at", None),
              confirm_name=getattr(row, "title", None))
        for row in rows
    ])


async def _collect_saved_outputs(request: Request, uid: str) -> list[dict[str, Any]]:
    store = getattr(request.app.state, "saved_output_store", None)
    lister = getattr(store, "list_trashed_outputs", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    rows = await lister(uid)
    return _positive([
        _item("saved_output", getattr(row, "id", None), getattr(row, "title", None),
              getattr(row, "deleted_at", None), project_id=getattr(row, "project_id", None),
              confirm_name=getattr(row, "title", None))
        for row in rows
    ])


async def _collect_conversations(request: Request, uid: str) -> list[dict[str, Any]]:
    history = getattr(request.app.state, "history_store", None)
    lister = getattr(history, "list_trashed_conversations", None)
    if not callable(lister):
        raise RuntimeError("trash source unavailable")
    # The store's own page, newest first: the same rows the conversation list's
    # trash view (GET /api/conversations?trashed=1) shows. Its permanent delete
    # takes the exact title, so the title is the confirm name.
    rows = await lister(uid, product_scope=PRODUCT_SCOPE_CHAT)
    return _positive([
        _item("conversation", row.get("id"), row.get("title"), row.get("deleted_at"),
              project_id=row.get("project_id"), confirm_name=row.get("title"))
        for row in rows
    ])


_COLLECTORS = {
    "project": _collect_projects,
    "project_file": _collect_project_files,
    "approved_memory": _collect_approved_memory,
    "byok_key": _collect_byok_keys,
    "document_convert_job": _collect_document_conversions,
    "document_convert_item": _collect_document_conversions,
    "calendar_appointment": _collect_calendar_appointments,
    "calendar_work_log": _collect_calendar_work_logs,
    "saved_output": _collect_saved_outputs,
    "conversation": _collect_conversations,
}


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


def _encode_cursor(item: dict[str, Any]) -> str:
    raw = json.dumps(
        [item["deleted_at"], item["type"], item["id"]], separators=(",", ":"),
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> tuple[str, str, str] | None:
    padding = "=" * (-len(token) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(token + padding).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not (isinstance(data, list) and len(data) == 3 and all(isinstance(v, str) for v in data)):
        return None
    if _parse_iso(data[0]) is None or data[1] not in TRASH_TYPES or not data[2]:
        return None
    return data[0], data[1], data[2]


def _cursor(request: Request) -> tuple[tuple[str, str, str] | None, JSONResponse | None]:
    raw = request.query_params.get("cursor")
    token = raw.strip() if isinstance(raw, str) else ""
    if not token:
        return None, None
    decoded = _decode_cursor(token)
    if decoded is None:
        return None, _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다.")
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
    cursor, verdict = _cursor(request)
    if verdict is not None:
        return verdict

    items: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    cache: dict[str, list[dict[str, Any]]] = {}
    for kind in selected:
        collector = _COLLECTORS[kind]
        try:
            if collector not in cache:
                cache[collector] = await collector(request, uid)
            found = cache[collector]
        except Exception:
            failures.append({"type": kind, "code": "trash_source_unavailable"})
            continue
        for row in found:
            if row["type"] == kind:
                items.append(row)
    items.sort(key=lambda row: (row["deleted_at"], row["type"], row["id"]), reverse=True)
    if cursor is not None:
        items = [row for row in items if (row["deleted_at"], row["type"], row["id"]) < cursor]
    page = items[:limit]
    has_more = len(items) > limit
    next_cursor = _encode_cursor(page[-1]) if has_more and page else None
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
