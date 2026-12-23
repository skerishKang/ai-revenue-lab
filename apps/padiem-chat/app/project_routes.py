from __future__ import annotations

import logging

import inspect
import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .history import (
    MAX_PROJECTS,
    HistoryStore,
    ProjectCursorError,
    validate_project_fields,
    validate_project_id,
)
from .history import PRODUCT_SCOPE_CHAT
from .project_files import original_object_missing, project_file_trash_expired
from .purge_marker import release_stale_marker, unmark_after_failure
from .swallowed_failure_log import log_swallowed_failure
from .purged_conversation_pc_records import clear_after_delete

_LOG = logging.getLogger(__name__)

MAX_PROJECT_BODY_BYTES = 8192


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "projects_unavailable", "message": "프로젝트를 현재 사용할 수 없습니다."}},
        status_code=503,
    )


def _unauthorized() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "unauthorized", "message": "프로젝트를 사용하려면 로그인이 필요합니다."}},
        status_code=401,
    )


def _not_found() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "project_not_found", "message": "프로젝트를 찾을 수 없습니다."}},
        status_code=404,
    )


async def _json_body(request: Request) -> dict:
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_PROJECT_BODY_BYTES)
    except RequestBodyTooLarge as exc:
        raise ValueError("프로젝트 요청이 너무 큽니다.") from exc
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("프로젝트 요청 형식이 올바르지 않습니다.") from exc
    if not isinstance(raw, dict):
        raise ValueError("프로젝트 요청 형식이 올바르지 않습니다.")
    return raw


async def projects_collection(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    store: HistoryStore = request.app.state.history_store

    if request.method == "GET":
        # #5882: the project list is paged, not truncated. A caller that sends no
        # cursor gets exactly what it got before (the first page), so every
        # existing client keeps working; the extra ``next_cursor`` key is the
        # only change on the wire and old callers ignore it.
        raw_limit = request.query_params.get("limit")
        limit = MAX_PROJECTS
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
        raw_cursor = request.query_params.get("cursor")
        cursor = raw_cursor.strip() if isinstance(raw_cursor, str) else None
        if not cursor:
            cursor = None
        trashed = request.query_params.get("trashed") == "1"
        page_fn = getattr(store, "list_trashed_projects_page" if trashed else "list_projects_page", None)
        try:
            if trashed:
                # #9911: the owner's trashed projects, newest deletion first. Without
                # ``limit``/``cursor`` the whole trash list answers as before; with
                # either, one page and the shared (deleted_at, id) trash cursor.
                whole = getattr(store, "list_trashed_projects", None)
                if raw_limit is None and cursor is None and callable(whole):
                    projects, next_cursor = await whole(uid), None
                elif (raw_limit is not None or cursor is not None) and callable(page_fn):
                    projects, next_cursor = await page_fn(uid, limit=limit, cursor=cursor)
                else:
                    return _unavailable()
            elif callable(page_fn):
                projects, next_cursor = await page_fn(uid, limit=limit, cursor=cursor)
            else:
                # A store that predates paging still answers the first page.
                projects, next_cursor = await store.list_projects(uid), None
        except ProjectCursorError:
            # A cursor this store never issued is answered without echoing it
            # or saying whose data it pointed at.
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
                _LOG, event="project_routes",
                stage="projects_list", exc=exc)
            return _unavailable()
        return JSONResponse({
            "projects": [item.public_dict() for item in projects],
            "next_cursor": next_cursor,
        })

    try:
        raw = await _json_body(request)
        if set(raw) - {"name", "instructions"}:
            raise ValueError("지원하지 않는 프로젝트 요청 항목이 있습니다.")
        if "name" not in raw:
            raise ValueError("프로젝트 이름이 필요합니다.")
        name, instructions = validate_project_fields(raw.get("name"), raw.get("instructions", ""))
        project = await store.create_project(uid, name, instructions)
    except ValueError as exc:
        return JSONResponse({"error": {"code": "invalid_project", "message": str(exc)}}, status_code=422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_routes", stage="project_create", exc=exc)
        return _unavailable()
    return JSONResponse({"project": project.public_dict()}, status_code=201)


async def project_detail(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _unavailable()
    uid = current_user_id(request)
    if uid is None:
        return _unauthorized()
    try:
        project_id = validate_project_id(request.path_params.get("project_id"))
    except ValueError:
        project_id = None
    if project_id is None:
        return _not_found()
    store: HistoryStore = request.app.state.history_store

    if request.method == "DELETE":
        # #9911: deleting a project moves it to the 30-day trash with its
        # files and conversations hidden inside it, never a hard delete.
        try:
            project = await store.get_project(uid, project_id)
            if project is None:
                return _not_found()
            trash = getattr(store, "trash_project", None)
            if callable(trash):
                deleted = await trash(uid, project_id)
            else:
                deleted = await store.delete_project(uid, project_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_routes", stage="project_trash", exc=exc)
            return _unavailable()
        if not deleted:
            return _not_found()
        return JSONResponse({"deleted": True, "trashed": True, "project_id": project_id})

    if request.method == "GET":
        try:
            project = await store.get_project(uid, project_id)
            if project is None:
                return _not_found()
            conversations = await store.list_project_conversations(uid, project_id, product_scope=PRODUCT_SCOPE_CHAT)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="project_routes",
                stage="project_detail_get", exc=exc)
            return _unavailable()
        return JSONResponse({
            "project": project.public_dict(),
            "conversations": conversations,
        })

    try:
        current = await store.get_project(uid, project_id)
        if current is None:
            return _not_found()
        raw = await _json_body(request)
        if not raw or set(raw) - {"name", "instructions"}:
            raise ValueError("지원하지 않는 프로젝트 요청 항목이 있습니다.")
        name = raw.get("name", current.name)
        instructions = raw.get("instructions", current.instructions)
        clean_name, clean_instructions = validate_project_fields(name, instructions)
        updated = await store.update_project(uid, project_id, clean_name, clean_instructions)
    except ValueError as exc:
        return JSONResponse({"error": {"code": "invalid_project", "message": str(exc)}}, status_code=422)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_routes", stage="project_update", exc=exc)
        return _unavailable()
    if updated is None:
        return _not_found()
    return JSONResponse({"project": updated.public_dict()})


def _purge_conflict(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=409)


def _project_original_delete_failed() -> JSONResponse:
    return JSONResponse(
        {"error": {
            "code": "project_original_delete_failed",
            "message": "삭제하지 못했습니다. 잠시 뒤 다시 시도해 주세요.",
            "retryable": True,
        }},
        status_code=502,
    )


async def _r2_call(bucket: Any, method: str, key: str) -> Any:
    operation = getattr(bucket, method, None)
    if operation is None:
        raise RuntimeError(f"storage bucket has no {method}")
    result = operation(key)
    if inspect.isawaitable(result):
        return await result
    return result


def _project_identity(request: Request) -> tuple[str | None, str | None]:
    if not auth_ready(request):
        return None, "unavailable"
    uid = current_user_id(request)
    if uid is None:
        return None, "unauthorized"
    try:
        return uid, validate_project_id(request.path_params.get("project_id"))
    except ValueError:
        return uid, None


async def project_restore(request: Request) -> JSONResponse:
    """POST /api/projects/{project_id}/restore — bring a trashed project back."""
    uid, project_id = _project_identity(request)
    if uid is None:
        return _unavailable() if project_id == "unavailable" else _unauthorized()
    if project_id is None:
        return _not_found()
    store: HistoryStore = request.app.state.history_store
    get_trashed = getattr(store, "get_trashed_project", None)
    restore = getattr(store, "restore_project", None)
    if not callable(get_trashed) or not callable(restore):
        return _unavailable()
    try:
        record = await get_trashed(uid, project_id)
        if record is None:
            return _not_found()
        if record.purging_at and not await release_stale_marker(
                record.purging_at, getattr(store, "unmark_project_purging", None),
                uid, project_id, purging_at=record.purging_at,
                event="project_routes",
                stage="project_restore_release_stale_marker"):
            return _purge_conflict(
                "project_purge_in_progress", "삭제 중인 프로젝트는 되살릴 수 없습니다.")
        if project_file_trash_expired(record.deleted_at):
            return _purge_conflict(
                "project_trash_expired", "휴지통 보관 기간이 지났습니다.")
        if not await restore(uid, project_id):
            return _not_found()
        restored = await store.get_project(uid, project_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="project_routes", stage="project_restore", exc=exc)
        return _unavailable()
    if restored is None:
        return _not_found()
    return JSONResponse({"restored": True, "project_id": project_id, "project": restored.public_dict()})


# Stored media types that carry an original in the bucket (same set the
# project-file routes and purge use).
_ORIGINAL_MEDIA = frozenset({
    "extracted/pdf", "extracted/docx", "extracted/hwpx",
    "image/png", "image/jpeg", "image/webp",
})


async def project_permanent_delete(request: Request) -> JSONResponse:
    """DELETE /api/projects/{project_id}/permanent — erase a trashed project.

    The caller confirms by sending the project name back. The row is claimed
    first (restore is refused while claimed), each file original is deleted
    before its row follows, then conversations and the project row go. A
    failed original delete releases the claim and answers retryable 502.
    """
    uid, project_id = _project_identity(request)
    if uid is None:
        return _unavailable() if project_id == "unavailable" else _unauthorized()
    if project_id is None:
        return _not_found()
    store: HistoryStore = request.app.state.history_store
    get_trashed = getattr(store, "get_trashed_project", None)
    mark = getattr(store, "mark_project_purging", None)
    if not callable(get_trashed) or not callable(mark):
        return _unavailable()
    marked = False
    marked_at = None
    unmark = getattr(store, "unmark_project_purging", None)
    try:
        record = await get_trashed(uid, project_id)
        if record is None:
            return _not_found()
        if record.purging_at and not await release_stale_marker(
                record.purging_at, unmark, uid, project_id,
                purging_at=record.purging_at, event="project_routes",
                stage="project_permanent_delete_release_stale_marker"):
            return _purge_conflict(
                "project_purge_in_progress", "이미 삭제 중인 프로젝트입니다.")
        try:
            raw = await _json_body(request)
        except ValueError:
            raw = {}
        if not isinstance(raw.get("name"), str) or raw["name"] != record.name:
            return JSONResponse(
                {"error": {"code": "project_name_confirmation_failed",
                           "message": "프로젝트 이름을 확인해 주세요."}},
                status_code=400,
            )
        if not await mark(uid, project_id):
            return _purge_conflict(
                "project_purge_in_progress", "이미 삭제 중인 프로젝트입니다.")
        marked = True
        refreshed = await get_trashed(uid, project_id)
        marked_at = getattr(refreshed, "purging_at", None) if refreshed is not None else None
        file_store = getattr(request.app.state, "project_file_store", None)
        bucket = getattr(getattr(request.app.state, "workspace_document_store", None), "r2_bucket", None)
        if file_store is not None:
            records = list(await file_store.list_files(uid, project_id))
            list_trashed_files = getattr(file_store, "list_trashed_files", None)
            if callable(list_trashed_files):
                records += list(await list_trashed_files(uid, project_id))
            for item in records:
                if item.media_type in _ORIGINAL_MEDIA and bucket is not None:
                    key = f"projects/{uid}/{project_id}/originals/{item.id}"
                    try:
                        await _r2_call(bucket, "delete", key)
                    except Exception as exc:
                        if not original_object_missing(exc):
                            await unmark_after_failure(
                                unmark, uid, project_id, purging_at=marked_at,
                                event="project_routes", stage="project_purge_unmark")
                            marked = False
                            return _project_original_delete_failed()
                if not item.deleted_at:
                    await file_store.trash_file(uid, project_id, item.id)
                await file_store.purge_file(uid, project_id, item.id)
        delete_conversations = getattr(store, "delete_project_conversations", None)
        if callable(delete_conversations):
            await delete_conversations(uid, project_id)
        purge = getattr(store, "purge_project", None)
        if not callable(purge) or not await purge(uid, project_id):
            await unmark_after_failure(
                unmark, uid, project_id, purging_at=marked_at,
                event="project_routes", stage="project_purge_unmark")
            marked = False
            return _not_found()
        marked = False
    except Exception:
        if marked:
            await unmark_after_failure(
                unmark, uid, project_id, purging_at=marked_at,
                event="project_routes", stage="project_purge_unmark")
        return _unavailable()
    return JSONResponse({"purged": True, "project_id": project_id},
                        background=clear_after_delete(store, uid))
