from __future__ import annotations

import logging

import json

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .history import HistoryStore, validate_conversation_id, validate_project_id
from .history import PRODUCT_SCOPE_CHAT
from .member_grade_access import verified_pc_tool_limits
from .purge_marker import release_stale_marker, unmark_after_failure
from .project_files import project_file_trash_expired
from padiem_ai_core.tier_limits import MEMBER_LIMITS, for_pc_limits
from .saved_outputs import (
    MAX_OUTPUT_LIST,
    ListCursorError,
    SavedOutputStore,
    validate_output_content,
    validate_output_id,
    validate_output_title,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

# 행 한도(saved_outputs.MAX_OUTPUT_ROW_BYTES = 2MB, D1 2MiB 정합)와 정렬 — 2026-11-02 한도 감사 "바로 바꿔도 되는 것" 1번.
MAX_OUTPUT_BODY_BYTES = 2_000_000


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "saved_outputs_unavailable", "message": "저장한 답변을 현재 사용할 수 없습니다."}},
        status_code=503,
    )


def _trash_unavailable() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "saved_output_trash_unavailable", "message": "저장한 답변 휴지통을 현재 사용할 수 없습니다."}},
        status_code=503,
    )


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "unauthorized", "message": "저장한 답변을 사용하려면 로그인이 필요합니다."}},
        status_code=401,
    )


def _not_found() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "saved_output_not_found", "message": "저장한 답변을 찾을 수 없습니다."}},
        status_code=404,
    )


def _provenance_not_found() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "provenance_not_found", "message": "연결된 대화 또는 프로젝트를 확인할 수 없습니다."}},
        status_code=404,
    )


def _conflict(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=409)


async def _json_body(request: Request) -> dict:
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_OUTPUT_BODY_BYTES)
    except RequestBodyTooLarge as exc:
        raise ValueError("저장할 답변 요청이 너무 큽니다.") from exc
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("저장할 답변 요청 형식이 올바르지 않습니다.") from exc
    if not isinstance(raw, dict):
        raise ValueError("저장할 답변 요청 형식이 올바르지 않습니다.")
    return raw


def _stores(request: Request) -> tuple[HistoryStore | None, SavedOutputStore | None]:
    return request.app.state.history_store, getattr(request.app.state, "saved_output_store", None)


async def _verified_provenance(
    history: HistoryStore,
    user_id: str,
    conversation_id: str | None,
    project_id: str | None,
) -> tuple[str | None, str | None] | None:
    effective_project_id = project_id
    if conversation_id is not None:
        conversation = await history.get_conversation(user_id, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
        if conversation is None:
            return None
        stored_project = conversation.get("project_id")
        if stored_project is not None and not isinstance(stored_project, str):
            return None
        if project_id is not None and project_id != stored_project:
            return None
        if project_id is None:
            effective_project_id = stored_project
    if effective_project_id is not None:
        project = await history.get_project(user_id, effective_project_id)
        if project is None:
            return None
    return conversation_id, effective_project_id


async def outputs_collection(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    history, output_store = _stores(request)
    if history is None or output_store is None:
        return _unavailable()

    if request.method == "GET" and request.query_params.get("trashed") == "1":
        # #9911: the owner's trashed saved outputs, newest deletion first, one
        # page at a time on the shared (deleted_at, id) trash cursor.
        page_fn = getattr(output_store, "list_trashed_outputs_page", None)
        list_trashed = getattr(output_store, "list_trashed_outputs", None)
        if not callable(page_fn) and not callable(list_trashed):
            return _trash_unavailable()
        cursor = (request.query_params.get("cursor") or "").strip() or None
        try:
            if callable(page_fn):
                trashed, next_cursor = await page_fn(uid, cursor=cursor)
            else:
                # A store that predates trash paging still answers its first page.
                trashed, next_cursor = await list_trashed(uid), None
        except ListCursorError:
            return JSONResponse(
                {"error": {"code": "invalid_cursor", "message": "목록을 이어 볼 위치가 올바르지 않습니다."}},
                status_code=400,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="saved_output_routes",
                stage="outputs_trashed_list", exc=exc)
            return _unavailable()
        return JSONResponse({
            "outputs": [item.summary_dict() for item in trashed], "next_cursor": next_cursor,
        })

    if request.method == "GET":
        # #5882: 목록은 페이지로 이어진다. 커서 없는 호출은 예전 그대로 첫 페이지(100건)를
        # 받고, 추가 키 next_cursor 는 모르는 클라이언트가 그냥 무시한다.
        raw_limit = request.query_params.get("limit")
        limit = MAX_OUTPUT_LIST
        if raw_limit is not None:
            try:
                limit = int(raw_limit)
            except (TypeError, ValueError):
                return JSONResponse(
                    {"error": {"code": "invalid_limit", "message": "limit 은 정수여야 합니다."}},
                    status_code=400,
                )
            if limit < 1:
                return JSONResponse(
                    {"error": {"code": "invalid_limit", "message": "limit 은 1 이상이어야 합니다."}},
                    status_code=400,
                )
        try:
            limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
        except Exception:
            limits = MEMBER_LIMITS
        ceiling = limits.saved_output_list
        raw_cursor = request.query_params.get("cursor")
        cursor = raw_cursor.strip() if isinstance(raw_cursor, str) else None
        if not cursor:
            cursor = None
        page_fn = getattr(output_store, "list_outputs_page", None)
        try:
            if callable(page_fn):
                if ceiling is None:
                    outputs, next_cursor = await page_fn(uid, limit=limit, cursor=cursor, max_limit=None)
                else:
                    outputs, next_cursor = await page_fn(uid, limit=min(limit, ceiling), cursor=cursor)
            else:
                outputs, next_cursor = await output_store.list_outputs(uid), None
        except ListCursorError:
            return JSONResponse(
                {
                    "error": {
                        "code": "invalid_cursor",
                        "message": "목록을 이어 볼 위치가 올바르지 않습니다. 처음부터 다시 열어 주세요.",
                    }
                },
                status_code=400,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="saved_output_routes",
                stage="outputs_list", exc=exc)
            return _unavailable()
        return JSONResponse({
            "outputs": [item.summary_dict() for item in outputs],
            "next_cursor": next_cursor,
        })

    try:
        raw = await _json_body(request)
        if set(raw) - {"title", "content", "conversation_id", "project_id"}:
            raise ValueError("지원하지 않는 저장 요청 항목이 있습니다.")
        if "title" not in raw or "content" not in raw:
            raise ValueError("저장할 답변 제목과 내용이 필요합니다.")
        title = validate_output_title(raw.get("title"))
        content = validate_output_content(raw.get("content"))
        conversation_id = validate_conversation_id(raw.get("conversation_id"))
        project_id = validate_project_id(raw.get("project_id"))
        verified = await _verified_provenance(history, uid, conversation_id, project_id)
        if verified is None:
            return _provenance_not_found()
        conversation_id, project_id = verified
        saved = await output_store.create_output(uid, title, content, conversation_id, project_id)
    except ValueError as exc:
        return JSONResponse({"error": {"code": "invalid_saved_output", "message": str(exc)}}, status_code=422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="saved_output_routes", stage="outputs_collection", exc=exc)
        return _unavailable()
    return JSONResponse({"output": saved.detail_dict()}, status_code=201)


async def output_detail(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    _, output_store = _stores(request)
    if output_store is None:
        return _unavailable()
    try:
        output_id = validate_output_id(request.path_params.get("output_id"))
    except ValueError:
        output_id = None
    if output_id is None:
        return _not_found()

    if request.method == "GET":
        try:
            saved = await output_store.get_output(uid, output_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="saved_output_routes",
                stage="output_detail_get", exc=exc)
            return _unavailable()
        if saved is None:
            return _not_found()
        return JSONResponse({"output": saved.detail_dict()})

    if request.method == "PATCH":
        try:
            raw = await _json_body(request)
            if set(raw) != {"title"}:
                raise ValueError("제목만 수정할 수 있습니다.")
            title = validate_output_title(raw.get("title"))
            saved = await output_store.update_output_title(uid, output_id, title)
        except ValueError as exc:
            return JSONResponse({"error": {"code": "invalid_saved_output", "message": str(exc)}}, status_code=422)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="saved_output_routes", stage="output_update_title", exc=exc)
            return _unavailable()
        if saved is None:
            return _not_found()
        return JSONResponse({"output": saved.detail_dict()})

    trash_fn = getattr(output_store, "trash_output", None)
    if not callable(trash_fn):
        # #9911: never fall back to a hard delete when the store cannot trash.
        return _trash_unavailable()
    try:
        deleted = await trash_fn(uid, output_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="saved_output_routes", stage="output_trash", exc=exc)
        return _unavailable()
    if not deleted:
        return _not_found()
    return JSONResponse({"deleted": True, "id": output_id, "trashed": True})


async def _trashed_output(request: Request, uid: str, output_id: str):
    """(store, record) or a ready JSONResponse verdict."""
    _, output_store = _stores(request)
    get_trashed = getattr(output_store, "get_trashed_output", None) if output_store is not None else None
    if output_store is None or not callable(get_trashed):
        return None, _trash_unavailable()
    try:
        record = await get_trashed(uid, output_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="saved_output_routes", stage="trashed_output_get", exc=exc)
        return None, _unavailable()
    if record is None:
        return None, _not_found()
    return output_store, record


async def output_restore(request: Request) -> JSONResponse:
    """POST /api/outputs/{output_id}/restore — undo one trash move."""
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    try:
        output_id = validate_output_id(request.path_params.get("output_id"))
    except ValueError:
        output_id = None
    if output_id is None:
        return _not_found()
    output_store, record = await _trashed_output(request, uid, output_id)
    if isinstance(record, JSONResponse):
        return record
    if record.purging_at and not await release_stale_marker(
            record.purging_at, getattr(output_store, "unmark_output_purging", None), uid, output_id,
            purging_at=record.purging_at,
            event="saved_output_routes", stage="output_restore_release_stale_marker"):
        return _conflict("saved_output_purge_in_progress", "삭제 중인 저장한 답변은 되살릴 수 없습니다.")
    if project_file_trash_expired(record.deleted_at):
        return _conflict("saved_output_trash_expired", "휴지통 보관 기간이 지났습니다.")
    restore = getattr(output_store, "restore_output", None)
    if not callable(restore):
        return _trash_unavailable()
    try:
        if not await restore(uid, output_id):
            return _not_found()
        restored = await output_store.get_output(uid, output_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="saved_output_routes", stage="output_restore", exc=exc)
        return _unavailable()
    if restored is None:
        return _not_found()
    return JSONResponse({"restored": True, "id": output_id, "output": restored.detail_dict()})


async def output_permanent_delete(request: Request) -> JSONResponse:
    """DELETE /api/outputs/{output_id}/permanent — erase one trashed output."""
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    try:
        output_id = validate_output_id(request.path_params.get("output_id"))
    except ValueError:
        output_id = None
    if output_id is None:
        return _not_found()
    output_store, record = await _trashed_output(request, uid, output_id)
    if isinstance(record, JSONResponse):
        return record
    if record.purging_at and not await release_stale_marker(
            record.purging_at, getattr(output_store, "unmark_output_purging", None), uid, output_id,
            purging_at=record.purging_at,
            event="saved_output_routes", stage="output_permanent_delete_release_stale_marker"):
        return _conflict("saved_output_purge_in_progress", "이미 삭제 중인 저장한 답변입니다.")
    try:
        raw = await _json_body(request)
    except ValueError:
        raw = {}
    if not isinstance(raw.get("name"), str) or raw["name"] != record.title:
        return JSONResponse(
            {"error": {"code": "saved_output_name_confirmation_failed",
                       "message": "저장한 답변 제목을 확인해 주세요."}},
            status_code=400,
        )
    mark = getattr(output_store, "mark_output_purging", None)
    unmark = getattr(output_store, "unmark_output_purging", None)
    purge = getattr(output_store, "purge_output", None)
    if not callable(mark) or not callable(unmark) or not callable(purge):
        return _trash_unavailable()
    marked = False
    marked_at = None
    try:
        if not await mark(uid, output_id):
            return _conflict("saved_output_purge_in_progress", "이미 삭제 중인 저장한 답변입니다.")
        marked = True
        _, refreshed = await _trashed_output(request, uid, output_id)
        if not isinstance(refreshed, JSONResponse):
            marked_at = refreshed.purging_at
        purged = await purge(uid, output_id)
    except Exception:
        if marked:
            await unmark_after_failure(
                unmark, uid, output_id, purging_at=marked_at,
                event="saved_output_routes", stage="output_permanent_delete_unmark_after_error")
        return _unavailable()
    if not purged:
        await unmark_after_failure(
            unmark, uid, output_id, purging_at=marked_at,
            event="saved_output_routes", stage="output_permanent_delete_unmark_not_purged")
        return _not_found()
    return JSONResponse({"purged": True, "id": output_id})
