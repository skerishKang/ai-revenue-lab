from __future__ import annotations

from .file_lane import file_resolver

import asyncio
import base64
import json
import logging
import re
from collections.abc import Mapping
from contextlib import aclosing
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse


from .attachments import ImageAttachment
from .binary_attachment_frame import decode_binary_attachment_frame
from .auth_routes import auth_ready, current_user_id
from .journal_host import ensure_journal_visible
from .drive_general_grounding import DriveGroundingError, drive_general_grounding
from .auto_grounding import AutoGroundingService, auto_grounding_may_continue, auto_grounding_skip_fields
from .chat_pc_choice import ask_note, begin_pc_turn, pending_question, sent_once
from .chat_pc_front import _as_chat_stream, chat_pc_front, pressed_pc_tools, reserved_session_denial
from .native_calendar_intent import try_native_calendar_chat
from .native_calendar_turn import calendar_turn, external_calendar_answers
from .claw_automation_scheduler_state import automation_schedule_note
from .native_calendar_adapter import NativeCalendarAdapterError
from .chat_connector_tools import GOOGLE_CALENDAR_CONNECT_NOTE, connector_connect_text, google_calendar_named, calendar_read_reachable, CALENDAR_READ_TOOL_NAME, CONNECTOR_UNAVAILABLE_NOTE, google_connector_intent, google_connector_turn_for_text, is_connector_tool_name
from .chat_connection_guidance import api_chat_stream_connection_guide, direct_note_sse_response
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .b14_client import B14Client, ChatRuntimeError
from .byok_client import CustomProviderError, complete_request_custom
from .byok_credentials import CustomProviderSelectionError
from .chat_key_intake import chat_key_card_turn
from .chat_pc_note import PC_TOOLS_ABSENT_NOTE, PC_TOOLS_CONNECTED_NOTE, PC_TOOLS_PRESENT_NOTE, pc_note_applies, pc_turn_note
from .harness_tool_rules import MAX_AUTO_CONTINUATIONS, count_trailing_auto_continuations, fire_auto_continuation, make_auto_continuation_message, strip_turn_status_footer, turn_status_fields
from .harness_stream_round import consume_first_visible
from .chat_attachment_links import keep_saved_turn
from .chat_attachment_dispatch import complete_with_followup, grounded_for_followup, stream_with_followup
from .chat_attachment_followup import bind_followup
from .chat_failed_turn import COPY_LATE, TurnSaveGuard, failed_stream_turn_payload
from .chat_stream_timing import ChatStreamTiming
from .identity_call_map import link_run
from .account_skill_search import maybe_chat_skill_context, with_skill_header
from .history_reference import maybe_history_reference, with_history_reference_header
from .config import Settings
from .conversation_routes import _history_unavailable
from .documents import DocumentAttachment, build_documents_context, build_project_files_context, combine_reference_context
from .feature_usage import record_util_for_request
from .grounding import GroundedChatService, GroundingError, grounding_fallback_fields
from .history import HISTORY_PREVIEW_SUFFIX, MAX_HISTORY_MESSAGE_CHARS, MAX_MODEL_CONTEXT_BYTES, HistoryContextIncomplete, HistoryForbidden, HistoryStore, PRODUCT_SCOPE_CHAT, build_project_context
from .chat_image_fallback import resolve_free_image_fallback
from .model_policy import model_supports, request_tier_context, resolve_request_model_policy, tier_image_model_ids
from padiem_ai_core.conversation_bounds import conversation_turn_scope
from .central_model_route_runtime import CentralRouteUnavailable, chat_request_tier_context
from .conversation_model_options import options_unavailable, prepare_conversation_turn, turn_options_for_request
from .final_dispatch_guard_wiring import apply_guard_to_client, create_guard_from_request
from .member_grade_access import selected_admin_denial, selected_grade_denial
from .connector_turn_save import keep_connector_turn, turn_sources
from .connector_result_context import connector_result_context_chars, cut_connector_result
from .tier_identity_client import is_padiem_identity_question
from .project_files import ProjectFileStore
from .orchestration_stream import ProgressFrameBuilder
from .public_chat import public_chat_result, public_evidence as _public_evidence
from .request_contract import MAX_BROWSER_BODY_BYTES, BrowserRequestError, CustomModelSelection, _apply_b62_model_policy, _validate_payload_async, declared_product_surface, declared_util_scope
from .card_guides import declared_card_guide
from .answer_save_truth import answer_cut_short, answer_not_saved, cut_answer_fields, keep_cut_answer
from .request_telemetry import emit_stage_event
from .pc_dispatch_wait_window import request_language
from .swallowed_failure_log import log_swallowed_failure
from .turn_save_recovery import KeepQuestion, finish_save
from .tool_presentations import get_tool_presentation
from .usage_gate import UsageGate
from .web_tools import WebToolError

_LOG = logging.getLogger(__name__)

# The offer/read verdicts below are stage lines: make them reach the journal.
ensure_journal_visible(_LOG)




def _too_large_response() -> JSONResponse:
    return JSONResponse({"error": {"code": "request_too_large", "message": "요청이 너무 큽니다."}}, status_code=413)


def _project_files_unavailable() -> JSONResponse:
    return JSONResponse({"error": {"code": "project_files_unavailable", "message": "프로젝트 파일을 현재 사용할 수 없습니다."}}, status_code=503)


def _conversation_not_found() -> JSONResponse:
    return JSONResponse({"error": {"code": "conversation_not_found", "message": "대화를 찾을 수 없습니다."}}, status_code=404)


def _project_not_found() -> JSONResponse:
    return JSONResponse({"error": {"code": "project_not_found", "message": "프로젝트를 찾을 수 없습니다."}}, status_code=404)


def _usage_denied_response(decision) -> JSONResponse:
    headers = {}
    if decision.retry_after_seconds is not None:
        headers["Retry-After"] = str(decision.retry_after_seconds)
    return JSONResponse(
        {"error": {"code": decision.code, "message": decision.user_message}},
        status_code=decision.status_code,
        headers=headers,
    )


def _browser_refusal_reason(exc: BaseException) -> str:
    """#6921: a bounded ASCII label naming which contract rule refused the body."""
    if isinstance(exc, BrowserRequestError):
        return exc.reason
    if isinstance(exc, json.JSONDecodeError):
        return "json_decode"
    if isinstance(exc, UnicodeDecodeError):
        return "utf8_decode"
    return "value_error"


def _journal_browser_refusal(reason: str) -> None:
    """One ``ai_stage`` journal line per 422 so a refusal is diagnosable afterwards.

    #6921: the line carries the request id, the stage and the reason label only;
    the body, the user text and every request value stay out of the journal.
    """
    emit_stage_event(stage="browser.validate", outcome="error", duration_ms=0.0, code=reason)

def _login_required_response() -> JSONResponse:
    """Owner decision 2026-11-05: Chat AI answers require a signed-in member."""
    return JSONResponse(
        {"error": {"code": "login_required", "message": "AI 대화를 사용하려면 로그인이 필요합니다."}},
        status_code=401,
    )


def _public_sse(event: str, payload: dict[str, Any]) -> bytes:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n".encode("utf-8")


# #5573 no-deadline 설계 §7: a proxy between the browser and this Worker drops a
# response that has written nothing for a while, and the reader sees a dead turn.
# An SSE comment line is ignored by the EventSource grammar and by this app's own
# parser, so it keeps the connection open without becoming UI content. It is not a
# deadline: the shielded read below is never cancelled by a keepalive, so a turn
# that needs an hour still gets an hour.
SSE_KEEPALIVE = b": keepalive\n\n"
SSE_KEEPALIVE_SECONDS = 15.0
_KEEPALIVE_SENTINEL = object()


async def _stream_with_keepalive(stream, *, interval: float = SSE_KEEPALIVE_SECONDS):
    """Yield upstream events, and the sentinel whenever one gap reaches ``interval``."""

    iterator = stream.__aiter__()
    pending: asyncio.Future | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(iterator.__anext__())
            try:
                item = await asyncio.wait_for(asyncio.shield(pending), timeout=interval)
            except asyncio.TimeoutError:
                yield _KEEPALIVE_SENTINEL
                continue
            except StopAsyncIteration:
                return
            except asyncio.CancelledError:
                pending.cancel()
                raise
            pending = None
            yield item
    finally:
        # #5479: a client that left closes this generator at its yield point
        # (GeneratorExit, which is not a CancelledError); without this, the
        # shielded upstream read keeps running with nobody to receive it. The
        # paths that already settled the read leave it done, where this is a
        # no-op.
        if pending is not None and not pending.done():
            pending.cancel()


async def _no_pc_tools() -> tuple[Any, ...]:
    """A project turn is never offered a PC tool (#5573); kept as its own awaitable
    so the guard read and the tool decision can run concurrently."""
    return ()


async def _close_stream(stream: Any) -> None:
    """Close a client stream chain on every route exit path.

    #4317: this close also runs while the response task is being cancelled
    (client disconnect mid-stream). A plain ``await closer()`` there inherits
    the pending cancellation, so the multi-layer generator chain ends up only
    partially unwound and the rest is left to asyncgen finalization — which on
    the Workers runtime surfaces as ``RuntimeError: async generator ignored
    GeneratorExit`` in the request logs even for a 200 answer. Shielding keeps
    the whole unwinding deterministic: the close finishes, the cancellation
    still propagates.
    """
    closer = getattr(stream, "aclose", None)
    if callable(closer):
        try:
            await asyncio.shield(closer())
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="close_stream", exc=exc)
            pass


async def _chat_pc_tools_for_turn(
    request: Request, *, uid: str | None, model_id: str,
    user_text: str | None = None,
) -> tuple[Any, ...]:
    """The PC tool declaration for this turn, or an empty tuple.

    Tools require BOTH a verified PC target for this account and a resolved
    route whose catalog row declares native tools; otherwise the request keeps
    its existing shape and this turn has no PC path at all. The write tool is
    added only when the owner's own words asked for a change.
    """
    from .chat_pc_drive import pc_tools_for_turn, pc_tool_entry_available

    if not await pc_tool_entry_available(request, uid=uid, model_id=model_id):
        from .chat_pc_exclusion import pc_tool_omission_reason
        request.state.pc_tool_omission_reason = await pc_tool_omission_reason(
            request, uid=uid, model_id=model_id,
        )
        return ()
    request.state.pc_tool_omission_reason = None
    return pc_tools_for_turn(user_text)


def _last_user_text(messages: Any) -> str:
    """The current turn's own words, which decide whether write is declared."""
    for message in reversed(messages or ()):
        if isinstance(message, Mapping) and message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else ""
    return ""


async def _no_connector_tools() -> tuple[Any, ...]:
    """A project turn is never offered a connector tool."""
    return ()


def join_system_context(*parts: Any) -> str | None:
    """Join bounded system-context parts, dropping empty ones."""

    joined = "\n\n".join(
        part for part in parts if isinstance(part, str) and part.strip()
    )
    return joined or None


def automation_turn_note(request: Any, user_text: Any) -> str:
    """#10253: the off-truth for a chat turn that asks for recurring work."""

    return automation_schedule_note(
        user_text,
        source=getattr(
            request.app.state, "claw_automation_execution_target_authority", None
        ),
    )


async def _chat_connector_tools_for_turn(
    request: Request, *, uid: str | None, intent: bool, model_id: str,
) -> tuple[Any, ...]:
    """The connector READ tool declarations for this turn, or an empty tuple.

    A connector-intent turn pays the grant check (3s budget, the same
    per-user cache the connection screen seeds): explicit Google naming, or a
    broad calendar/drive read intent whose service is connected. A general
    turn declares nothing and reads nothing. The resolved route must also
    declare native tools in the B14 catalog — the same gate the PC tools pass
    — because a route without that capability fails the stream before dispatch
    (measured: execution_failed at 0.46ms on a route whose row declares no
    tools). A project turn is never offered a connector tool.
    """
    from .chat_connector_tools import connector_tools_for_turn
    from .chat_pc_drive import chat_pc_route_declares_tools

    if not intent:
        # A general turn declares nothing. The verdict is still journaled:
        # silence here is exactly what made a withheld calendar tool
        # indistinguishable from a broken one in the 11-09 investigation.
        _LOG.info("calendar_tools_offer intent=%s verdict=no_connector_intent", bool(intent))
        return ()
    route_declares_tools = await chat_pc_route_declares_tools(request, model_id)
    if not route_declares_tools:
        # #7261: a dropped offering must be visible in the journal with the
        # closed reason only — never the model, the owner, or any calendar data.
        _LOG.info(
            "calendar_tools_offer intent=%s route_tools=%s verdict=route_without_native_tools",
            bool(intent),
            bool(route_declares_tools),
        )
        return ()
    tools = await connector_tools_for_turn(request, uid=uid, intent_turn=intent)
    _LOG.info(
        "calendar_tools_offer intent=%s route_tools=%s verdict=%s tools=%d",
        bool(intent),
        bool(route_declares_tools),
        "declared" if tools else "dropped",
        len(tools),
    )
    return tools


async def _connector_tool_lane(
    request: Request, *, tool_name: str, tool_arguments: Any,
    client: Any, messages: list, skill: Any,
    reference_context: str | None, conversation_id: str | None,
    uid: str | None, store: Any, latest_user: str | None,
    timing: ChatStreamTiming, guard: TurnSaveGuard | None = None,
):
    """Execute one declared connector READ tool through the Engine, then answer.

    The Engine owns every authority decision (grant, scopes, allowlist); the
    lane only carries the closed tool identity from
    ``chat_connector_tools.CONNECTOR_TOOL_BINDINGS`` and the model's parsed
    arguments as data. The redacted tool output becomes model context for one
    plain follow-up dispatch — no tools are re-declared, so a connector read
    can never chain into another tool lane.
    """
    import time as _time

    from .chat_connector_tools import connector_tool_arguments_ok
    from .connector_tool_engine_client import ConnectorToolEngineError

    if not is_connector_tool_name(tool_name) or not connector_tool_arguments_ok(tool_arguments):
        timing.set_outcome("error")
        yield _public_sse(
            "error",
            {"error": {"code": "connector_tool_unsupported", "message": "요청한 커넥터 도구를 실행할 수 없습니다."}},
        )
        return
    if tool_name == CALENDAR_READ_TOOL_NAME:
        # #7261: the READ call is gated by the turn's one Calendar session
        # resolution (the offer decision), so the offer and the read can never
        # disagree. A turn that withheld the tool cannot read either.
        from .chat_connector_tools import calendar_read_reachable

        if not await calendar_read_reachable(request, uid=uid):
            timing.set_outcome("error")
            _LOG.info("calendar_read_session verdict=read_not_authorized")
            yield _public_sse(
                "error",
                {"error": {"code": "calendar_session_unavailable",
                           "message": "캘린더 세션을 확인할 수 없습니다."}},
            )
            return
    engine_client = getattr(request.app.state, "connector_tool_engine_client", None)
    if engine_client is None:
        timing.set_outcome("error")
        yield _public_sse(
            "error",
            {"error": {"code": "connector_tool_unavailable", "message": "커넥터 도구를 사용할 수 없습니다."}},
        )
        return
    started = _time.perf_counter()
    try:
        tool = await engine_client.execute(
            tool_name=tool_name, arguments=dict(tool_arguments),
        )
    except ConnectorToolEngineError as exc:
        timing.set_outcome("error")
        emit_stage_event(
            stage="chat.connector_tools.execute", outcome="error",
            duration_ms=(_time.perf_counter() - started) * 1000.0, code=exc.code,
        )
        yield _public_sse("error", {"error": {"code": exc.code, "message": exc.message}})
        return
    except Exception:
        timing.set_outcome("error")
        emit_stage_event(
            stage="chat.connector_tools.execute", outcome="error",
            duration_ms=(_time.perf_counter() - started) * 1000.0,
            code="connector_tool_unavailable",
        )
        yield _public_sse(
            "error",
            {"error": {"code": "connector_tool_unavailable", "message": "커넥터 도구 실행에 실패했습니다. 다시 시도해 주세요."}},
        )
        return
    if tool.get("status") == "paused":
        from .connector_tool_continuation import emit_paused_connector_tool_sse
        yield await emit_paused_connector_tool_sse(
            request, uid=uid, tool_name=tool_name, tool=tool, messages=messages,
            skill=skill, reference_context=reference_context, conversation_id=conversation_id,
            latest_user=latest_user, started_perf=started, timing=timing, public_sse=_public_sse,
        )
        return
    emit_stage_event(
        stage="chat.connector_tools.execute", outcome="ok",
        duration_ms=(_time.perf_counter() - started) * 1000.0, code=tool_name,
    )
    # The journal carries counts only (#7088): never a mail body, subject or
    # sender — the tool output itself travels to the model context alone.
    output = tool.get("output")
    result_items = None
    if isinstance(output, list):
        result_items = output
    elif isinstance(output, Mapping):
        for value in output.values():
            if isinstance(value, list):
                result_items = value
                break
    emit_stage_event(
        stage="chat.connector_tools.items", outcome="ok",
        duration_ms=0.0, code=f"items={len(result_items)}" if result_items is not None else None,
    )
    # Counts only (#7088): the host journal is stdout, so print it directly.
    print(
        f"connector_tools execute tool={tool_name} "
        f"items={len(result_items) if result_items is not None else '-'}",
        flush=True,
    )
    try:
        result_json = json.dumps(output, ensure_ascii=False)
    except (TypeError, ValueError):
        result_json = json.dumps({"unreadable": True}, ensure_ascii=False)
    result_json = cut_connector_result(
        result_json, await connector_result_context_chars(request, uid))
    result_context = "[connector:" + tool_name + " 결과]\n" + result_json

    follow = stream_with_followup(request, uid, client, _close_stream,
        messages,
        skill=skill,
        additional_system_context=(
            reference_context + "\n\n" if reference_context else ""
        ) + result_context,
    )
    answer_parts: list[str] = []
    try:
        while True:
            try:
                event = await anext(follow)
            except StopAsyncIteration:
                timing.set_outcome("error")
                ended = ("malformed_upstream", "AI 응답 형식을 확인할 수 없습니다. 다시 시도해 주세요.") if answer_parts else (
                    "empty_upstream_answer", "AI가 표시할 답변을 만들지 못했습니다. 다시 시도해 주세요.")
                yield _public_sse("error", {"error": {"code": ended[0], "message": ended[1]}})
                return
            if getattr(event, "delta_thought", None):
                yield _public_sse("thought", {"text": event.delta_thought})
                continue
            if event.delta_content:
                answer_parts.append(event.delta_content)
                yield _public_sse("delta", {"delta": event.delta_content})
            if event.done:
                break
    except ChatRuntimeError as exc:
        timing.set_outcome("error")
        yield _public_sse("error", {"error": {"code": exc.code, "message": exc.user_message}})
        return
    except asyncio.CancelledError:
        raise
    except Exception:
        timing.set_outcome("error")
        yield _public_sse(
            "error",
            {"error": {"code": "upstream_route_error", "message": "답변을 불러오지 못했습니다. 다시 시도해 주세요."}},
        )
        return
    answer = "".join(answer_parts)
    if not answer:
        timing.set_outcome("error")
        yield _public_sse(
            "error",
            {"error": {"code": "empty_upstream_answer", "message": "AI가 표시할 답변을 만들지 못했습니다. 다시 시도해 주세요."}},
        )
        return
    timing.set_outcome("tool_lane")
    stored_answer = strip_turn_status_footer(answer)
    done_payload: dict[str, Any] = {"done": True, **turn_status_fields(answer)}
    guard = guard or TurnSaveGuard(store, uid, conversation_id, latest_user)
    if answer_cut_short(event):
        done_payload.update(await keep_cut_answer(guard, answer))
    elif uid is not None and store is not None and latest_user:
        try:
            saved_id = await guard.success(stored_answer, retry=True)
        except Exception as exc:
            saved_id = None
            done_payload.update(answer_not_saved(request, exc, stage="connector_answer"))
        if saved_id is not None:
            done_payload["conversation_id"] = saved_id
        from .claw_general_run_history import project_completed_chat_turn as _p7297; await _p7297(request, user_text=latest_user, answer=stored_answer, conversation_id=saved_id, action="connector")  # #7297 공통 실행 기록 투영
    yield _public_sse("done", done_payload)


def _model_history_incomplete() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "conversation_context_incomplete",
                   "message": "이전 대화 원문을 복원할 수 없습니다. 원문을 다시 입력하거나 새 대화를 시작해 주세요."}},
        status_code=409,
    )


def _model_history_too_large() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "model_context_transport_limit",
                   "message": "전체 대화가 서버 전송 안전 용량을 초과했습니다. 새 대화를 시작하거나 문맥을 나눠 주세요."}},
        status_code=413,
    )


def _custom_error_response(exc: CustomProviderError, guard: TurnSaveGuard) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": exc.code, "message": exc.user_message}, **guard.failure_fields},
        status_code=exc.status_code,
    )


def _custom_selection_unsupported(exc: CustomProviderSelectionError) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "custom_provider_unsupported", "message": str(exc)}},
        status_code=422,
    )


async def _complete_custom_chat(
    request: Request,
    *,
    uid: str,
    selection: CustomModelSelection,
    messages: list[dict[str, str]],
    reference_context: str | None,
    conversation_id: str | None = None,
) -> dict[str, Any]:
    """Route an owner's key directly to the explicitly selected provider."""
    return await complete_request_custom(
        request,
        uid=uid,
        selection=selection,
        messages=messages,
        reasoning_effort=selection.reasoning_effort,
        system_context=reference_context,
        conversation_id=conversation_id,
        raw_ip=request.headers.get("cf-connecting-ip"),
    )


async def _restore_owner_chat_model_messages(
    store: HistoryStore,
    owner_id: str,
    conversation_id: str,
    verified_conversation: dict[str, Any],
    browser_messages: list[dict[str, str]],
    *,
    owned_context: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Never use displayed D1 excerpts or untrusted browser history as model truth.

    The last user turn is the new submitted prompt. All previous turns are
    obtained exclusively from the owner-scoped server store; browsers cannot
    replace existing assistant turns or smuggle a preview as full context.
    ``owned_context`` is an already-fetched full-context projection (the stream
    route reads it in parallel with the existence check); when it is absent the
    projection is fetched here exactly as before.
    """
    newest = next((item for item in reversed(browser_messages) if item["role"] == "user"), None)
    if newest is None:
        raise HistoryContextIncomplete("new user turn is missing")
    if owned_context is not None:
        owned = owned_context
    else:
        get_full = getattr(store, "get_conversation_model_context", None)
        # D1 production always implements the private full-context projection;
        # older test-only/in-memory stores retain their already-owner-scoped data.
        owned = await get_full(owner_id, conversation_id, product_scope=PRODUCT_SCOPE_CHAT) if callable(get_full) else verified_conversation
    if owned is None or owned.get("id") != conversation_id:
        raise HistoryContextIncomplete("owner model conversation unavailable")
    rows = owned.get("messages")
    if not isinstance(rows, list):
        raise HistoryContextIncomplete("saved model conversation is malformed")
    normalized: list[dict[str, str]] = []
    byte_total = len(newest["content"].encode("utf-8"))
    for row in rows:
        if not isinstance(row, dict) or row.get("role") not in {"user", "assistant"}:
            raise HistoryContextIncomplete("saved model conversation has invalid role")
        content = row.get("content")
        if not isinstance(content, str) or not content.strip():
            raise HistoryContextIncomplete("saved model conversation has invalid text")
        if len(content) == MAX_HISTORY_MESSAGE_CHARS and content.endswith(HISTORY_PREVIEW_SUFFIX):
            raise HistoryContextIncomplete("saved model context is an incomplete preview")
        byte_total += len(content.encode("utf-8"))
        if byte_total > MAX_MODEL_CONTEXT_BYTES:
            raise OverflowError("owned model conversation exceeds transport guard")
        normalized.append({"role": row["role"], "content": content})
    if byte_total > MAX_MODEL_CONTEXT_BYTES:
        raise OverflowError("owned model conversation exceeds transport guard")
    normalized.append(dict(newest))
    return normalized


async def api_chat_stream(request: Request):
    timing = ChatStreamTiming()
    try:
        response = await _api_chat_stream_body(request, timing)
        from .orchestration_routes import _emit_turn_summary, _result_code, _stream_turn_summary

        if not isinstance(response, StreamingResponse):
            # A JSON rejection never enters a response generator: log how far
            # this request got. A streaming response logs from its own body.
            timing.emit()
            _emit_turn_summary(request, timing, _result_code(response))
        else:
            _stream_turn_summary(request, response, timing, ended=timing.ended_code)
        return response
    except CentralRouteUnavailable:  # #10034: blocks unread, refused as "try again"
        timing.emit()
        return options_unavailable()
    except Exception:
        timing.emit()
        raise


async def _api_chat_stream_intake(request: Request, timing: ChatStreamTiming):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if (
                MAX_BROWSER_BODY_BYTES is not None
                and int(content_length) > MAX_BROWSER_BODY_BYTES
            ):
                return _too_large_response(), None
        except ValueError:
            _journal_browser_refusal("content_length_invalid")
            return JSONResponse({"error": {"code": "invalid_request", "message": "요청 형식이 올바르지 않습니다."}}, status_code=422), None
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_BROWSER_BODY_BYTES)
    except RequestBodyTooLarge:
        return _too_large_response(), None

    try:
        raw = (_decode_completed_binary_attachment(body) if request.url.path == "/api/chat" and request.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/octet-stream" else json.loads(body.decode("utf-8")))
        from .chat_pc_session import malformed_turn_error
        session_denial = malformed_turn_error(request, raw)
        if session_denial is not None:
            return session_denial, None
        messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom = await _validate_payload_async(raw, file_resolver=file_resolver(request))
        request.state.chat_product_surface = declared_product_surface(raw, request)
        if custom is None:
            # No-tier browser clients resolve the Free product tier; an
            # explicit browser tier rides the request context.
            selected_model, messages = _apply_b62_model_policy(
                messages,
                tier_id=raw.get("tier", "free"),
            )
        else:
            selected_model = custom.model
    except (UnicodeDecodeError, json.JSONDecodeError, BrowserRequestError, ValueError) as exc:
        _journal_browser_refusal(_browser_refusal_reason(exc))
        message = str(exc) if isinstance(exc, BrowserRequestError) else "요청 형식이 올바르지 않습니다."
        return JSONResponse({"error": {"code": exc.code if isinstance(exc, BrowserRequestError) else "invalid_request", "message": message}}, status_code=422), None
    timing.mark("validated")

    if tool_request is not None or attachments:
        _journal_browser_refusal("streaming_unsupported")
        return JSONResponse(
            {"error": {"code": "streaming_unsupported", "message": "스트리밍 채팅은 현재 일반 텍스트 질문만 지원합니다."}},
            status_code=422,
        ), None

    uid = current_user_id(request) if auth_ready(request) else None
    # Owner decision 2026-11-05: Chat/Claw AI answers are signed-in only.
    if uid is None and getattr(getattr(request.app.state, "settings", None), "runtime_mode", None) != "mock":
        return _login_required_response(), None
    if custom is not None and uid is None:
        return JSONResponse(
            {"error": {"code": "unauthorized", "message": "PADIEM Custom을 사용하려면 로그인이 필요합니다."}},
            status_code=401,
        ), None
    session_denial = reserved_session_denial(request, raw, messages, plain_turn=custom is None and browser_project_id is None)
    if session_denial is not None:
        return session_denial, None
    if "tier" in raw:
        if raw.get("tier") == "admin":
            admin_denial = await selected_admin_denial(request, uid)
            if admin_denial is not None:
                return admin_denial, None
        else:
            tier_denial = await selected_grade_denial(request, uid, raw["tier"])
            if tier_denial is not None:
                return tier_denial, None
    key_card_response = await chat_key_card_turn(request, messages, uid, conversation_id, browser_project_id, stream=True, timing=timing)
    if key_card_response is not None:
        return key_card_response, None
    if custom is None:
        refusal, plan = await prepare_conversation_turn(request, uid, raw, _last_user_text(messages), conversation_id)
        if refusal is not None:
            return refusal, None
        request.state.conversation_model_plan = plan
    store: HistoryStore | None = getattr(request.app.state, "history_store", None)
    project_file_store: ProjectFileStore | None = request.app.state.project_file_store
    if browser_project_id is not None and uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "프로젝트를 사용하려면 로그인이 필요합니다."}}, status_code=401), None
    return None, (raw, messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom, selected_model, uid, store, project_file_store)

async def _api_chat_stream_context(request: Request, timing: ChatStreamTiming, uid, store, project_file_store, messages, conversation_id, browser_project_id, raw):
    effective_project_id = browser_project_id
    if uid is not None and store is not None and conversation_id is not None:
        # The existence check and the private full-context projection are two
        # independent owner-scoped reads of the same conversation: run them
        # concurrently so a stored thread does not pay both serially.
        existing_task = store.get_conversation(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
        get_full = getattr(store, "get_conversation_model_context", None)
        model_context_task = (
            get_full(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
            if callable(get_full) else None
        )
        if model_context_task is not None:
            existing_conversation, owned_context = await asyncio.gather(existing_task, model_context_task, return_exceptions=True)
            # The existence check keeps its old precedence and its own error
            # contract; the projection read keeps the restore contract's
            # exception types (incomplete 409, overflow 413, else 503).
            if isinstance(existing_conversation, BaseException):
                return _history_unavailable(), None
            if existing_conversation is None:
                return _conversation_not_found(), None
            if isinstance(owned_context, BaseException):
                if isinstance(owned_context, HistoryContextIncomplete):
                    return _model_history_incomplete(), None
                if isinstance(owned_context, OverflowError):
                    return _model_history_too_large(), None
                return _history_unavailable(), None
        else:
            try:
                existing_conversation = await existing_task
            except Exception as exc:
                log_swallowed_failure(_LOG, event="chat_routes", stage="stream_context_existing", exc=exc)
                return _history_unavailable(), None
            owned_context = None
        if existing_conversation is None:
            return _conversation_not_found(), None
        stored_project_id = existing_conversation.get("project_id")
        if stored_project_id is not None and not isinstance(stored_project_id, str):
            return _conversation_not_found(), None
        if browser_project_id is not None and browser_project_id != stored_project_id:
            return _conversation_not_found(), None
        if browser_project_id is None:
            effective_project_id = stored_project_id
        try:
            messages = await _restore_owner_chat_model_messages(
                store, uid, conversation_id, existing_conversation, messages,
                owned_context=owned_context,
            )
        except HistoryContextIncomplete:
            return _model_history_incomplete(), None
        except OverflowError:
            return _model_history_too_large(), None
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="stream_context_model_messages", exc=exc)
            return _history_unavailable(), None
    timing.mark("history")

    project = None
    project_context = None
    project_files_context = None
    project_files_used = 0
    if effective_project_id is not None:
        if uid is None or store is None:
            return JSONResponse({"error": {"code": "unauthorized", "message": "프로젝트를 사용하려면 로그인이 필요합니다."}}, status_code=401), None
        # The project row and its file listing are independent reads: start
        # both now, await each with its own error contract.
        project_task = store.get_project(uid, effective_project_id)
        files_task = (
            project_file_store.list_files(uid, effective_project_id)
            if project_file_store is not None else None
        )
        try:
            project = await project_task
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="stream_context_project", exc=exc)
            return _history_unavailable(), None
        if project is None:
            return _project_not_found(), None
        project_context = build_project_context(project)
        if files_task is not None:
            try:
                project_files = await files_task
            except Exception as exc:
                log_swallowed_failure(_LOG, event="chat_routes", stage="stream_context_project_files", exc=exc)
                return _project_files_unavailable(), None
            project_files_context, project_files_used = build_project_files_context(project_files)
    timing.mark("project")

    reference_context = combine_reference_context(project_context, project_files_context, None)
    history_error, history_use, reference_context = await maybe_history_reference(request, raw, conversation_id, reference_context)
    if history_error is not None: return history_error, None
    return None, (effective_project_id, project, project_context, project_files_context, project_files_used, reference_context, messages, history_use)

async def _api_chat_stream_custom(request, timing, custom, uid, store, conversation_id, effective_project_id, messages, reference_context, card_guide: str = ""):
    # PADIEM Custom: the owner's key goes directly to the explicitly selected
    # provider. No B14 binding/router/registry/default/fallback/secret lookup
    # happens on this path, so it stays usable while B14 is unavailable.
    if custom is not None:
        custom_user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), None)
        guard = TurnSaveGuard(store, uid, conversation_id, custom_user, effective_project_id)
        try:
            async with KeepQuestion(guard, (CustomProviderSelectionError,)):
                custom_result = await _complete_custom_chat(
                    request, uid=uid, selection=custom, messages=messages,
                    reference_context=join_system_context(reference_context, card_guide),
                    conversation_id=conversation_id,
                )
        except CustomProviderSelectionError as exc:
            return _custom_selection_unsupported(exc)
        except CustomProviderError as exc:
            return _custom_error_response(exc, guard)
        custom_answer = strip_turn_status_footer(custom_result["answer"]); custom_turn_fields = turn_status_fields(custom_result["answer"])

        async def custom_body_iterator():
            yield _public_sse("delta", {"delta": custom_answer})
            custom_done: dict[str, Any] = {"done": True}
            if uid is not None and store is not None and custom_user:
                try:
                    saved_id = await guard.success(custom_answer, retry=True)
                except HistoryForbidden:
                    yield _public_sse(
                        "error",
                        {"error": {"code": "conversation_not_found", "message": "대화를 찾을 수 없습니다."}},
                    )
                    return
                except Exception as exc:
                    saved_id = None
                    custom_done.update(answer_not_saved(request, exc, stage="custom_stream_answer"))
                if saved_id is not None:
                    custom_done["conversation_id"] = saved_id
                    if effective_project_id is not None:
                        custom_done["project_id"] = effective_project_id
                from .claw_general_run_history import project_completed_chat_turn as _p7297; await _p7297(request, user_text=custom_user, answer=custom_answer, conversation_id=saved_id)
            yield _public_sse("done", {**custom_done, **custom_turn_fields})

        async def custom_timing_iterator():
            try:
                async for chunk in custom_body_iterator():
                    yield chunk
            except (asyncio.CancelledError, GeneratorExit) as exc:
                await guard.interrupt(exc, custom_answer)
                raise
            finally:
                timing.emit()

        return _api_chat_stream_response(custom_timing_iterator())
    return None

async def _pc_work_context_preflight(request, uid):
    """Best-effort PC work context for a chat preflight; failure is logged."""
    if uid is None:
        return None
    from .pc_work_context import build_pc_work_context_text

    try:
        result = await build_pc_work_context_text(request, owner_id=uid)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_routes", stage="pc_preflight", exc=exc)
        return None
    return result if isinstance(result, str) else None


async def _api_chat_stream_preflight(request, timing, uid, messages, reference_context):
    latest_user_text = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    identity_question = is_padiem_identity_question(latest_user_text)

    async def _drive_preflight() -> tuple[str | None, tuple[dict[str, str], ...]]:
        # Explicit Google connector naming belongs to the connector lane (or
        # its own connection guidance). The generic Drive grounding must not
        # pre-empt it with a query-error or a Drive-specific 409.
        if identity_question or google_connector_intent(latest_user_text):
            return (None, ())
        return await drive_general_grounding(request, latest_user_text)

    async def _pc_preflight() -> str | None:
        return await _pc_work_context_preflight(request, uid)

    async def _usage_preflight():
        if not request.app.state.usage_gate_enforced:
            return None
        usage_gate: UsageGate = request.app.state.usage_gate
        return await usage_gate.authorize(
            raw_ip=request.headers.get("cf-connecting-ip"),
            user_id=uid,
        )

    # Drive/PC context, the PC work context and the usage-gate decision are
    # independent of one another: one gather instead of two serial waits. The
    # gate's own exception still propagates (never swallowed into a skip).
    drive_result, pc_work_result, usage_decision = await asyncio.gather(
        _drive_preflight(), _pc_preflight(), _usage_preflight(), return_exceptions=True,
    )
    timing.mark("preflight")

    if isinstance(drive_result, DriveGroundingError):
        return JSONResponse({"error": {"code": drive_result.code, "message": drive_result.message}}, status_code=drive_result.status_code), None

    if isinstance(drive_result, BaseException):
        drive_result = (None, ())

    drive_context, drive_sources = drive_result if isinstance(drive_result, tuple) else (None, ())
    if drive_context:
        reference_context = (reference_context + "\n\n" if reference_context else "") + drive_context
    if isinstance(pc_work_result, str):
        reference_context = (
            reference_context + "\n\n" if reference_context else ""
        ) + pc_work_result

    if isinstance(usage_decision, BaseException):
        raise usage_decision
    if usage_decision is not None and not usage_decision.allowed:
        return _usage_denied_response(usage_decision), None
    timing.mark("usage")
    return None, (latest_user_text, identity_question, drive_context, drive_sources, pc_work_result, reference_context)

def _calendar_turn_key(request, raw, uid, conversation_id, messages, latest_user_text, timezone_name) -> str:
    """일정 등록 열쇠. 같은 열쇠의 등록은 한 번만 남는다.

    화면이 요청마다 정한 번호가 있으면 그 번호로 정한다. 다시 보낼 때는 대화 번호와 앞선 글의
    수가 달라질 수 있어 넣지 않는다. 번호가 없는 옛 화면은 전과 같다.
    """
    client_turn_id = raw.get("calendar_turn_id")
    if not isinstance(client_turn_id, str):
        client_turn_id = request.headers.get("X-Padiem-Calendar-Turn-Id")
    if not isinstance(client_turn_id, str) or not client_turn_id or len(client_turn_id) > 128:
        client_turn_id = None
    material = "|" + client_turn_id if client_turn_id is not None else ""
    place = "turn" if client_turn_id is not None else str(conversation_id or "anon") + "-" + str(len(messages))
    return "chat-" + str(uid) + "-" + place + "-" + (__import__("hashlib").sha256("|".join((str(latest_user_text), str(timezone_name or ""), material)).encode("utf-8")).hexdigest()[:16])

async def _api_chat_stream_calendar(request, timing, uid, messages, conversation_id, store, latest_user_text, raw, browser_project_id):
    timezone_name = raw.get("timezone") if isinstance(raw.get("timezone"), str) else None
    calendar_store = getattr(request.app.state, "calendar_store", None)
    util_scope = declared_util_scope(raw)
    calendar_ask = calendar_turn(messages, timezone_name=timezone_name, util_scope=util_scope)
    # A connector question belongs to the connector READ tools on this same
    # turn, never to the workspace-native calendar store. Explicit Google
    # naming always qualifies; a broad read intent qualifies only when the
    # named service's grant is connected.
    if browser_project_id is None:
        google_connector_turn = await google_connector_turn_for_text(
            request, uid=uid, user_text=calendar_ask.text,
        )
    else:
        # A project turn is never offered a connector tool; keep its existing
        # explicit-Google/native-calendar behavior without broad promotion.
        google_connector_turn = google_connector_intent(latest_user_text)
    needs_native_calendar = calendar_ask.op != "none"
    # #7088 후속: a granted user's calendar READ ask ("내일 일정 뭐야") is
    # served by the connected Google Calendar (google_connector_turn is
    # grant-gated above), so the native branch steps aside. CREATE asks
    # ("일정 등록해줘") stay with the workspace-native store — the connector
    # is READ-only.
    # #7273: the internal PADIEM calendar and the external Google calendar are
    # separate products, so one ask is answered by exactly one of them. Naming
    # the external one hands the turn to the connector lane (grant active) or
    # states the missing connection; the internal branch keeps every ask that
    # does not name it, byte for byte as before.
    google_calendar_explicit = bool(
        browser_project_id is None and google_calendar_named(latest_user_text)
    )
    recommended_connect_note: str | None = None
    native_read_moved_to_connector = external_calendar_answers(
        calendar_ask.text, calendar_ask.op, connector_turn=google_connector_turn,
        project_turn=browser_project_id is not None)
    if google_calendar_explicit:
        if await calendar_read_reachable(request, uid=uid):
            _LOG.info("calendar_branch verdict=google_named_granted")
        else:
            from .pc_dispatch_wait_window import request_language

            recommended_connect_note = (
                GOOGLE_CALENDAR_CONNECT_NOTE
                if request_language(request) == "ko"
                else connector_connect_text(("calendar",), language="en")
            )
            _LOG.info("calendar_branch verdict=google_named_no_grant")
    if needs_native_calendar and calendar_store is None and not native_read_moved_to_connector:
        return JSONResponse({"error": {"code": "calendar_store_unavailable", "message": "Calendar storage is unavailable"}}, status_code=503), None, None
    if needs_native_calendar and not native_read_moved_to_connector:
        try:
            turn_key = _calendar_turn_key(request, raw, uid, conversation_id, messages, latest_user_text, timezone_name)
            native_result = await try_native_calendar_chat(
                request, calendar_store, uid,
                messages, timezone_name=timezone_name,
                turn_key=turn_key,
            )
        except NativeCalendarAdapterError as exc:
            return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status_code), None, None
        except Exception:
            native_result = None
        if native_result is None:
            return JSONResponse({"error": {"code": "calendar_unavailable", "message": "native calendar unavailable"}}, status_code=503), None, None
        if native_result is not None:
            answer = strip_turn_status_footer(str(native_result.get("answer", ""))); native_turn_fields = turn_status_fields(str(native_result.get("answer", "")))
            async def native_body_iterator():
                yield _public_sse("delta", {"delta": answer})
                if uid is not None and store is not None and latest_user_text:
                    done_payload = {"done": True, **native_turn_fields}
                    try:
                        saved_id = await TurnSaveGuard(store, uid, conversation_id, latest_user_text).success(answer, retry=True)
                    except Exception as exc:
                        saved_id = None
                        done_payload.update(answer_not_saved(request, exc, stage="calendar_stream_answer"))
                    if saved_id is not None:
                        done_payload["conversation_id"] = saved_id
                    yield _public_sse("done", done_payload)
                    return
                yield _public_sse("done", {"done": True, **native_turn_fields})
            async def native_timing_iterator():
                try:
                    async for chunk in native_body_iterator():
                        yield chunk
                finally:
                    timing.emit()

            return _api_chat_stream_response(native_timing_iterator()), None, None

    if recommended_connect_note is not None:
        # The external calendar was named and no READ grant exists. Answer
        # with the connection guidance instead of dispatching: the model has
        # no calendar data on this turn and must not describe one.
        return direct_note_sse_response(
            recommended_connect_note, timing=timing, uid=uid, store=store,
            conversation_id=conversation_id, user_text=latest_user_text,
        ), None, None

    guide_response = await api_chat_stream_connection_guide(
        request, timing, uid, raw, browser_project_id, latest_user_text,
        conversation_id, store,
    )
    if guide_response is not None:
        return guide_response, None, None
    timing.mark("calendar")
    return None, util_scope, google_connector_turn

async def _api_chat_stream_grounding(request, timing, messages, skill, reference_context, drive_context, identity_question, pc_work_result, util_scope, raw):
    auto_grounding: AutoGroundingService = request.app.state.auto_grounding
    grounding_notice = {}
    auto_plan = None
    try:
        auto_plan = None if (drive_context or identity_question) else await auto_grounding.prepare(
            messages,
            skill=skill,
            additional_system_context=reference_context,
            util_scope=util_scope,
            **({"explicit_search": True} if raw.get("web_search") else {}),
        )
    except GroundingError as exc:
        grounding_notice = grounding_fallback_fields(exc)
    if getattr(auto_plan, "error", None) is not None:
        grounding_notice = grounding_fallback_fields(auto_plan.error)
    if auto_plan is not None and auto_plan.prepared is not None:
        # prepared.context already carries the additional_system_context handed
        # to prepare(), including the verified PC state; do not append it again.
        reference_context = auto_plan.prepared.context

    client: B14Client = request.app.state.b14_client
    timing.mark("grounding")
    return grounding_notice, auto_plan, reference_context, client

async def _api_chat_stream_dispatch_prepare(request, timing, client, messages, uid, browser_project_id, google_connector_turn, skill, reference_context, tier_binding, card_guide: str = ""):
    tier_id, route_model = tier_binding
    policy = resolve_request_model_policy(messages)
    # The dispatch guard, the PC tool offer and the connector READ offer
    # are independent reads: run them concurrently instead of paying them
    # serially before dispatch. The connector check is bounded (30s cache,
    # 300ms budget) and declares nothing on a slow or failed check.
    guard, pc_tools, connector_tools = await asyncio.gather(
        create_guard_from_request(
            request,
            policy.model_id,
            request.app.state.central_model_policy_store,
            request.app.state.b14_catalog_source,
        ),
        _chat_pc_tools_for_turn(request, uid=uid, model_id=policy.model_id, user_text=_last_user_text(messages))
        if browser_project_id is None else _no_pc_tools(),
        _chat_connector_tools_for_turn(request, uid=uid, intent=google_connector_turn, model_id=policy.model_id)
        if browser_project_id is None else _no_connector_tools(),
    )
    if isinstance(guard, BaseException):
        raise guard
    if isinstance(pc_tools, BaseException):
        raise pc_tools
    if isinstance(connector_tools, BaseException):
        # The connector offer must never fail the turn: declare nothing.
        connector_tools = ()
    # A connector-intent turn that answers without its tools must not
    # invent schedules, files or mail: the bounded note makes the model
    # state the miss instead (#7088 후속).
    connector_note = (
        CONNECTOR_UNAVAILABLE_NOTE
        if google_connector_turn and not connector_tools else ""
    )
    client = apply_guard_to_client(client, guard)
    pc_tools, tool_choice = pressed_pc_tools(request, pc_tools, _last_user_text(messages), other_tools=connector_tools)
    request.state.offered_pc_tools = frozenset(getattr(tool, "name", None) for tool in pc_tools)
    turn_tools = pc_tools + connector_tools
    # #7165: the context sentence follows the tools on this turn (PC tools
    # present or absent), so the model can never answer "remote AI cannot
    # reach the computer" on a PC-capable turn, and never invents PC
    # capability on a turn without the tools.
    turn_user_text = _last_user_text(messages)
    note_applies = pc_note_applies(turn_user_text, pc_tools)
    pc_connected = bool(pc_tools)
    if note_applies and not pc_connected:
        from .chat_pc_drive import chat_pc_connection_available
        pc_connected = await chat_pc_connection_available(request, uid=uid)
    pc_note = (
        pc_turn_note(
            pc_tools, pc_connected=pc_connected,
            omitted_reason=(
                "project_turn" if browser_project_id is not None
                else getattr(request.state, "pc_tool_omission_reason", None)
            ),
        ) if note_applies else ""
    )
    # #10253: a turn that asks for recurring work gets the server's own truth
    # about scheduled execution while the switch is off (empty when it is on or
    # the turn is unrelated), so the model cannot promise a daily run.
    automation_note = automation_turn_note(request, turn_user_text)
    # #5573 (3-B-2): only a verified PC account on a tools-declaring route
    # receives the PC tools; every other turn keeps the request bytes it
    # had before this slice. A project turn runs on its own reference
    # context and is never offered a PC tool, so it can neither be deferred
    # nor handed to the PC lane. Connector READ tools join the same
    # declaration only when the bounded grant check said "granted".
    stream = stream_with_followup(request, uid, client, _close_stream,
        messages,
        skill=skill,
        additional_system_context=join_system_context(reference_context, pc_note, ask_note(request), connector_note, automation_note, card_guide),
        **({"tools": turn_tools, "tool_choice": tool_choice} if turn_tools else {}),
    )
    timing.mark("lane")
    latest_user = next((item["content"] for item in reversed(messages) if item["role"] == "user"), None)
    return tier_id, route_model, policy, client, stream, latest_user

def _api_chat_stream_response(body_iterator, background=None):
    return StreamingResponse(
        body_iterator,
        status_code=200,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-store",
            "X-Accel-Buffering": "no",
        },
        background=background,
    )

def _note_stream_turn_metrics(request, raw, conversation_id, messages, reference_context, auto_plan):
    from .orchestration_routes import note_turn_metrics

    turn_evidence = _public_evidence(auto_plan.prepared.evidence) if auto_plan is not None and auto_plan.prepared is not None else []
    note_turn_metrics(request, raw, conversation_id=conversation_id, messages=messages, context=reference_context, evidence=turn_evidence)
    return turn_evidence


async def _api_chat_stream_body(request: Request, timing: ChatStreamTiming):
    intake_response, intake_values = await _api_chat_stream_intake(request, timing)
    if intake_response is not None: return intake_response
    raw, messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom, selected_model, uid, store, project_file_store = intake_values
    sent_messages = messages  # 화면이 보낸 글에는 확인 카드의 말이 있고, 저장된 대화에는 없다.
    context_response, context_values = await _api_chat_stream_context(request, timing, uid, store, project_file_store, messages, conversation_id, browser_project_id, raw)
    if context_response is not None: return context_response
    effective_project_id, project, project_context, project_files_context, project_files_used, reference_context, messages, history_use = context_values
    custom_response = await _api_chat_stream_custom(request, timing, custom, uid, store, conversation_id, effective_project_id, messages, reference_context, card_guide=declared_card_guide(raw))
    if custom_response is not None: return with_history_reference_header(custom_response, history_use)
    preflight_response, preflight_values = await _api_chat_stream_preflight(request, timing, uid, messages, reference_context)
    if preflight_response is not None: return preflight_response
    latest_user_text, identity_question, drive_context, drive_sources, pc_work_result, reference_context = preflight_values
    front_response = await chat_pc_front(request, uid=uid, raw=raw, messages=sent_messages, stored_messages=messages, user_text=latest_user_text, conversation_id=conversation_id, store=store, project_turn=browser_project_id is not None, timing=timing)
    if front_response is not None: return front_response
    pc_turn = await begin_pc_turn(request, uid=uid, store=store, raw=raw, messages=messages, user_text=latest_user_text, conversation_id=conversation_id, eligible=browser_project_id is None and declared_util_scope(raw) is None)
    if pc_turn.reply is not None: return _as_chat_stream(JSONResponse(pc_turn.reply), timing)
    messages, latest_user_text = pc_turn.messages, pc_turn.user_text
    calendar_response, util_scope, google_connector_turn = await _api_chat_stream_calendar(request, timing, uid, messages, conversation_id, store, latest_user_text, raw, browser_project_id)
    if calendar_response is not None: return calendar_response
    await record_util_for_request(request, util_scope)
    grounding_notice, auto_plan, reference_context, client = await _api_chat_stream_grounding(request, timing, messages, skill, reference_context, drive_context, identity_question, pc_work_result, util_scope, raw)
    skill_error, skill_use, reference_context = await maybe_chat_skill_context(request, raw, latest_user_text, reference_context)
    if skill_error is not None:
        return skill_error
    turn_evidence = _note_stream_turn_metrics(request, raw, conversation_id, messages, reference_context, auto_plan)
    bind_followup(request, conversation_id, effective_project_id)
    async with chat_request_tier_context(request, raw.get("tier", "free")) as tier_binding:
        tier_id, route_model = tier_binding
        tier_id, route_model, policy, client, stream, latest_user = await _api_chat_stream_dispatch_prepare(request, timing, client, messages, uid, browser_project_id, google_connector_turn, skill, reference_context, tier_binding, card_guide=declared_card_guide(raw))

        latest_user = pc_turn.said or latest_user
        answer_sources = turn_sources(drive_sources, turn_evidence)
        guard = TurnSaveGuard(store, uid, conversation_id, latest_user, effective_project_id, assistant_sources=answer_sources, notice_language=request_language(request))  # #9673

        async def body_iterator():
            nonlocal stream, client
            # The model dispatch runs here, after the response headers and the
            # accepted frame are already on the wire: a slow first token can
            # no longer hold the browser's first byte hostage. The server-
            # resolved tier binding is re-bound for this response task because
            # identity and policy read the request tier at dispatch time.
            with request_tier_context(tier_id, model_id=route_model), conversation_turn_scope(turn_options_for_request(request)):
                timing.mark("dispatch")
                yield _public_sse("meta", {"stream": True})
                timing.mark("flushed")
                answer_parts: list[str] = []
                progress = ProgressFrameBuilder()  # 한 차례의 차례 번호는 여기 하나가 매긴다.
                answer_progress_sent = False

                def answer_started() -> dict[str, Any] | None:
                    nonlocal answer_progress_sent
                    if answer_progress_sent:
                        return None
                    answer_progress_sent = True
                    return progress.frame("answer_started")

                async def _fail(code: str, *, started: bool, message=None):
                    payload = await failed_stream_turn_payload(
                        guard, code, started=started,
                        answer_parts=answer_parts, message=message)
                    return {**payload, **cut_answer_fields(guard, code, answer_parts, payload.get("conversation_id"))}
                try:
                    round_messages = list(messages)
                    continuations_done = 0
                    continuation_budget = MAX_AUTO_CONTINUATIONS - count_trailing_auto_continuations(messages)
                    first_byte_marked = False
                    tool_call = None
                    while True:
                        held: dict[str, Any] = {}
                        marks = {"first_byte_marked": first_byte_marked}
                        async for _kind, _payload in consume_first_visible(stream, timing, held, marks):
                            if _kind == "delta" and (_frame := answer_started()) is not None:
                                yield _public_sse("progress", _frame)
                            yield _public_sse(_kind, _payload)
                        first_byte_marked = bool(marks["first_byte_marked"])
                        if held.get("error") is not None:
                            _exc = held["error"]
                            timing.set_outcome("error")
                            yield _public_sse("error", await _fail(_exc.code, started=first_byte_marked, message=_exc.user_message))
                            return
                        if held.get("generic_error"):
                            timing.set_outcome("error")
                            yield _public_sse("error", await _fail("upstream_route_error", started=False, message="답변을 불러오지 못했습니다. 다시 시도해 주세요."))
                            return
                        if held.get("empty"):
                            timing.set_outcome("error")
                            yield _public_sse("error", await _fail("empty_upstream_answer", started=first_byte_marked))
                            return
                        tool_call = held.get("tool_call")
                        if tool_call is not None:
                            break
                        first_delta = held["first_delta"]
                        answer_parts.append(first_delta)
                        if (_frame := answer_started()) is not None:
                            yield _public_sse("progress", _frame)
                        yield _public_sse("delta", {"delta": first_delta})
                        round_start = len(answer_parts) - 1
                        _continued = False
                        async for item in _stream_with_keepalive(stream):
                            if item is _KEEPALIVE_SENTINEL:
                                yield SSE_KEEPALIVE
                                continue
                            event = item
                            if getattr(event, "delta_thought", None):
                                yield _public_sse("thought", {"text": event.delta_thought})
                            # 글을 먼저 쓴 뒤에 도구를 불러도 놓치지 않는다. 놓치면 "확인할게요"가 끝난 답이 된다.
                            if (tool_call := getattr(event, "tool_call", None)) is not None:
                                break
                            if event.delta_content:
                                answer_parts.append(event.delta_content)
                                yield _public_sse("delta", {"delta": event.delta_content})
                            if event.done:
                                round_text = "".join(answer_parts[round_start:])
                                round_fields = turn_status_fields(round_text)
                                continuations_done, answer_parts, continuation_fired = await fire_auto_continuation(request, answer_parts, round_messages, round_text=round_text, round_fields=round_fields, continuations_done=continuations_done, may_continue=round_fields.get("turn_status") == "in_progress" and continuations_done < continuation_budget)
                                if continuation_fired:
                                    yield _public_sse("continuation", {"auto_continuation_count": continuations_done, "turn_status": "in_progress"})
                                    yield _public_sse("delta", {"delta": "\n\n"})
                                    round_start = len(answer_parts)
                                    await _close_stream(stream)
                                    _, _, _, client, stream, _round_latest = await _api_chat_stream_dispatch_prepare(request, timing, client, round_messages, uid, browser_project_id, google_connector_turn, skill, reference_context, tier_binding)
                                    _continued = True
                                    break
                                done_payload: dict[str, Any] = {"done": True, **turn_status_fields("".join(answer_parts))}
                                if continuations_done:
                                    done_payload["auto_continuation_count"] = continuations_done
                                done_payload.update(grounding_notice)
                                if auto_plan is not None and auto_plan.prepared is not None:
                                    done_payload["answer_status"] = "answered_with_evidence"
                                    done_payload["evidence"] = _public_evidence(auto_plan.prepared.evidence)
                                    done_payload["tool"] = {"id": "web_search", "title": "웹 검색"}
                                if drive_sources:
                                    done_payload["answer_status"] = "answered_with_evidence"
                                    done_payload["evidence"] = answer_sources
                                if answer_cut_short(event):
                                    done_payload.update(await keep_cut_answer(guard, "".join(answer_parts), done_payload.get("evidence")))
                                elif uid is not None and store is not None and latest_user:
                                    answer = strip_turn_status_footer("".join(answer_parts))
                                    try:
                                        # #9632 후속: 방금 실패로 저장된 턴의 답변 자리를
                                        # 성공 답변으로 바꾼다(질문 중복 방지).
                                        saved_id = await guard.success(answer, done_payload.get("evidence"), retry=True)
                                    except HistoryForbidden:
                                        yield _public_sse(
                                            "error",
                                            {"error": {"code": "conversation_not_found", "message": "대화를 찾을 수 없습니다."}},
                                        )
                                        return
                                    except Exception as exc:
                                        saved_id = None
                                        done_payload.update(answer_not_saved(request, exc, stage="stream_answer"))
                                    if saved_id is not None:
                                        done_payload["conversation_id"] = saved_id
                                        if effective_project_id is not None:
                                            done_payload["project_id"] = effective_project_id
                                            done_payload["project"] = {"id": project.id, "name": project.name} if project is not None else None
                                    from .claw_general_run_history import project_completed_chat_turn as _p7297; await _p7297(request, user_text=latest_user, answer=answer, conversation_id=saved_id, action=("web_search" if done_payload.get("answer_status") == "answered_with_evidence" else "general"))  # #7297 공통 실행 기록 투영
                                if project_files_used:
                                    done_payload["project_files_used"] = project_files_used
                                yield _public_sse("done", done_payload)
                                return

                        if tool_call is not None:
                            break
                        if _continued:
                            continue
                        yield _public_sse("error", await _fail("malformed_upstream", started=True, message="AI 응답 형식을 확인할 수 없습니다. 다시 시도해 주세요."))
                        return
                    if tool_call is not None:
                        # The model asked for a PC tool instead of an answer.
                        # Stop reading the stream and let the PC lane re-verify
                        # the owner, grant and target before it executes
                        # anything. The lane's frames ride this same response.
                        await _close_stream(stream)
                        from .chat_pc_drive import (
                            _new_lane_run_id, chat_pc_plan_for_tool, execute_chat_pc_drive_lane,
                            pc_scope_notice_for_run,
                        )
                        from .pc_dispatch_wait_window import reset_wait_reason

                        selected_tool = getattr(tool_call, "name", None)
                        if isinstance(selected_tool, str) and is_connector_tool_name(selected_tool):
                            # The model asked for a connector READ tool. The
                            # Engine re-verifies the grant and scopes on its
                            # own execute path; the lane carries only the
                            # closed tool identity and the parsed arguments.
                            await _close_stream(stream)
                            async for frame in keep_connector_turn(_connector_tool_lane(
                                request,
                                tool_name=selected_tool,
                                tool_arguments=getattr(tool_call, "arguments", None),
                                client=client,
                                messages=messages,
                                skill=skill,
                                reference_context=reference_context,
                                conversation_id=conversation_id,
                                uid=uid,
                                store=store,
                                latest_user=latest_user,
                                timing=timing, guard=guard,
                            ), guard=guard, received=answer_parts, public_sse=_public_sse):
                                yield frame
                            return
                        declared_plan = (
                            chat_pc_plan_for_tool(selected_tool)
                            if isinstance(selected_tool, str) else None
                        )
                        if declared_plan is None or selected_tool not in getattr(request.state, "offered_pc_tools", ()):
                            # 이번 차례에 건네지 않은 도구는 실행하지 않는다.
                            timing.set_outcome("error")
                            yield _public_sse("error", await _fail("chat_pc_tool_unsupported", started=bool(answer_parts), message="요청한 PC 도구를 실행할 수 없습니다."))
                            return
                        if (asked := pending_question(request)) is not None:
                            # 어느 PC인지 정해지지 않았다. PC 일을 시작하지 않고 묻는다.
                            timing.set_outcome("completed")
                            yield _public_sse("delta", {"delta": asked})
                            try:
                                fields = {"conversation_id": await guard.success(asked, retry=True)}
                            except Exception as exc:
                                fields = answer_not_saved(request, exc, stage="pc_question")
                            yield _public_sse("done", {"done": True, "turn_status": "needs_confirmation", **fields})
                            return
                        from .chat_pc_tool_turn import chat_pc_tool_frames
                        from .orchestration_routes import _answer_budget_seconds, _model_first_done_fields
                        from .pc_action_context import build_pc_action_context
                        from .pc_live_answer import PcLiveAnswer

                        execution_user_text = next(
                            (item["content"] for item in reversed(policy.messages)
                             if item.get("role") == "user"),
                            None,
                        )
                        # The browser's own run handle is reused as the staged run id, so a
                        # dropped connection recovers this turn's verified result through the
                        # existing owner-scoped GET (#5567) instead of resubmitting the PC turn.
                        lane_run_id = raw.get("pc_run_id") or _new_lane_run_id()
                        lane_run_id = pc_turn.run_id or lane_run_id  # 물음 하나는 정해진 번호로 한 번만 이어진다.
                        link_run(lane_run_id)
                        reset_wait_reason()

                        def tool_done(*, saved_id, **state):
                            return _model_first_done_fields(saved_id, grounding_notice, turn_evidence, **state)

                        live_answer = PcLiveAnswer()
                        async with aclosing(chat_pc_tool_frames(
                            sent_once(pc_turn, conversation_id, execute_chat_pc_drive_lane(
                                request,
                                user_text=pc_turn.said or latest_user_text,
                                execution_user_text=execution_user_text,
                                skill=skill,
                                model_id=selected_model,
                                conversation_id=conversation_id,
                                device_id=pc_turn.device_id or raw.get("device_id"),
                                run_id=lane_run_id,
                                conversation_messages=messages,
                                pc_action_context=build_pc_action_context(
                                    messages, user_text=latest_user_text,
                                    trusted_history=(conversation_id is not None and uid is not None and store is not None),
                                    tool_results=(
                                        ("file", project_files_context), ("file", drive_context),
                                        ("web", getattr(getattr(auto_plan, "prepared", None), "context", None)),
                                    ),
                                ),
                                selected_tool=selected_tool,
                                **({"tool_arguments": given} if (given := getattr(tool_call, "arguments", None)) else {}),
                                declared_plan=declared_plan,
                                result_wait_seconds=_answer_budget_seconds(request, timing),
                                live_answer=live_answer,
                                **({"card_guide": guide} if (guide := declared_card_guide(raw)) else {}),
                            )),
                            request=request, tool_name=selected_tool, run_id=lane_run_id, progress=progress,
                            answer_started=answer_started, guard=guard, store=store, uid=uid, timing=timing,
                            done_fields=tool_done,
                            scope_notice=lambda: pc_scope_notice_for_run(request, run_id=lane_run_id),
                            live=live_answer,
                        )) as frames:
                            async for name, value in frames:
                                yield _public_sse(name, value)
                        return

                except ChatRuntimeError as exc:
                    timing.set_outcome("error")
                    yield _public_sse("error", await _fail(exc.code, started=True, message=exc.user_message))

                except (asyncio.CancelledError, GeneratorExit) as exc:
                    timing.set_outcome("cancelled")
                    await guard.interrupt(exc, partial=strip_turn_status_footer("".join(answer_parts)))  # #9673/#9591: 끊긴 턴은 받은 부분 답 또는 실패 표시를 남긴다
                    raise
                except Exception:
                    timing.set_outcome("error")
                    yield _public_sse("error", await _fail("stream_error", started=True, message="스트리밍 답변을 계속하지 못했습니다. 다시 시도해 주세요."))

                finally:
                    await _close_stream(stream)
                    timing.emit()

        return with_history_reference_header(with_skill_header(_api_chat_stream_response(body_iterator(), guard.background()), skill_use), history_use)


# #2505: the frame decoder moved to ``app/binary_attachment_frame.py`` so the
# Claw lane reads the same bytes. The module-level alias keeps every existing
# Chat import (and its test) working unchanged.
_decode_completed_binary_attachment = decode_binary_attachment_frame

async def _api_chat_intake(request: Request):
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if (
                MAX_BROWSER_BODY_BYTES is not None
                and int(content_length) > MAX_BROWSER_BODY_BYTES
            ):
                return _too_large_response(), None
        except ValueError:
            _journal_browser_refusal("content_length_invalid")
            return JSONResponse({"error": {"code": "invalid_request", "message": "요청 형식이 올바르지 않습니다."}}, status_code=422), None
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_BROWSER_BODY_BYTES)
    except RequestBodyTooLarge:
        return _too_large_response(), None

    try:
        raw = (_decode_completed_binary_attachment(body) if request.url.path == "/api/chat" and request.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "application/octet-stream" else json.loads(body.decode("utf-8")))
        from .chat_pc_session import legacy_turn_error
        session_denial = legacy_turn_error(request, raw)
        if session_denial is not None:
            return session_denial, None
        messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom = await _validate_payload_async(raw, file_resolver=file_resolver(request))
        request.state.chat_product_surface = declared_product_surface(raw, request)
        if custom is None:
            # No-tier browser clients resolve the Free product tier; an
            # explicit browser tier rides the request context.
            selected_model, messages = _apply_b62_model_policy(
                messages,
                tier_id=raw.get("tier", "free"),
            )
        else:
            selected_model = custom.model
    except (UnicodeDecodeError, json.JSONDecodeError, BrowserRequestError, ValueError) as exc:
        _journal_browser_refusal(_browser_refusal_reason(exc))
        message = str(exc) if isinstance(exc, BrowserRequestError) else "요청 형식이 올바르지 않습니다."
        return JSONResponse({"error": {"code": exc.code if isinstance(exc, BrowserRequestError) else "invalid_request", "message": message}}, status_code=422), None

    settings: Settings = request.app.state.settings
    selected_model = await resolve_free_image_fallback(request, selected_model, attachments)
    if settings.runtime_mode == "b14" and any(isinstance(item, ImageAttachment) for item in attachments):
        # Owner decision 2026-12-17: B14 moves an image turn to the grade's own
        # image order, so a grade with an order is served whatever its text
        # model is. A caller's own model keeps the model check alone.
        image_grade = raw.get("tier", "free") if custom is None else None
        if not model_supports(selected_model, "image") and not tier_image_model_ids(image_grade):
            return JSONResponse(
                {
                    "error": {
                        "code": "image_model_unavailable",
                        "message": "현재 선택된 AI 모델은 사진 입력을 지원하지 않습니다. 사진 지원 모델이 준비되면 다시 이용해 주세요.",
                    }
                },
                status_code=503,
            ), None

    if tool_request is not None and tool_request.tool.id == "deep_research":
        if settings.runtime_mode != "b14" or settings.web_provider not in {"mock", "firecrawl"}:
            return JSONResponse(
                {"error": {"code": "deep_research_unavailable", "message": "심층 리서치를 현재 사용할 수 없습니다."}},
                status_code=503,
            ), None

    uid = current_user_id(request) if auth_ready(request) else None
    # Owner decision 2026-11-05: Chat/Claw AI answers are signed-in only.
    if uid is None and getattr(getattr(request.app.state, "settings", None), "runtime_mode", None) != "mock":
        return _login_required_response(), None
    if custom is not None and uid is None:
        return JSONResponse(
            {"error": {"code": "unauthorized", "message": "PADIEM Custom을 사용하려면 로그인이 필요합니다."}},
            status_code=401,
        ), None
    if "tier" in raw:
        if raw.get("tier") == "admin":
            admin_denial = await selected_admin_denial(request, uid)
            if admin_denial is not None:
                return admin_denial, None
        else:
            tier_denial = await selected_grade_denial(request, uid, raw["tier"])
            if tier_denial is not None:
                return tier_denial, None
    key_card_response = await chat_key_card_turn(request, messages, uid, conversation_id, browser_project_id, stream=False)
    if key_card_response is not None:
        return key_card_response, None
    if custom is None:
        refusal, plan = await prepare_conversation_turn(request, uid, raw, _last_user_text(messages), conversation_id)
        if refusal is not None:
            return refusal, None
        request.state.conversation_model_plan = plan
    store: HistoryStore | None = getattr(request.app.state, "history_store", None)
    project_file_store: ProjectFileStore | None = request.app.state.project_file_store
    if browser_project_id is not None and uid is None:
        return JSONResponse({"error": {"code": "unauthorized", "message": "프로젝트를 사용하려면 로그인이 필요합니다."}}, status_code=401), None
    return None, (raw, messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom, selected_model, uid, store, project_file_store)

async def api_chat(request: Request) -> JSONResponse:
    intake_response, intake_values = await _api_chat_intake(request)
    if intake_response is not None: return intake_response
    raw, messages, skill, tool_request, attachments, conversation_id, browser_project_id, custom, selected_model, uid, store, project_file_store = intake_values
    effective_project_id = browser_project_id
    if uid is not None and store is not None and conversation_id is not None:
        try:
            existing_conversation = await store.get_conversation(
                uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT
            )
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="chat_existing_conversation", exc=exc)
            return _history_unavailable()
        if existing_conversation is None:
            return _conversation_not_found()
        stored_project_id = existing_conversation.get("project_id")
        if stored_project_id is not None and not isinstance(stored_project_id, str):
            return _conversation_not_found()
        if browser_project_id is not None and browser_project_id != stored_project_id:
            return _conversation_not_found()
        if browser_project_id is None:
            effective_project_id = stored_project_id
        try:
            messages = await _restore_owner_chat_model_messages(
                store, uid, conversation_id, existing_conversation, messages,
            )
        except HistoryContextIncomplete:
            return _model_history_incomplete()
        except OverflowError:
            return _model_history_too_large()
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="chat_model_messages", exc=exc)
            return _history_unavailable()

    project = None
    project_context = None
    project_files_context = None
    project_files_used = 0
    if effective_project_id is not None:
        if uid is None or store is None:
            return JSONResponse({"error": {"code": "unauthorized", "message": "프로젝트를 사용하려면 로그인이 필요합니다."}}, status_code=401)
        try:
            project = await store.get_project(uid, effective_project_id)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="chat_routes", stage="chat_project", exc=exc)
            return _history_unavailable()
        if project is None:
            return _project_not_found()
        project_context = build_project_context(project)
        if project_file_store is not None:
            try:
                project_files = await project_file_store.list_files(uid, effective_project_id)
            except Exception as exc:
                log_swallowed_failure(_LOG, event="chat_routes", stage="chat_project_files", exc=exc)
                return _project_files_unavailable()
            project_files_context, project_files_used = build_project_files_context(project_files)

    image_attachments = tuple(item for item in attachments if isinstance(item, ImageAttachment))
    # #261102: every attached document reaches the model, each one introduced
    # by its own name through the shared multi-document builder.
    document_attachments = tuple(item for item in attachments if isinstance(item, DocumentAttachment))
    document_context = build_documents_context(document_attachments)
    reference_context = combine_reference_context(project_context, project_files_context, document_context)
    history_error, history_use, reference_context = await maybe_history_reference(request, raw, conversation_id, reference_context)
    if history_error is not None: return history_error

    # PADIEM Custom: owner key -> explicitly selected provider model. The B14
    # client, router, registry, default/fallback policy and platform secret
    # store are not touched on this path.
    latest_user_text = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
    guard = TurnSaveGuard(store, uid, conversation_id, latest_user_text, effective_project_id, attachments=attachments, notice_language=request_language(request))
    if custom is not None:
        try:
            async with KeepQuestion(guard, (CustomProviderSelectionError,)):
                custom_result = await _complete_custom_chat(
                    request, uid=uid, selection=custom, messages=messages,
                    reference_context=join_system_context(reference_context, declared_card_guide(raw)),
                    conversation_id=conversation_id,
                )
        except CustomProviderSelectionError as exc:
            return _custom_selection_unsupported(exc)
        except CustomProviderError as exc:
            return _custom_error_response(exc, guard)
        result, saved_id = {"answer": custom_result["answer"]}, None
        result.update(turn_status_fields(result["answer"])); result["answer"] = strip_turn_status_footer(result["answer"])
        if latest_user_text:
            try:
                saved_id = await guard.success(result["answer"])
            except HistoryForbidden:
                return _conversation_not_found()
            except Exception as exc:
                saved_id = None
                result.update(answer_not_saved(request, exc, stage="completed_answer"))
            if saved_id is not None:
                result["conversation_id"] = saved_id
                if effective_project_id is not None:
                    result["project_id"] = effective_project_id
        from .claw_general_run_history import project_completed_chat_turn as _p7297; await _p7297(request, user_text=latest_user_text, answer=result["answer"], conversation_id=saved_id)  # #7297 공통 실행 기록 투영
        return with_history_reference_header(JSONResponse(public_chat_result(result)), history_use)
    from .chat_attachment_pc_save import maybe_pc_save_response
    if (pc_save := await maybe_pc_save_response(request, store=store, uid=uid, raw=raw, user_text=latest_user_text, attachments=attachments if custom is None else None, conversation_id=conversation_id, history_use=history_use)) is not None: return pc_save
    identity_question = is_padiem_identity_question(latest_user_text)

    async def _drive_preflight() -> tuple[str | None, tuple[dict[str, str], ...]]:
        # Explicit Google connector naming belongs to the connector lane (or
        # its own connection guidance). The generic Drive grounding must not
        # pre-empt it with a query-error or a Drive-specific 409.
        if identity_question or google_connector_intent(latest_user_text):
            return (None, ())
        return await drive_general_grounding(request, latest_user_text)

    async def _pc_preflight() -> str | None:
        return await _pc_work_context_preflight(request, uid)

    drive_result, pc_work_result = await asyncio.gather(_drive_preflight(), _pc_preflight(), return_exceptions=True)

    if isinstance(drive_result, DriveGroundingError):
        return JSONResponse({"error": {"code": drive_result.code, "message": drive_result.message}}, status_code=drive_result.status_code)

    if isinstance(drive_result, BaseException):
        drive_result = (None, ())

    drive_context, drive_sources = drive_result if isinstance(drive_result, tuple) else (None, ())
    if drive_context:
        reference_context = (reference_context + "\n\n" if reference_context else "") + drive_context
    if isinstance(pc_work_result, str):
        reference_context = (
            reference_context + "\n\n" if reference_context else ""
        ) + pc_work_result

    if request.app.state.usage_gate_enforced:
        usage_gate: UsageGate = request.app.state.usage_gate
        usage_decision = await usage_gate.authorize(
            raw_ip=request.headers.get("cf-connecting-ip"),
            user_id=uid,
        )
        if not usage_decision.allowed:
            return _usage_denied_response(usage_decision)

    timezone_name = raw.get("timezone") if isinstance(raw.get("timezone"), str) else None
    calendar_store = getattr(request.app.state, "calendar_store", None)
    util_scope = declared_util_scope(raw)
    # An explicitly Google-named connector question ("구글 캘린더", "구글 드라이브")
    # The completed route declares no connector tools, so the native store
    # remains its only truthful calendar source: the #7124 skip does not
    # apply here.
    google_connector_turn = google_connector_intent(latest_user_text)
    needs_native_calendar = calendar_turn(messages, timezone_name=timezone_name, util_scope=util_scope).op != "none"
    if needs_native_calendar and calendar_store is None:
        return JSONResponse({"error": {"code": "calendar_store_unavailable", "message": "Calendar storage is unavailable"}}, status_code=503)
    if needs_native_calendar:
        try:
            turn_key = _calendar_turn_key(request, raw, uid, conversation_id, messages, latest_user_text, timezone_name)
            native_result = await try_native_calendar_chat(request, calendar_store, uid, messages, timezone_name=timezone_name, turn_key=turn_key)
        except NativeCalendarAdapterError as exc:
            return JSONResponse({"error": {"code": exc.code, "message": exc.message}}, status_code=exc.status_code)
        except Exception:
            native_result = None
        if native_result is None:
            return JSONResponse({"error": {"code": "calendar_unavailable", "message": "native calendar unavailable"}}, status_code=503)
        if native_result is not None:
            answer = native_result.get("answer", "")
            result = {"answer": strip_turn_status_footer(str(answer)), **turn_status_fields(str(answer))}
            if native_result.get("native_calendar") is not None:
                result["native_calendar"] = native_result["native_calendar"]
            if uid is not None and store is not None and latest_user_text:
                try:
                    saved_id = await finish_save(store.append_exchange(uid, conversation_id, latest_user_text, result["answer"], product_scope=PRODUCT_SCOPE_CHAT))
                except Exception as exc:
                    saved_id = None
                    result.update(answer_not_saved(request, exc, stage="calendar_answer"))
            else:
                saved_id = None
            await keep_saved_turn(result, store, saved_id, attachments)  # #10018 첨부를 이 대화에 잇는다
            return with_history_reference_header(JSONResponse(public_chat_result(result)), history_use)
    await record_util_for_request(request, util_scope)
    reference_context = join_system_context(reference_context, declared_card_guide(raw))
    try:
        async with KeepQuestion(guard, (CentralRouteUnavailable,)), chat_request_tier_context(request, raw.get("tier", "free")):
            if tool_request is None:
                auto_grounding: AutoGroundingService = request.app.state.auto_grounding
                auto_decision = None if image_attachments or drive_context or identity_question else auto_grounding.decide(
                    messages,
                    skill=skill,
                    util_scope=util_scope,
                    **({"explicit_search": True} if raw.get("web_search") else {}),
                )

                async def _plain_completion() -> dict[str, Any]:
                    client: B14Client = request.app.state.b14_client
                    policy = resolve_request_model_policy(messages)
                    guard = await create_guard_from_request(
                        request,
                        policy.model_id,
                        request.app.state.central_model_policy_store,
                        request.app.state.b14_catalog_source,
                    )
                    client = apply_guard_to_client(client, guard)
                    return await complete_with_followup(
                        request, uid, conversation_id, effective_project_id, attachments, client,
                        messages,
                        skill=skill,
                        additional_system_context=reference_context,
                        attachments=image_attachments,
                    )

                if auto_decision is not None and auto_decision.requires_search:
                    grounded: GroundedChatService = grounded_for_followup(request, uid, conversation_id, effective_project_id, messages, attachments)
                    try:
                        result = await grounded.complete(
                            messages,
                            skill=skill,
                            tool=get_tool_presentation("web_search"),
                            tool_input=auto_decision.query,
                            additional_system_context=reference_context,
                        )
                    except GroundingError as exc:
                        if not auto_grounding_may_continue(auto_decision, exc):
                            raise
                        # Owner 2026-10-24: failed retrieval is disclosed;
                        # the same selected model answers without web sources.
                        result = await _plain_completion()
                        result.update(grounding_fallback_fields(exc))
                else:
                    result = await _plain_completion()
                    # #6090: an automatic search skipped because the request is a
                    # document says so in Korean; a plain long answer says nothing.
                    if auto_decision is not None:
                        result.update(auto_grounding_skip_fields(auto_decision))
            else:
                grounded = grounded_for_followup(request, uid, conversation_id, effective_project_id, messages, attachments)
                result = await grounded.complete(
                    messages,
                    skill=skill,
                    tool=tool_request.tool,
                    tool_input=tool_request.tool_input,
                    additional_system_context=reference_context,
                )

    except (ChatRuntimeError, GroundingError, WebToolError) as exc:
        return JSONResponse({"error": {"code": exc.code, "message": exc.user_message}, **guard.failure_fields}, status_code=exc.status_code)
    except CentralRouteUnavailable:  # #10034: blocks unread, refused as "try again"
        return options_unavailable()

    if drive_sources:
        result["evidence"] = [
            {"id": f"drive-{i}", "title": src["title"], "url": src["url"],
             "retrieved_at": src["retrieved_at"], "source_type": "google_drive"}
            for i, src in enumerate(drive_sources, 1)
        ]
    if document_attachments:
        result["attachments"] = [item.public_dict() for item in document_attachments]
    if project_files_used:
        result["project_files_used"] = project_files_used

    result.update(turn_status_fields(result["answer"])); result["answer"] = strip_turn_status_footer(result["answer"])
    if uid is not None and store is not None:
        if latest_user_text:
            try:
                saved_id = await (guard.success(result["answer"], result.get("evidence")) if result["answer"].strip() else guard.fail(COPY_LATE))
            except HistoryForbidden:
                return _conversation_not_found()
            except Exception as exc:
                saved_id = None
                result.update(answer_not_saved(request, exc, stage="completed_answer"))
            if saved_id is not None:
                result["conversation_id"] = saved_id
                if effective_project_id is not None:
                    result["project_id"] = effective_project_id
                    result["project"] = {"id": project.id, "name": project.name} if project is not None else None
            from .claw_general_run_history import project_completed_chat_turn as _p7297; await _p7297(request, user_text=latest_user_text, answer=result["answer"], conversation_id=saved_id, action=(tool_request.tool.id if tool_request else "web_search" if result.get("answer_status") == "answered_with_evidence" else "general"))  # #7297 공통 실행 기록 투영
    return with_history_reference_header(JSONResponse(public_chat_result(result)), history_use)
