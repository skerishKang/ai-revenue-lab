from __future__ import annotations

import logging

import json

from starlette.requests import Request
from starlette.responses import JSONResponse

from padiem_ai_core.tier_limits import for_pc_limits

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .member_grade_access import verified_pc_tool_limits
from .purge_marker import release_stale_marker, unmark_after_failure
from .history import HistoryPinUnavailable, HistoryStore, validate_conversation_id
from .history import PRODUCT_SCOPE_CHAT
from .history import MAX_HISTORY_TITLE_CHARS
from .mcp_approval_pending import approval_conversation_index, pending_approvals_for_owner, pending_fields
from .pc_scope_notice_language import with_shown_notices
from .project_files import project_file_trash_expired
from .trash_cursor import TrashCursorError
from .history_pc_answer import with_member_answers
from .pc_dispatch_wait_window import request_language
from .history_conversation_page import (
    CONVERSATION_KINDS, CONVERSATION_PAGE_DEFAULT, CONVERSATION_PAGE_MAX, ConversationCursorError,
    TOOL_PEEK_ROWS,
)
from .swallowed_failure_log import log_swallowed_failure
from .purged_conversation_pc_records import clear_after_delete

_LOG = logging.getLogger(__name__)

# #7175: a rename/pin body is two short fields, never an attachment.
MAX_CONVERSATION_UPDATE_BODY_BYTES = 4096


def _history_unavailable() -> JSONResponse:
    return JSONResponse({"error": {"code": "history_unavailable", "message": "저장된 대화를 현재 사용할 수 없습니다."}}, status_code=503)


def _trash_unavailable() -> JSONResponse:
    return JSONResponse({"error": {"code": "conversation_trash_unavailable", "message": "대화 휴지통을 현재 사용할 수 없습니다."}}, status_code=503)


def _conversation_not_found() -> JSONResponse:
    return JSONResponse({"error": {"code": "not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)


def _conversation_conflict(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=409)


async def api_conversations(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    store: HistoryStore = request.app.state.history_store
    params = request.query_params
    if params.get("trashed") == "1":
        # #9911: one trash page, newest deletion first; ``cursor`` is the shared
        # (deleted_at, id) trash cursor and ``next_cursor`` the next page's.
        page_fn = getattr(store, "list_trashed_conversations_page", None)
        if not callable(page_fn):
            return _trash_unavailable()
        try:
            trashed, next_cursor = await page_fn(
                uid, product_scope=PRODUCT_SCOPE_CHAT, cursor=(params.get("cursor") or "").strip() or None,
            )
        except TrashCursorError:
            return _invalid("invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다.")
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="conversation_routes",
                stage="conversations_trashed_list", exc=exc)
            return _history_unavailable()
        return JSONResponse({"conversations": trashed, "next_cursor": next_cursor})
    page_fn = getattr(store, "list_conversations_page", None)
    if callable(page_fn) and any(name in params for name in ("limit", "cursor", "kind")):
        return await _conversation_page(store, page_fn, uid, params, request)
    try:
        conversations = await store.list_conversations(uid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversations_list", exc=exc)
        return _history_unavailable()
    return JSONResponse({"conversations": conversations})


def _invalid(code: str, message: str) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=400)


async def _conversation_page(store, page_fn, uid: str, params, request=None) -> JSONResponse:
    """최근 대화 한 페이지(``limit``, ``cursor``, ``kind``).

    첫 화면은 일반 대화(``kind=chat``)의 첫 20개만 받고, 외부 AI 작업은 묶음을 펼칠 때
    ``kind=tool``로 따로 받는다. 첫 페이지에는 외부 AI 작업이 있는지(``has_tool``)만 실어
    묶음 줄을 보일지 정한다. 인자가 하나도 없는 예전 호출은 위의 전체 목록 그대로다.
    #10306: 첫 일반 대화 페이지는 이어서 대기 중인 승인 수와 첫 승인 번호를 싣고,
    외부 AI 작업 줄에는 그 기록이 기다리는 승인 번호를 붙인다. 새 요청은 만들지 않는다.
    """

    try:
        limit = int(params.get("limit", CONVERSATION_PAGE_DEFAULT))
    except ValueError:
        return _invalid("invalid_limit", "limit 은 정수여야 합니다.")
    if not 1 <= limit <= CONVERSATION_PAGE_MAX:
        return _invalid("invalid_limit", f"limit 은 1 이상 {CONVERSATION_PAGE_MAX} 이하여야 합니다.")
    kind = params.get("kind", "all")
    if kind not in CONVERSATION_KINDS:
        return _invalid("invalid_kind", "kind 는 chat, tool, all 중 하나여야 합니다.")
    raw_cursor = params.get("cursor")
    cursor = raw_cursor.strip() if isinstance(raw_cursor, str) and raw_cursor.strip() else None
    pending = await pending_approvals_for_owner(request, uid) if cursor is None else []
    index = approval_conversation_index(uid, pending or []) if kind in ("tool", "all") else {}
    try:
        conversations, next_cursor = await page_fn(
            uid, product_scope=PRODUCT_SCOPE_CHAT, limit=limit, cursor=cursor, kind=kind)
        if index:
            conversations = [
                {**row, "pending_approval_id": index[row["id"]][0], "pending_approval_ids": index[row["id"]]}
                if isinstance(row, dict) and row.get("id") in index else row
                for row in conversations
            ]
        body: dict = {"conversations": conversations, "next_cursor": next_cursor}
        if kind == "chat" and cursor is None:
            body.update(pending_fields(pending))
            tool_rows, _ = await page_fn(
                uid, product_scope=PRODUCT_SCOPE_CHAT, limit=TOOL_PEEK_ROWS, cursor=None, kind="tool")
            body["has_tool"] = bool(tool_rows)
    except ConversationCursorError:
        # 이 상점이 발급하지 않은 위치는 내용을 되풀이하지 않고 400으로만 답한다.
        return _invalid("invalid_cursor", "목록을 이어 볼 위치가 올바르지 않습니다. 처음부터 다시 열어 주세요.")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_page", exc=exc)
        return _history_unavailable()
    return JSONResponse(body)


async def api_conversation_search(request: Request) -> JSONResponse:
    """#4471: owner-scoped search over the signed-in user's own conversations.

    Read-only. Same auth and history-availability contract as the list route.
    The query is bounded and bound as a parameter by the store.
    """
    if not auth_ready(request):
        return _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    query = request.query_params.get("q", "")
    if not isinstance(query, str) or not query.strip():
        return JSONResponse({"conversations": [], "query": ""})
    limits = for_pc_limits(await verified_pc_tool_limits(request, uid))
    query_limit = limits.chat_search_query_chars
    prescreen_limit = limits.chat_search_query_prescreen_chars
    if prescreen_limit is not None and len(query) > prescreen_limit:
        return JSONResponse(
            {"error": {"code": "query_too_long", "message": "검색어가 너무 깁니다."}},
            status_code=400,
        )
    store: HistoryStore = request.app.state.history_store
    try:
        conversations = await store.search_conversations(uid, query, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_search", exc=exc)
        return _history_unavailable()
    response_query = query.strip()
    if query_limit is not None:
        response_query = response_query[:query_limit]
    return JSONResponse({"conversations": conversations, "query": response_query})


async def api_conversation_update(request: Request) -> JSONResponse:
    """#7175: rename and/or pin one conversation the signed-in owner owns.

    Unknown ids, malformed ids and another account's conversation all answer
    404 with the same body, so the route never reveals whether a foreign
    conversation exists. The title is collapsed and bounded to the store's
    1..80 ceiling before it reaches the UPDATE.
    """
    if not auth_ready(request):
        return _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    try:
        cid = validate_conversation_id(request.path_params.get("conversation_id"))
    except ValueError:
        cid = None
    if cid is None:
        return JSONResponse({"error": {"code": "not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_CONVERSATION_UPDATE_BODY_BYTES)
    except RequestBodyTooLarge:
        return JSONResponse(
            {"error": {"code": "conversation_body_too_large", "message": "요청이 너무 큽니다."}},
            status_code=413,
        )
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raw = None
    if not isinstance(raw, dict) or not raw or set(raw) - {"title", "pinned"}:
        return JSONResponse(
            {"error": {"code": "conversation_body_invalid", "message": "지원하지 않는 대화 요청 항목이 있습니다."}},
            status_code=400,
        )
    title = None
    if "title" in raw:
        if not isinstance(raw["title"], str):
            return JSONResponse(
                {"error": {"code": "conversation_title_invalid", "message": "대화 제목 형식이 올바르지 않습니다."}},
                status_code=400,
            )
        title = " ".join(raw["title"].split())
        if not 1 <= len(title) <= MAX_HISTORY_TITLE_CHARS:
            return JSONResponse(
                {"error": {"code": "conversation_title_invalid", "message": "대화 제목은 1자 이상 80자 이하로 입력해 주세요."}},
                status_code=400,
            )
    pinned = None
    if "pinned" in raw:
        if not isinstance(raw["pinned"], bool):
            return JSONResponse(
                {"error": {"code": "conversation_pin_invalid", "message": "고정 값은 true 또는 false여야 합니다."}},
                status_code=400,
            )
        pinned = raw["pinned"]
    store: HistoryStore = request.app.state.history_store
    try:
        updated = await store.update_conversation(
            uid, cid, product_scope=PRODUCT_SCOPE_CHAT, title=title, pinned=pinned,
        )
    except HistoryPinUnavailable:
        # The database has not applied migration 104. Every existing read still
        # works; only the pin write refuses, with its own reason.
        return JSONResponse(
            {"error": {"code": "conversation_pin_unavailable", "message": "대화 고정을 아직 사용할 수 없습니다."}},
            status_code=503,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_update", exc=exc)
        return _history_unavailable()
    if updated is None:
        return JSONResponse({"error": {"code": "not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)
    return JSONResponse({"updated": True, "conversation": updated})


async def api_conversation_detail(request: Request) -> JSONResponse:
    if not auth_ready(request):
        return _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    try:
        cid = validate_conversation_id(request.path_params.get("conversation_id"))
    except ValueError:
        cid = None
    if cid is None:
        return JSONResponse({"error": {"code": "not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)
    store: HistoryStore = request.app.state.history_store
    if request.method == "DELETE":
        trash = getattr(store, "trash_conversation", None)
        if not callable(trash):
            return _trash_unavailable()
        try:
            deleted = await trash(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="conversation_routes",
                stage="conversation_trash", exc=exc)
            return _history_unavailable()
        if not deleted:
            return _conversation_not_found()
        return JSONResponse({"deleted": True, "conversation_id": cid, "trashed": True})
    try:
        conversation = await store.get_conversation(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_detail", exc=exc)
        return _history_unavailable()
    if conversation is None:
        return JSONResponse({"error": {"code": "not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)
    conversation = await with_member_answers(store, conversation, user_id=uid, language=request_language(request))
    from .chat_failed_turn import annotate_failed_messages, continuation_capable
    return JSONResponse({"conversation": annotate_failed_messages(
        with_shown_notices(request, conversation), continuable=continuation_capable(store))})


async def _conversation_owner_and_id(request: Request):
    """(store, uid, cid) or a ready JSONResponse verdict."""
    if not auth_ready(request):
        return None, None, None, _history_unavailable()
    uid = current_user_id(request)
    if uid is None:
        return None, None, None, JSONResponse(
            {"error": {"code": "unauthorized", "message": "로그인이 필요합니다."}}, status_code=401)
    try:
        cid = validate_conversation_id(request.path_params.get("conversation_id"))
    except ValueError:
        cid = None
    if cid is None:
        return None, None, None, _conversation_not_found()
    return request.app.state.history_store, uid, cid, None


async def api_conversation_restore(request: Request) -> JSONResponse:
    """POST /api/conversations/{conversation_id}/restore — undo a trash move."""
    store, uid, cid, failure = await _conversation_owner_and_id(request)
    if failure is not None:
        return failure
    get_trashed = getattr(store, "get_trashed_conversation", None)
    restore = getattr(store, "restore_conversation", None)
    unmark = getattr(store, "unmark_conversation_purging", None)
    if not callable(get_trashed) or not callable(restore):
        return _trash_unavailable()
    try:
        record = await get_trashed(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
        if record is None:
            return _conversation_not_found()
        if record.get("purging_at") and not await release_stale_marker(
                record["purging_at"], unmark, uid, cid, product_scope=PRODUCT_SCOPE_CHAT,
                purging_at=record["purging_at"],
                event="conversation_routes", stage="conversation_restore_release_stale_marker"):
            return _conversation_conflict(
                "conversation_purge_in_progress", "삭제 중인 대화는 되살릴 수 없습니다.")
        deleted_at = str(record.get("deleted_at") or "")
        if deleted_at and project_file_trash_expired(deleted_at):
            return _conversation_conflict(
                "conversation_trash_expired", "휴지통 보관 기간이 지났습니다.")
        if not await restore(uid, cid, product_scope=PRODUCT_SCOPE_CHAT):
            return _conversation_not_found()
        restored = await store.get_conversation(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_restore", exc=exc)
        return _history_unavailable()
    if restored is None:
        return _conversation_not_found()
    restored = await with_member_answers(store, restored, user_id=uid, language=request_language(request))
    return JSONResponse({"restored": True, "conversation_id": cid,
                         "conversation": with_shown_notices(request, restored)})


async def api_conversation_permanent_delete(request: Request) -> JSONResponse:
    """DELETE /api/conversations/{conversation_id}/permanent — erase for good."""
    store, uid, cid, failure = await _conversation_owner_and_id(request)
    if failure is not None:
        return failure
    get_trashed = getattr(store, "get_trashed_conversation", None)
    mark = getattr(store, "mark_conversation_purging", None)
    purge = getattr(store, "purge_conversation", None)
    unmark = getattr(store, "unmark_conversation_purging", None)
    if None in (get_trashed, mark, purge, unmark):
        return _trash_unavailable()
    try:
        record = await get_trashed(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_permanent_delete_get_trashed", exc=exc)
        return _history_unavailable()
    if record is None:
        return _conversation_not_found()
    if record.get("purging_at") and not await release_stale_marker(
            record["purging_at"], unmark, uid, cid, product_scope=PRODUCT_SCOPE_CHAT,
            purging_at=record["purging_at"],
            event="conversation_routes", stage="conversation_permanent_delete_release_stale_marker"):
        return _conversation_conflict(
            "conversation_purge_in_progress", "이미 삭제 중인 대화입니다.")
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_CONVERSATION_UPDATE_BODY_BYTES)
    except RequestBodyTooLarge:
        return JSONResponse(
            {"error": {"code": "conversation_body_too_large", "message": "요청이 너무 큽니다."}},
            status_code=413,
        )
    try:
        raw = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raw = None
    if (
        not isinstance(raw, dict)
        or set(raw) != {"title"}
        or not isinstance(raw.get("title"), str)
        or raw["title"] != record.get("title")
    ):
        return _invalid("conversation_title_confirmation_failed", "대화 제목을 확인해 주세요.")
    try:
        marked_at = await mark(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="conversation_routes",
            stage="conversation_permanent_delete_mark", exc=exc)
        return _history_unavailable()
    if not marked_at:
        return _conversation_conflict(
            "conversation_purge_in_progress", "이미 삭제 중인 대화입니다.")
    try:
        purged = await purge(
            uid, cid, product_scope=PRODUCT_SCOPE_CHAT, marked_at=marked_at)
    except Exception:
        purged = False
    if not purged:
        await unmark_after_failure(
            unmark, uid, cid, product_scope=PRODUCT_SCOPE_CHAT, purging_at=marked_at,
            event="conversation_routes", stage="conversation_permanent_delete_unmark_not_purged")
        return _trash_unavailable()
    return JSONResponse({"purged": True, "conversation_id": cid},
                        background=clear_after_delete(store, uid))
