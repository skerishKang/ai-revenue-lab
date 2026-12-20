"""Explicitly user-approved Claw memory routes (#2331).

Endpoints:
- POST /api/claw/memory/approve — persist one bounded public-safe proposal
  only when the signed-in owner gives explicit approval in this request.
- POST /api/claw/memory/reject — validate the proposal shape and return
  without creating any durable row.
- GET /api/claw/memory — owner/workspace-scoped hard-bounded list.
- GET /api/claw/memory/{memory_id} — owner/workspace-scoped read with a
  non-disclosing 404 for missing vs foreign records.
- PATCH /api/claw/memory/{memory_id} — owner edits name/note only, same checks
  as approval; missing or foreign records get the same 404.
- DELETE /api/claw/memory/{memory_id} — owner moves one record to the
  30-day trash (#9911). Missing or foreign records get the same 404.
- POST /api/claw/memory/{memory_id}/restore — bring a trashed record back.
- DELETE /api/claw/memory/{memory_id}/permanent — erase a trashed record
  for good after a name-confirmation body; claimed rows refuse restore.

All identity comes from the signed-in session and the canonical tenant
authority. Caller-supplied owner/tenant fields are forbidden. Anonymous
callers cannot approve/list/read. Storage failures fail closed.
"""

from __future__ import annotations

import inspect
import json
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .approved_memory import (
    ApprovedMemoryError,
    MAX_APPROVED_MEMORIES,
    ListCursorError,
    canonicalize_edit,
    canonicalize_proposal,
    validate_memory_id,
)
from .auth_routes import auth_ready, current_user_id
from .swallowed_failure_log import log_swallowed_failure
from .project_files import project_file_trash_expired
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .control_plane_identity_shadow import (
    request_canonical_session_id,
    resolve_refreshed_session,
)

_LOG = logging.getLogger(__name__)

MAX_MEMORY_BODY_BYTES = 64 * 1024

_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

_TOP_LEVEL_OWNER_KEYS = frozenset({
    "user_id", "owner", "owner_id", "tenant_id", "tenant", "workspace_id", "workspace",
})


def _error(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": {"code": code, "message": message}},
        status_code=status_code,
        headers=_NO_STORE_HEADERS,
    )


async def _resolve_memory_workspace(request: Request, user_id: str) -> str | None:
    """Resolve the server-owned workspace without failing open across authorities.

    The owner-derived namespace is a compatibility path only for deployments
    where both canonical identity components are genuinely absent. Once either
    component is configured, partial configuration, resolution failure, or a
    missing tenant is an unavailable authority verdict and memory I/O must stop.
    """
    if not auth_ready(request):
        return None
    shadow_store = getattr(request.app.state, "identity_shadow_store", None)
    authority = getattr(request.app.state, "control_plane_identity_authority", None)
    if shadow_store is None and authority is None:
        return f"owner:{user_id}"
    if shadow_store is None or authority is None:
        return None
    try:
        session = await resolve_refreshed_session(
            authority=authority,
            store=shadow_store,
            product_user_id=user_id,
            current_session_id=request_canonical_session_id(request),
        )
    except Exception as exc:
        # Shared-login users have a current canonical session but may not have
        # the legacy product shadow row. Reuse the PC lane's independently
        # validated b62/B54 session bridge; never fall back for other failures.
        shared_uid = getattr(request.state, "padiem_shared_user_id", None)
        from .control_plane_identity import IdentityBridgeError
        if (shared_uid != user_id or not isinstance(exc, IdentityBridgeError)
                or exc.code != "control_plane_identity_not_linked"):
            return None
        try:
            from .chat_pc_drive import _resolve_chat_owner
            _session, _subject, workspace = await _resolve_chat_owner(request, user_id)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_memory_routes",
                stage="resolve_memory_workspace_shared", exc=exc)
            return None
        return workspace if isinstance(workspace, str) and workspace.strip() else None
    candidate = getattr(session, "tenant_id", None)
    if not isinstance(candidate, str) or not candidate.strip():
        return None
    return candidate


def _require_owner(request: Request) -> str | None:
    if not auth_ready(request):
        return None
    try:
        uid = current_user_id(request)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="require_owner", exc=exc)
        return None
    return uid if uid else None


async def _read_json_body(request: Request) -> dict[str, Any] | JSONResponse:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type != "application/json":
        return _error(415, "unsupported_media_type", "JSON 요청만 허용됩니다.")
    try:
        raw_body = await read_bounded_request_body(
            request,
            max_bytes=MAX_MEMORY_BODY_BYTES,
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
    for key in _TOP_LEVEL_OWNER_KEYS:
        if key in data:
            return _error(400, "forbidden_owner_field", "요청 데이터는 객체여야 합니다.")
    return data


def _approved_store(request: Request) -> Any | None:
    return getattr(request.app.state, "approved_memory_store", None)


async def claw_memory_approve(request: Request) -> JSONResponse:
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    data = await _read_json_body(request)
    if isinstance(data, JSONResponse):
        return data
    # Explicit user approval is server-enforced: the body must carry an
    # affirmative approval flag alongside the echoed public-safe proposal.
    # Model output alone (no signed-in approval request) can never persist.
    if data.get("approved") is not True:
        return _error(400, "explicit_approval_required", "명시적 승인이 필요합니다.")
    try:
        proposal = canonicalize_proposal(data.get("proposal"))
    except ApprovedMemoryError:
        return _error(400, "invalid_proposal", "제안 형식이 올바르지 않습니다.")
    store = _approved_store(request)
    if store is None or getattr(store, "approve_memory", None) is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return _error(503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    try:
        outcome = store.approve_memory(user_id=uid, workspace_id=workspace_id, proposal=proposal)
        if inspect.isawaitable(outcome):
            outcome = await outcome
    except ApprovedMemoryError:
        return _error(400, "invalid_proposal", "제안 형식이 올바르지 않습니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_approve", exc=exc)
        return _error(503, "approved_memory_write_failed", "승인 메모리 저장에 실패했습니다.")
    if not isinstance(outcome, dict):
        return _error(503, "approved_memory_write_failed", "승인 메모리 저장에 실패했습니다.")
    return JSONResponse({"ok": True, "memory": outcome}, status_code=200, headers=_NO_STORE_HEADERS)


async def claw_memory_reject(request: Request) -> JSONResponse:
    """Explicit rejection: validate shape, never create a durable row."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    data = await _read_json_body(request)
    if isinstance(data, JSONResponse):
        return data
    try:
        canonicalize_proposal(data.get("proposal"))
    except ApprovedMemoryError:
        return _error(400, "invalid_proposal", "제안 형식이 올바르지 않습니다.")
    return JSONResponse({"ok": True, "persisted": False}, status_code=200, headers=_NO_STORE_HEADERS)


async def claw_memory_list(request: Request) -> JSONResponse:
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    if request.query_params.get("view") == "suggestion":
        from .claw_memory_suggestion_routes import memory_suggestion_view

        return await memory_suggestion_view(request, uid)
    store = _approved_store(request)
    list_fn = getattr(store, "list_approved_memories", None) if store is not None else None
    if list_fn is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    raw_limit = request.query_params.get("limit")
    try:
        limit = MAX_APPROVED_MEMORIES if raw_limit is None else int(raw_limit)
    except (TypeError, ValueError):
        return _error(400, "invalid_limit", "limit 는 정수여야 합니다.")
    if limit < 1:
        return _error(400, "invalid_limit", "limit 는 1 이상이어야 합니다.")
    # #5882: 목록은 페이지로 이어진다. 커서 없는 호출은 예전 그대로 첫 페이지(30건)를
    # 받고, 추가 키 next_cursor 는 모르는 클라이언트가 그냥 무시한다.
    raw_cursor = request.query_params.get("cursor")
    cursor = raw_cursor.strip() if isinstance(raw_cursor, str) else None
    if not cursor:
        cursor = None
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return _error(503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    if request.query_params.get("trashed") == "1":
        # #9911: the owner's trashed memories, newest deletion first, one page at
        # a time on the shared (deleted_at, id) trash cursor.
        list_trashed = getattr(store, "list_trashed_approved_memories_page", None)
        if list_trashed is None:
            return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
        try:
            paged = list_trashed(user_id=uid, workspace_id=workspace_id, limit=limit, cursor=cursor)
            if inspect.isawaitable(paged):
                paged = await paged
            trashed, trash_next = paged
        except ListCursorError:
            return _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다. 처음부터 다시 열어 주세요.")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="claw_memory_routes", stage="memory_list_trashed", exc=exc)
            return _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
        if not isinstance(trashed, list):
            return _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
        return JSONResponse(
            {"ok": True, "memories": trashed, "next_cursor": trash_next},
            status_code=200, headers=_NO_STORE_HEADERS,
        )
    page_fn = getattr(store, "list_approved_memories_page", None)
    next_cursor = None
    try:
        if callable(page_fn):
            paged = page_fn(
                user_id=uid, workspace_id=workspace_id, limit=limit, cursor=cursor,
            )
            if inspect.isawaitable(paged):
                paged = await paged
            memories, next_cursor = paged
        else:
            memories = list_fn(user_id=uid, workspace_id=workspace_id, limit=limit)
            if inspect.isawaitable(memories):
                memories = await memories
    except ListCursorError:
        return _error(400, "invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다. 처음부터 다시 열어 주세요.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_list", exc=exc)
        return _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
    if not isinstance(memories, list):
        return _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
    return JSONResponse(
        {"ok": True, "memories": memories, "next_cursor": next_cursor},
        status_code=200, headers=_NO_STORE_HEADERS,
    )


async def claw_memory_preferences(request: Request) -> JSONResponse:
    """Account-scoped suggestion settings; the memory list is GET-only."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    from .claw_memory_suggestion_routes import memory_suggestion_view
    return await memory_suggestion_view(request, uid, force_view="preferences")


async def claw_memory_detail(request: Request) -> JSONResponse:
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    raw_id = request.path_params.get("memory_id", "")
    try:
        memory_id = validate_memory_id(raw_id)
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    store = _approved_store(request)
    get_fn = getattr(store, "get_approved_memory", None) if store is not None else None
    if get_fn is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return _error(503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    try:
        memory = get_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(memory):
            memory = await memory
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_detail", exc=exc)
        return _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
    if memory is None:
        # Non-disclosing: a foreign record is observationally identical to a
        # missing one. The store enforces ownership; only this projection is
        # normalized.
        return _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    return JSONResponse({"ok": True, "memory": memory}, status_code=200, headers=_NO_STORE_HEADERS)


async def claw_memory_update(request: Request) -> JSONResponse:
    """PATCH: change name/note of one owner-owned approved memory."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    try:
        memory_id = validate_memory_id(request.path_params.get("memory_id", ""))
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    data = await _read_json_body(request)
    if isinstance(data, JSONResponse):
        return data
    try:
        edit = canonicalize_edit(data)
    except ApprovedMemoryError:
        return _error(400, "invalid_edit", "수정 내용 형식이 올바르지 않습니다.")
    store = _approved_store(request)
    if store is None or getattr(store, "update_approved_memory", None) is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return _error(503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    try:
        outcome = store.update_approved_memory(
            user_id=uid, workspace_id=workspace_id, memory_id=memory_id, edit=edit,
        )
        if inspect.isawaitable(outcome):
            outcome = await outcome
    except ApprovedMemoryError:
        return _error(400, "invalid_edit", "수정 내용 형식이 올바르지 않습니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_update", exc=exc)
        return _error(503, "approved_memory_write_failed", "승인 메모리 수정에 실패했습니다.")
    if outcome is None:
        # Non-disclosing: a foreign record is observationally identical to a missing one.
        return _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    if not isinstance(outcome, dict):
        return _error(503, "approved_memory_write_failed", "승인 메모리 수정에 실패했습니다.")
    return JSONResponse({"ok": True, "memory": outcome}, status_code=200, headers=_NO_STORE_HEADERS)


async def claw_memory_delete(request: Request) -> JSONResponse:
    """DELETE: move one owner-owned approved memory to the 30-day trash (#9911)."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    try:
        memory_id = validate_memory_id(request.path_params.get("memory_id", ""))
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    store = _approved_store(request)
    if store is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    trash_fn = getattr(store, "trash_approved_memory", None)
    if not callable(trash_fn):
        # #9911: a store without the trash move answers 503; never fall back to a hard delete.
        return _error(503, "memory_trash_unavailable", "휴지통을 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return _error(503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    try:
        deleted = trash_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(deleted):
            deleted = await deleted
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_delete", exc=exc)
        return _error(503, "approved_memory_write_failed", "승인 메모리 지우기에 실패했습니다.")
    if deleted is not True:
        return _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    return JSONResponse(
        {"ok": True, "deleted": True, "trashed": True, "memory_id": memory_id},
        status_code=200, headers=_NO_STORE_HEADERS,
    )


async def _trashed_memory_record(request: Request, uid: str, memory_id: str):
    """(store, workspace_id, record) or a ready JSONResponse verdict."""
    store = _approved_store(request)
    get_trashed = getattr(store, "get_trashed_approved_memory", None) if store is not None else None
    if store is None or get_trashed is None:
        return None, None, None, _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    workspace_id = await _resolve_memory_workspace(request, uid)
    if workspace_id is None:
        return None, None, None, _error(
            503, "approved_memory_authority_unavailable", "메모리 작업 권한을 확인할 수 없습니다.")
    try:
        record = get_trashed(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(record):
            record = await record
    except ApprovedMemoryError:
        return None, None, None, _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="trashed_memory_record", exc=exc)
        return None, None, None, _error(503, "approved_memory_read_failed", "승인 메모리 읽기에 실패했습니다.")
    if record is None:
        return None, None, None, _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    return store, workspace_id, record, None


async def claw_memory_restore(request: Request) -> JSONResponse:
    """POST: bring one trashed owner-owned approved memory back (#9911)."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    try:
        memory_id = validate_memory_id(request.path_params.get("memory_id", ""))
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    store, workspace_id, record, verdict = await _trashed_memory_record(request, uid, memory_id)
    if verdict is not None:
        return verdict
    if record.get("purging_at"):
        return _error(409, "approved_memory_purge_in_progress", "삭제 중인 메모리는 되살릴 수 없습니다.")
    if project_file_trash_expired(str(record.get("deleted_at") or "")):
        return _error(409, "approved_memory_trash_expired", "휴지통 보관 기간이 지났습니다.")
    restore_fn = getattr(store, "restore_approved_memory", None)
    get_fn = getattr(store, "get_approved_memory", None)
    if restore_fn is None or get_fn is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    try:
        restored = restore_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(restored):
            restored = await restored
        memory = get_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(memory):
            memory = await memory
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_restore", exc=exc)
        return _error(503, "approved_memory_write_failed", "승인 메모리 복원에 실패했습니다.")
    if restored is not True or memory is None:
        return _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    return JSONResponse(
        {"ok": True, "restored": True, "memory_id": memory_id, "memory": memory},
        status_code=200, headers=_NO_STORE_HEADERS,
    )


async def claw_memory_permanent_delete(request: Request) -> JSONResponse:
    """DELETE: erase one trashed record after a name-confirmation body (#9911)."""
    uid = _require_owner(request)
    if uid is None:
        return _error(401, "unauthorized", "인증이 필요합니다.")
    try:
        memory_id = validate_memory_id(request.path_params.get("memory_id", ""))
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    store, workspace_id, record, verdict = await _trashed_memory_record(request, uid, memory_id)
    if verdict is not None:
        return verdict
    if record.get("purging_at"):
        return _error(409, "approved_memory_purge_in_progress", "이미 삭제 중인 메모리입니다.")
    data = await _read_json_body(request)
    if isinstance(data, JSONResponse):
        return data
    if not isinstance(data.get("name"), str) or data["name"] != record.get("name"):
        return _error(400, "approved_memory_name_confirmation_failed", "메모리 이름을 확인해 주세요.")
    mark_fn = getattr(store, "mark_approved_memory_purging", None)
    unmark_fn = getattr(store, "unmark_approved_memory_purging", None)
    purge_fn = getattr(store, "purge_approved_memory", None)
    if mark_fn is None or purge_fn is None:
        return _error(503, "approved_memory_unavailable", "승인 메모리를 사용할 수 없습니다.")
    marked = False
    try:
        claimed = mark_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(claimed):
            claimed = await claimed
        if claimed is not True:
            return _error(409, "approved_memory_purge_in_progress", "이미 삭제 중인 메모리입니다.")
        marked = True
        purged = purge_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
        if inspect.isawaitable(purged):
            purged = await purged
    except ApprovedMemoryError:
        return _error(400, "invalid_memory_id", "잘못된 메모리 ID입니다.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_memory_routes", stage="memory_permanent_delete", exc=exc)
        if marked and unmark_fn is not None:
            try:
                released = unmark_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
                if inspect.isawaitable(released):
                    await released
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="claw_memory_routes",
                    stage="memory_permanent_delete_unmark_failed", exc=exc)
        return _error(503, "approved_memory_write_failed", "승인 메모리 삭제에 실패했습니다.")
    if purged is not True:
        if unmark_fn is not None:
            try:
                released = unmark_fn(user_id=uid, workspace_id=workspace_id, memory_id=memory_id)
                if inspect.isawaitable(released):
                    await released
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="claw_memory_routes",
                    stage="memory_permanent_delete_unmark_not_purged", exc=exc)
        return _error(404, "approved_memory_not_found", "메모리를 찾을 수 없습니다.")
    return JSONResponse(
        {"ok": True, "purged": True, "memory_id": memory_id},
        status_code=200, headers=_NO_STORE_HEADERS,
    )
