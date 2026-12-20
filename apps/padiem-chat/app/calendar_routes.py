"""#2834 Phase A Native Padiem Calendar HTTP routes.

Provides bounded, owner/workspace-scoped calendar endpoints:
- GET /api/calendar/today — today view projection for explicit timezone
- GET /api/calendar/upcoming — upcoming appointments and deadlines
- GET /api/calendar/items — date range projection (Day/Week/Month backend reuse)
- GET /api/calendar/items/{calendar_item_id} — bounded item detail and trusted link-backs
- POST /api/calendar/work-logs — record native daily work log
- GET /api/calendar/work-logs — list native work logs
- POST /api/calendar/appointments — record native appointment (date-only, all-day, timed)
- GET /api/calendar/appointments — list native appointments

Authority invariants:
- Reuses existing B62 owner/workspace identity pattern (_require_owner, _resolve_memory_workspace).
- Caller-supplied owner/tenant fields are forbidden.
- Anonymous callers cannot access or mutate calendar data (401 unauthorized).
- Server-local timezone inference is strictly prohibited (400 if timezone missing/invalid).
- Zero raw user ids, provider accounts, credentials, or secrets in projections.
- Zero external calendar provider calls (EXTERNAL_PROVIDER_CALLS=0).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from dataclasses import replace
import json
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .calendar_contracts import (
    AppointmentType,
    CalendarAppointment,
    CalendarContractError,
    CalendarWorkLog,
    parse_date,
    validate_timezone,
)
from .calendar_projection import (
    build_item_detail_projection,
    build_range_projection,
    build_today_projection,
    build_upcoming_projection,
    project_appointment,
    project_work_log,
)
from .calendar_store import CalendarStore
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .claw_memory_routes import _require_owner, _resolve_memory_workspace
from .purge_marker import release_stale_marker, unmark_after_failure
from .project_files import project_file_trash_expired
from .swallowed_failure_log import log_swallowed_failure
from .trash_cursor import TrashCursorError

_LOG = logging.getLogger(__name__)

MAX_CALENDAR_BODY_BYTES = 64 * 1024  # 64 KiB
_MAX_HTTP_LIMIT = 100

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

_FORBIDDEN_OWNER_KEYS = frozenset(
    {
        "user_id",
        "owner",
        "owner_id",
        "tenant_id",
        "tenant",
        "workspace_id",
        "workspace",
    }
)


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
        headers=_NO_STORE_HEADERS,
    )


def _get_calendar_store(request: Request) -> CalendarStore | None:
    return getattr(request.app.state, "calendar_store", None)


def _trash_iso_text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return str(value)


def _trashed_item(projected: dict[str, Any], record: Any) -> dict[str, Any]:
    projected["deleted_at"] = _trash_iso_text(getattr(record, "deleted_at", None))
    if getattr(record, "purging_at", None) is not None:
        projected["purging_at"] = _trash_iso_text(record.purging_at)
    return projected


def _trash_cursor(request: Request) -> str | None:
    return (request.query_params.get("cursor") or "").strip() or None


def _bounded_limit(request: Request, default: int = 20) -> int | JSONResponse:
    raw = request.query_params.get("limit")
    if raw is None:
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return _error(400, "invalid_limit", "limit must be an integer")
    if val < 1:
        return _error(400, "invalid_limit", "limit must be at least 1")
    return min(val, _MAX_HTTP_LIMIT)


async def _read_json_body(request: Request) -> dict[str, Any] | JSONResponse:
    content_type = (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다.")
    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_CALENDAR_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        return _error(413, "request_too_large", "요청 크기가 너무 큽니다.")
    if not raw_body:
        return _error(400, "empty_request_body", "요청 본문이 비어 있습니다.")
    try:
        data = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return _error(400, "invalid_json", "유효한 JSON 형식이 아닙니다.")
    if not isinstance(data, dict):
        return _error(400, "invalid_payload", "요청 데이터는 객체여야 합니다.")

    forbidden = _FORBIDDEN_OWNER_KEYS.intersection(data.keys())
    if forbidden:
        return _error(
            400,
            "forbidden_ownership_override",
            f"요청 본문에 소유권 필드를 지정할 수 없습니다: {', '.join(sorted(forbidden))}",
        )
    return data


async def calendar_today(request: Request) -> JSONResponse:
    """GET /api/calendar/today — returns today's items for explicit timezone."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    tz_param = request.query_params.get("timezone")
    if not tz_param:
        return _error(
            400,
            "timezone_required",
            "명시적 timezone 파라미터가 필요합니다. 서버 로컬 시간대 추론은 허용되지 않습니다.",
        )
    try:
        validate_timezone(tz_param)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    limit_val = _bounded_limit(request, default=100)
    if isinstance(limit_val, JSONResponse):
        return limit_val

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)
    history_store = getattr(request.app.state, "history_store", None)
    automation_store = getattr(request.app.state, "claw_automation_store", None)

    try:
        projection = await build_today_projection(
            workspace_id=workspace_id,
            tz_name=tz_param,
            calendar_store=store,
                        history_store=history_store,
            automation_store=automation_store,
            user_id=uid,
            limit=limit_val,
        )
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_today", exc=exc)
        return _error(500, "projection_failed", "오늘 캘린더를 생성하지 못했습니다.")

    return JSONResponse(
        {"ok": True, "projection": projection},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_upcoming(request: Request) -> JSONResponse:
    """GET /api/calendar/upcoming — returns future appointments and deadlines."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    tz_param = request.query_params.get("timezone")
    if not tz_param:
        return _error(
            400,
            "timezone_required",
            "명시적 timezone 파라미터가 필요합니다. 서버 로컬 시간대 추론은 허용되지 않습니다.",
        )
    try:
        validate_timezone(tz_param)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    limit_val = _bounded_limit(request, default=20)
    if isinstance(limit_val, JSONResponse):
        return limit_val

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)

    try:
        projection = await build_upcoming_projection(
            workspace_id=workspace_id,
            tz_name=tz_param,
            calendar_store=store,
                        user_id=uid,
            limit=limit_val,
        )
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_upcoming", exc=exc)
        return _error(500, "projection_failed", "다가오는 일정을 조회하지 못했습니다.")

    return JSONResponse(
        {"ok": True, "projection": projection},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_items(request: Request) -> JSONResponse:
    """GET /api/calendar/items — returns items in date range for explicit timezone."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    tz_param = request.query_params.get("timezone")
    if not tz_param:
        return _error(
            400,
            "timezone_required",
            "명시적 timezone 파라미터가 필요합니다. 서버 로컬 시간대 추론은 허용되지 않습니다.",
        )
    try:
        validate_timezone(tz_param)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    start_param = request.query_params.get("start_date")
    end_param = request.query_params.get("end_date")
    if not start_param or not end_param:
        return _error(
            400, "date_range_required", "start_date와 end_date 파라미터가 필요합니다 (YYYY-MM-DD)."
        )

    try:
        start_d = parse_date(start_param, "start_date")
        end_d = parse_date(end_param, "end_date")
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    limit_val = _bounded_limit(request, default=100)
    if isinstance(limit_val, JSONResponse):
        return limit_val

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)
    history_store = getattr(request.app.state, "history_store", None)
    automation_store = getattr(request.app.state, "claw_automation_store", None)

    try:
        projection = await build_range_projection(
            workspace_id=workspace_id,
            start_date=start_d,
            end_date=end_d,
            tz_name=tz_param,
            calendar_store=store,
                        history_store=history_store,
            automation_store=automation_store,
            user_id=uid,
            limit=limit_val,
        )
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_items", exc=exc)
        return _error(500, "projection_failed", "캘린더 항목 범위를 조회하지 못했습니다.")

    return JSONResponse(
        {"ok": True, "projection": projection},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_item_detail(request: Request) -> JSONResponse:
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    tz_param = request.query_params.get("timezone")
    if not tz_param:
        return _error(
            400,
            "timezone_required",
            "명시적 timezone 파라미터가 필요합니다. 서버 로컬 시간대 추론은 허용되지 않습니다.",
        )
    try:
        validate_timezone(tz_param)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    calendar_item_id = request.path_params.get("calendar_item_id", "")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)
    history_store = getattr(request.app.state, "history_store", None)
    automation_store = getattr(request.app.state, "claw_automation_store", None)

    try:
        detail = await build_item_detail_projection(
            calendar_item_id=calendar_item_id,
            workspace_id=workspace_id,
            tz_name=tz_param,
            calendar_store=store,
                        history_store=history_store,
            automation_store=automation_store,
            user_id=uid,
        )
    except CalendarContractError as exc:
        if exc.code == "calendar_item_not_found":
            return _error(404, "calendar_item_not_found", "캘린더 항목을 찾을 수 없습니다.")
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_item_detail", exc=exc)
        return _error(500, "detail_read_failed", "캘린더 항목 상세를 불러오지 못했습니다.")

    return JSONResponse(
        {"ok": True, "detail": detail},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_work_logs_create(request: Request) -> JSONResponse:
    """POST /api/calendar/work-logs — create a native daily work log entry."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    body = await _read_json_body(request)
    if isinstance(body, JSONResponse):
        return body

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)

    try:
        log = CalendarWorkLog.create(
            workspace_id=workspace_id,
            owner_id=uid,
            date_val=body.get("date"),
            title=body.get("title", ""),
            content=body.get("content"),
        )
        saved = await store.add_work_log(log)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_work_logs_create", exc=exc)
        return _error(500, "work_log_creation_failed", "업무 기록 생성에 실패했습니다.")

    return JSONResponse(
        {"ok": True, "work_log": project_work_log(saved).safe_dict()},
        status_code=201,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_work_logs_list(request: Request) -> JSONResponse:
    """GET /api/calendar/work-logs — list native work logs for current workspace."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)

    start_param = request.query_params.get("start_date")
    end_param = request.query_params.get("end_date")
    start_d: date | None = None
    end_d: date | None = None
    try:
        if start_param:
            start_d = parse_date(start_param, "start_date")
        if end_param:
            end_d = parse_date(end_param, "end_date")
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    limit_val = _bounded_limit(request, default=50)
    if isinstance(limit_val, JSONResponse):
        return limit_val

    if request.query_params.get("trashed") == "1":
        # #9911: one trash page on the shared (deleted_at, id) trash cursor.
        list_trashed = getattr(store, "list_trashed_work_logs_page", None)
        if not callable(list_trashed):
            return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")
        try:
            trashed_logs, next_cursor = await list_trashed(
                workspace_id, owner_id=uid, limit=limit_val, cursor=_trash_cursor(request))
        except TrashCursorError:
            return _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다.")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="calendar_routes", stage="calendar_work_logs_list_trashed", exc=exc)
            return _error(500, "work_log_list_failed", "업무 기록 목록 조회에 실패했습니다.")
        return JSONResponse(
            {"ok": True, "trashed": True, "items": [
                _trashed_item(project_work_log(entry).safe_dict(), entry)
                for entry in trashed_logs
            ], "next_cursor": next_cursor},
            status_code=200,
            headers=_NO_STORE_HEADERS,
        )
    try:
        # #2952: the caller is the owner of every row this returns. The workspace
        # is the tenant, so it alone must never be the read scope.
        logs = await store.list_work_logs(
            workspace_id,
            owner_id=uid,
            start_date=start_d,
            end_date=end_d,
            limit=limit_val,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_work_logs_list", exc=exc)
        return _error(500, "work_log_list_failed", "업무 기록 목록 조회에 실패했습니다.")

    return JSONResponse(
        {"ok": True, "items": [project_work_log(l).safe_dict() for l in logs]},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_appointments_create(request: Request) -> JSONResponse:
    """POST /api/calendar/appointments — create a native appointment."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    body = await _read_json_body(request)
    if isinstance(body, JSONResponse):
        return body

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)

    try:
        apt = CalendarAppointment.create(
            workspace_id=workspace_id,
            owner_id=uid,
            appointment_type=body.get("appointment_type", ""),
            title=body.get("title", ""),
            description=body.get("description"),
            date_val=body.get("date"),
            start_at=body.get("start_at"),
            end_at=body.get("end_at"),
            tz_name=body.get("timezone"),
            reminder_minutes=body.get("reminder_minutes"),
        )
        saved = await store.add_appointment(apt)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_appointments_create", exc=exc)
        return _error(500, "appointment_creation_failed", "일정 생성에 실패했습니다.")

    return JSONResponse(
        {"ok": True, "appointment": project_appointment(saved).safe_dict()},
        status_code=201,
        headers=_NO_STORE_HEADERS,
    )


async def calendar_appointments_list(request: Request) -> JSONResponse:
    """GET /api/calendar/appointments — list native appointments for current workspace."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")

    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")

    workspace_id = await _resolve_memory_workspace(request, uid)

    start_param = request.query_params.get("start_date")
    end_param = request.query_params.get("end_date")
    start_d: date | None = None
    end_d: date | None = None
    try:
        if start_param:
            start_d = parse_date(start_param, "start_date")
        if end_param:
            end_d = parse_date(end_param, "end_date")
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)

    limit_val = _bounded_limit(request, default=50)
    if isinstance(limit_val, JSONResponse):
        return limit_val

    if request.query_params.get("trashed") == "1":
        # #9911: one trash page on the shared (deleted_at, id) trash cursor.
        list_trashed = getattr(store, "list_trashed_appointments_page", None)
        if not callable(list_trashed):
            return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")
        try:
            trashed_apts, next_cursor = await list_trashed(
                workspace_id, owner_id=uid, limit=limit_val, cursor=_trash_cursor(request))
        except TrashCursorError:
            return _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다.")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="calendar_routes", stage="calendar_appointments_list_trashed", exc=exc)
            return _error(500, "appointment_list_failed", "일정 목록 조회에 실패했습니다.")
        return JSONResponse(
            {"ok": True, "trashed": True, "items": [
                _trashed_item(project_appointment(entry).safe_dict(), entry)
                for entry in trashed_apts
            ], "next_cursor": next_cursor},
            status_code=200,
            headers=_NO_STORE_HEADERS,
        )
    try:
        apts = await store.list_appointments(
            workspace_id,
            owner_id=uid,
            start_date=start_d,
            end_date=end_d,
            limit=limit_val,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_appointments_list", exc=exc)
        return _error(500, "appointment_list_failed", "일정 목록 조회에 실패했습니다.")

    return JSONResponse(
        {"ok": True, "items": [project_appointment(a).safe_dict() for a in apts]},
        status_code=200,
        headers=_NO_STORE_HEADERS,
    )

async def calendar_appointment_manage(request: Request) -> JSONResponse:
    """Bounded native appointment update or delete. Never trusts a supplied workspace."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    appointment_id = request.path_params.get("appointment_id", "")
    try:
        existing = await store.get_appointment(
            workspace_id, appointment_id, owner_id=uid
        )
        if existing is None or existing.owner_id != uid:
            return _error(404, "appointment_not_found", "Appointment not found")
        if request.method == "DELETE":
            trash_fn = getattr(store, "trash_appointment", None)
            if not callable(trash_fn):
                # #9911: a store without the trash move answers 503; never fall back to a hard delete.
                return _error(503, "calendar_trash_unavailable", "휴지통을 사용할 수 없습니다.")
            await trash_fn(workspace_id, uid, appointment_id)
            return JSONResponse(
                {"ok": True, "deleted": True, "appointment_id": appointment_id, "trashed": True},
                headers=_NO_STORE_HEADERS,
            )
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        replacement = CalendarAppointment.create(
            workspace_id=workspace_id, owner_id=uid,
            appointment_id=existing.appointment_id,
            appointment_type=body.get("appointment_type", existing.appointment_type.value),
            title=body.get("title", existing.title),
            description=body.get("description", existing.description),
            date_val=body.get("date", existing.date.isoformat()),
            start_at=body.get("start_at", existing.start_at.isoformat() if existing.start_at else None),
            end_at=body.get("end_at", existing.end_at.isoformat() if existing.end_at else None),
            tz_name=body.get("timezone", existing.timezone),
            reminder_minutes=body.get("reminder_minutes", existing.reminder_minutes),
        )
        updated = replace(replacement, created_at=existing.created_at,
                          updated_at=datetime.now(timezone.utc).replace(microsecond=0),
                          completed_at=existing.completed_at)
        saved = await store.update_appointment(updated)
        return JSONResponse({"ok": True, "appointment": project_appointment(saved).safe_dict()}, headers=_NO_STORE_HEADERS)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_appointment_manage", exc=exc)
        return _error(500, "appointment_mutation_failed", "Unable to change appointment")


async def calendar_work_log_manage(request: Request) -> JSONResponse:
    """Bounded native work-log update or delete; owner and workspace checked before write."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    log_id = request.path_params.get("log_id", "")
    try:
        existing = await store.get_work_log(workspace_id, log_id, owner_id=uid)
        if existing is None or existing.owner_id != uid:
            return _error(404, "work_log_not_found", "Work log not found")
        if request.method == "DELETE":
            trash_fn = getattr(store, "trash_work_log", None)
            if not callable(trash_fn):
                # #9911: a store without the trash move answers 503; never fall back to a hard delete.
                return _error(503, "calendar_trash_unavailable", "휴지통을 사용할 수 없습니다.")
            await trash_fn(workspace_id, uid, log_id)
            return JSONResponse(
                {"ok": True, "deleted": True, "log_id": log_id, "trashed": True},
                headers=_NO_STORE_HEADERS,
            )
        body = await _read_json_body(request)
        if isinstance(body, JSONResponse):
            return body
        replacement = CalendarWorkLog.create(
            workspace_id=workspace_id, owner_id=uid, log_id=existing.log_id,
            date_val=body.get("date", existing.date.isoformat()),
            title=body.get("title", existing.title),
            content=body.get("content", existing.content),
        )
        updated = replace(replacement, created_at=existing.created_at,
                          updated_at=datetime.now(timezone.utc).replace(microsecond=0),
                          completed_at=existing.completed_at)
        saved = await store.update_work_log(updated)
        return JSONResponse({"ok": True, "work_log": project_work_log(saved).safe_dict()}, headers=_NO_STORE_HEADERS)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_work_log_manage", exc=exc)
        return _error(500, "work_log_mutation_failed", "Unable to change work log")


async def _calendar_completion(request: Request, *, kind: str) -> JSONResponse:
    """Set or clear one owned item's completed_at from its schedule card.

    Another owner's existing item is 403; a missing item is 404.
    """
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "로그인이 필요합니다.")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")
    if kind == "appointment":
        item_id = request.path_params.get("appointment_id", "")
        find_owner = getattr(store, "find_appointment_owner", None)
        set_completed = getattr(store, "set_appointment_completed", None)
        not_found_code = "appointment_not_found"
    else:
        item_id = request.path_params.get("log_id", "")
        find_owner = getattr(store, "find_work_log_owner", None)
        set_completed = getattr(store, "set_work_log_completed", None)
        not_found_code = "work_log_not_found"
    if not callable(find_owner) or not callable(set_completed):
        return _error(503, "calendar_store_unavailable", "캘린더 저장소를 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    body = await _read_json_body(request)
    if isinstance(body, JSONResponse):
        return body
    if type(body.get("completed")) is not bool:
        return _error(400, "invalid_completed", "completed는 true 또는 false여야 합니다.")
    try:
        owner = await find_owner(workspace_id, item_id)
        if owner is None:
            return _error(404, not_found_code, "캘린더 항목을 찾을 수 없습니다.")
        if owner != uid:
            return _error(403, "calendar_item_forbidden", "본인 일정만 완료할 수 있습니다.")
        now = datetime.now(timezone.utc).replace(microsecond=0)
        saved = await set_completed(
            workspace_id, uid, item_id,
            now if body["completed"] else None, now=now,
        )
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="calendar_completion", exc=exc)
        return _error(500, "completion_mutation_failed", "완료 상태를 저장하지 못했습니다.")
    if saved is None:
        return _error(404, not_found_code, "캘린더 항목을 찾을 수 없습니다.")
    if kind == "appointment":
        payload: dict[str, Any] = {"ok": True, "appointment": project_appointment(saved).safe_dict()}
    else:
        payload = {"ok": True, "work_log": project_work_log(saved).safe_dict()}
    return JSONResponse(payload, headers=_NO_STORE_HEADERS)


async def calendar_appointment_restore(request: Request) -> JSONResponse:
    """POST /api/calendar/appointments/{appointment_id}/restore — undo one trash move."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    appointment_id = request.path_params.get("appointment_id", "")
    get_trashed = getattr(store, "get_trashed_appointment", None)
    restore_fn = getattr(store, "restore_appointment", None)
    unmark_fn = getattr(store, "unmark_appointment_purging", None)
    if not callable(get_trashed) or not callable(restore_fn):
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    try:
        record = await get_trashed(workspace_id, appointment_id, owner_id=uid)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="appointment_restore_get_trashed", exc=exc)
        return _error(500, "appointment_mutation_failed", "Unable to restore appointment")
    if record is None:
        return _error(404, "appointment_not_found", "Appointment not found")
    if getattr(record, "purging_at", None) is not None and not await release_stale_marker(
            record.purging_at, unmark_fn, workspace_id, uid, appointment_id,
            purging_at=record.purging_at,
            event="calendar_routes", stage="appointment_restore_release_stale_marker"):
        return _error(409, "appointment_purge_in_progress", "Appointment is being deleted")
    if project_file_trash_expired(_trash_iso_text(record.deleted_at)):
        return _error(409, "appointment_trash_expired", "Trash retention has ended")
    try:
        restored = await restore_fn(workspace_id, uid, appointment_id)
        saved = await store.get_appointment(workspace_id, appointment_id, owner_id=uid) if restored else None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="appointment_restore", exc=exc)
        return _error(500, "appointment_mutation_failed", "Unable to restore appointment")
    if restored is not True or saved is None:
        return _error(404, "appointment_not_found", "Appointment not found")
    return JSONResponse(
        {"ok": True, "restored": True, "appointment_id": appointment_id,
         "appointment": project_appointment(saved).safe_dict()},
        headers=_NO_STORE_HEADERS,
    )


async def calendar_appointment_permanent_delete(request: Request) -> JSONResponse:
    """DELETE /api/calendar/appointments/{appointment_id}/permanent — erase one trashed item."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    appointment_id = request.path_params.get("appointment_id", "")
    get_trashed = getattr(store, "get_trashed_appointment", None)
    mark_fn = getattr(store, "mark_appointment_purging", None)
    unmark_fn = getattr(store, "unmark_appointment_purging", None)
    purge_fn = getattr(store, "purge_appointment", None)
    if not callable(get_trashed) or not callable(mark_fn) or not callable(purge_fn):
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    try:
        record = await get_trashed(workspace_id, appointment_id, owner_id=uid)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes",
            stage="appointment_permanent_delete_get_trashed", exc=exc)
        return _error(500, "appointment_mutation_failed", "Unable to delete appointment")
    if record is None:
        return _error(404, "appointment_not_found", "Appointment not found")
    if getattr(record, "purging_at", None) is not None and not await release_stale_marker(
            record.purging_at, unmark_fn, workspace_id, uid, appointment_id,
            purging_at=record.purging_at,
            event="calendar_routes", stage="appointment_permanent_delete_release_stale_marker"):
        return _error(409, "appointment_purge_in_progress", "Appointment is being deleted")
    body = await _read_json_body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("name"), str) or body["name"] != record.title:
        return _error(400, "appointment_name_confirmation_failed", "Appointment title does not match")
    marked = False
    marked_at = None
    try:
        claimed = await mark_fn(workspace_id, uid, appointment_id)
        if claimed is not True:
            return _error(409, "appointment_purge_in_progress", "Appointment is being deleted")
        marked = True
        refreshed = await get_trashed(workspace_id, appointment_id, owner_id=uid)
        if refreshed is not None:
            marked_at = getattr(refreshed, "purging_at", None)
        purged = await purge_fn(workspace_id, uid, appointment_id)
    except Exception:
        if marked:
            await unmark_after_failure(
                unmark_fn, workspace_id, uid, appointment_id, purging_at=marked_at,
                event="calendar_routes", stage="appointment_permanent_delete_unmark_after_error")
        return _error(503, "appointment_mutation_failed", "Unable to delete appointment")
    if purged is not True:
        await unmark_after_failure(
            unmark_fn, workspace_id, uid, appointment_id, purging_at=marked_at,
            event="calendar_routes", stage="appointment_permanent_delete_unmark_not_purged")
        return _error(404, "appointment_not_found", "Appointment not found")
    return JSONResponse(
        {"ok": True, "purged": True, "appointment_id": appointment_id},
        headers=_NO_STORE_HEADERS,
    )


async def calendar_work_log_restore(request: Request) -> JSONResponse:
    """POST /api/calendar/work-logs/{log_id}/restore — undo one trash move."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    log_id = request.path_params.get("log_id", "")
    get_trashed = getattr(store, "get_trashed_work_log", None)
    restore_fn = getattr(store, "restore_work_log", None)
    unmark_fn = getattr(store, "unmark_work_log_purging", None)
    if not callable(get_trashed) or not callable(restore_fn):
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    try:
        record = await get_trashed(workspace_id, log_id, owner_id=uid)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="work_log_restore_get_trashed", exc=exc)
        return _error(500, "work_log_mutation_failed", "Unable to restore work log")
    if record is None:
        return _error(404, "work_log_not_found", "Work log not found")
    if getattr(record, "purging_at", None) is not None and not await release_stale_marker(
            record.purging_at, unmark_fn, workspace_id, uid, log_id,
            purging_at=record.purging_at,
            event="calendar_routes", stage="work_log_restore_release_stale_marker"):
        return _error(409, "work_log_purge_in_progress", "Work log is being deleted")
    if project_file_trash_expired(_trash_iso_text(record.deleted_at)):
        return _error(409, "work_log_trash_expired", "Trash retention has ended")
    try:
        restored = await restore_fn(workspace_id, uid, log_id)
        saved = await store.get_work_log(workspace_id, log_id, owner_id=uid) if restored else None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="work_log_restore", exc=exc)
        return _error(500, "work_log_mutation_failed", "Unable to restore work log")
    if restored is not True or saved is None:
        return _error(404, "work_log_not_found", "Work log not found")
    return JSONResponse(
        {"ok": True, "restored": True, "log_id": log_id,
         "work_log": project_work_log(saved).safe_dict()},
        headers=_NO_STORE_HEADERS,
    )


async def calendar_work_log_permanent_delete(request: Request) -> JSONResponse:
    """DELETE /api/calendar/work-logs/{log_id}/permanent — erase one trashed item."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "Authentication required")
    store = _get_calendar_store(request)
    if store is None:
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    workspace_id = await _resolve_memory_workspace(request, uid)
    log_id = request.path_params.get("log_id", "")
    get_trashed = getattr(store, "get_trashed_work_log", None)
    mark_fn = getattr(store, "mark_work_log_purging", None)
    unmark_fn = getattr(store, "unmark_work_log_purging", None)
    purge_fn = getattr(store, "purge_work_log", None)
    if not callable(get_trashed) or not callable(mark_fn) or not callable(purge_fn):
        return _error(503, "calendar_store_unavailable", "Calendar storage unavailable")
    try:
        record = await get_trashed(workspace_id, log_id, owner_id=uid)
    except CalendarContractError as exc:
        return _error(400, exc.code, exc.message)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="calendar_routes", stage="work_log_permanent_delete_get_trashed", exc=exc)
        return _error(500, "work_log_mutation_failed", "Unable to delete work log")
    if record is None:
        return _error(404, "work_log_not_found", "Work log not found")
    if getattr(record, "purging_at", None) is not None and not await release_stale_marker(
            record.purging_at, unmark_fn, workspace_id, uid, log_id,
            purging_at=record.purging_at,
            event="calendar_routes", stage="work_log_permanent_delete_release_stale_marker"):
        return _error(409, "work_log_purge_in_progress", "Work log is being deleted")
    body = await _read_json_body(request)
    if isinstance(body, JSONResponse):
        return body
    if not isinstance(body.get("name"), str) or body["name"] != record.title:
        return _error(400, "work_log_name_confirmation_failed", "Work log title does not match")
    marked = False
    marked_at = None
    try:
        claimed = await mark_fn(workspace_id, uid, log_id)
        if claimed is not True:
            return _error(409, "work_log_purge_in_progress", "Work log is being deleted")
        marked = True
        refreshed = await get_trashed(workspace_id, log_id, owner_id=uid)
        if refreshed is not None:
            marked_at = getattr(refreshed, "purging_at", None)
        purged = await purge_fn(workspace_id, uid, log_id)
    except Exception:
        if marked:
            await unmark_after_failure(
                unmark_fn, workspace_id, uid, log_id, purging_at=marked_at,
                event="calendar_routes", stage="work_log_permanent_delete_unmark_after_error")
        return _error(503, "work_log_mutation_failed", "Unable to delete work log")
    if purged is not True:
        await unmark_after_failure(
            unmark_fn, workspace_id, uid, log_id, purging_at=marked_at,
            event="calendar_routes", stage="work_log_permanent_delete_unmark_not_purged")
        return _error(404, "work_log_not_found", "Work log not found")
    return JSONResponse(
        {"ok": True, "purged": True, "log_id": log_id},
        headers=_NO_STORE_HEADERS,
    )


async def calendar_appointment_completion(request: Request) -> JSONResponse:
    """POST /api/calendar/appointments/{appointment_id}/completion — set card check state."""
    return await _calendar_completion(request, kind="appointment")


async def calendar_work_log_completion(request: Request) -> JSONResponse:
    """POST /api/calendar/work-logs/{log_id}/completion — set card check state."""
    return await _calendar_completion(request, kind="work_log")
