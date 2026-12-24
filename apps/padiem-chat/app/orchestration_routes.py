"""Same-origin browser routes for B62 orchestration presentation/approval intent."""

from __future__ import annotations

from .file_lane import file_resolver

import asyncio
import inspect
import json
import logging
import math
import re
from collections.abc import Mapping
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from .auth_routes import auth_ready, current_user_id
from .b14_client import (
    PADIEM_IDENTITY_INSTRUCTION,
    ChatRuntimeError,
    _chat_product_identity_instruction,
)
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .conversation_model_options import (
    options_unavailable, prepare_conversation_turn, turn_dispatch_kwargs,
)
from .central_model_route_runtime import CentralRouteUnavailable, chat_request_tier_context
from .grounding import GroundingError, grounding_fallback_fields
from .history import HistoryForbidden, HistoryStore
from .history import PRODUCT_SCOPE_CHAT
from .member_grade_access import selected_admin_denial, selected_grade_denial
from .model_policy import (
    ResolvedModelPolicy,
    ModelPolicyError,
    resolve_model_policy,
    resolve_request_model_policy,
)
from .final_dispatch_guard_wiring import apply_guard_to_client, create_guard_from_request
from .model_first import (
    PATH_DIRECT,
    PATH_TOOL,
    execute_model_first_tool,
    model_first_context,
    model_first_enabled,
    model_supports_pc_tools,
    pc_context_is_relevant,
    pc_tools_for_context,
)
from .orchestration_bridge import (
    ENGINE_TIMEOUT_MESSAGE,
    B62EngineOrchestrationBridge,
    B62OrchestrationError,
)
from .chat_pc_drive import pc_task_intent
from .orchestration_timing import OrchestrationTiming
from .harness_tool_rules import turn_status_fields
from .chat_pc_turn_state import model_first_turn_state, orchestration_turn_status
from .pc_dispatch_wait_window import (
    PC_DISPATCH_NO_RESULT_CODE,
    PC_DISPATCH_WAIT_NONE,
    last_dispatch_state,
    last_wait_reason,
    pending_run_id,
    result_still_pending,
    reset_wait_reason,
)
from .orchestration_stream import (
    NDJSON_MEDIA_TYPE,
    ProgressFrameBuilder,
    line,
    ndjson_answer,
    stream_on_for,
    stream_timeout_policy,
    wants_ndjson,
)
from .public_chat import public_chat_result
from .request_contract import BrowserRequestError, _validate_payload_async
from .card_guides import declared_card_guide
from .answer_save_truth import (
    NO_END_MARK_CODE, answer_cut_short, answer_not_saved, ended_without_mark, keep_cut_answer,
)
from .pc_correlation import run_hash
from .usage_gate import UsageGate
from .swallowed_failure_log import log_swallowed_failure
from .turn_save_recovery import finish_save

from .journal_host import ensure_journal_visible

_LOG = logging.getLogger(__name__)

_PC_TRACE_LOG = logging.getLogger("padiem_chat.pc_correlation")
_PC_TRACE_LOG.setLevel(logging.INFO)

MAX_ORCHESTRATION_BROWSER_BODY_BYTES = 256 * 1024
_CONTINUATION_RE = re.compile(r"^cont_[A-Za-z0-9_-]{8,123}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")

# 답변 시간 예산: the front door holds an answer request for at most 60s. Chat keeps a
# margin for the Engine's error projection and the return trip, so the browser
# gets the existing Korean timeout copy before Cloudflare's edge can answer.
ANSWER_BUDGET_HEADER = "x-padiem-answer-budget-ms"
DEFAULT_ANSWER_BUDGET_MS = 60_000.0
ANSWER_BUDGET_MARGIN_MS = 8_000.0
MIN_ANSWER_BUDGET_MS = 1_000.0


def _answer_budget_seconds(request: Request, timing: OrchestrationTiming) -> float:
    """Remaining answer budget after grounding/policy work, floored at 1s."""

    raw = request.headers.get(ANSWER_BUDGET_HEADER)
    try:
        budget_ms = float(raw) if raw is not None else DEFAULT_ANSWER_BUDGET_MS
    except (TypeError, ValueError):
        budget_ms = DEFAULT_ANSWER_BUDGET_MS
    if not math.isfinite(budget_ms) or budget_ms < MIN_ANSWER_BUDGET_MS:
        budget_ms = DEFAULT_ANSWER_BUDGET_MS
    # A caller may lower the window, never widen it past the front's ceiling.
    budget_ms = min(budget_ms, DEFAULT_ANSWER_BUDGET_MS)
    remaining_ms = budget_ms - timing.elapsed_ms() - ANSWER_BUDGET_MARGIN_MS
    return max(MIN_ANSWER_BUDGET_MS, remaining_ms) / 1000.0


def _error(code: str, message: str, status_code: int, *,
           extra_fields: Mapping[str, str] | None = None) -> JSONResponse:
    payload: dict[str, Any] = {"error": {"code": code, "message": message}}
    if extra_fields:
        payload.update(extra_fields)
    return JSONResponse(payload, status_code=status_code)


def _bridge(request: Request) -> B62EngineOrchestrationBridge | None:
    bridge = getattr(request.app.state, "orchestration_bridge", None)
    return bridge if isinstance(bridge, B62EngineOrchestrationBridge) and bridge.ready else None


def _user_id(request: Request) -> str | None:
    if not auth_ready(request):
        return None
    return current_user_id(request)


def _stream_on_for(request: Request, uid: str | None) -> bool:
    """The per-request streaming decision from the startup-owned state."""
    return stream_on_for(
        getattr(request.app.state, "orchestration_stream_enabled", False),
        getattr(request.app.state, "orchestration_stream_users", frozenset()),
        uid,
        uid is None,
    )


async def orchestration_status(request: Request) -> JSONResponse:
    uid = _user_id(request)
    return JSONResponse(
        {
            "orchestration_ready": _bridge(request) is not None and uid is not None,
            "authenticated": uid is not None,
        },
        headers={"Cache-Control": "no-store"},
    )


async def _json_body(request: Request) -> Any:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_ORCHESTRATION_BROWSER_BODY_BYTES:
                raise B62OrchestrationError("request_too_large", "요청이 너무 큽니다.", status_code=413)
        except ValueError:
            raise B62OrchestrationError("invalid_request", "요청 형식이 올바르지 않습니다.", status_code=422) from None
    try:
        body = await read_bounded_request_body(
            request,
            max_bytes=MAX_ORCHESTRATION_BROWSER_BODY_BYTES,
        )
    except RequestBodyTooLarge:
        raise B62OrchestrationError(
            "request_too_large",
            "요청이 너무 큽니다.",
            status_code=413,
        ) from None
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise B62OrchestrationError("invalid_request", "요청 형식이 올바르지 않습니다.", status_code=422) from None


def parse_approval_intent(raw: Any) -> tuple[str, str, str]:
    if not isinstance(raw, dict) or set(raw) != {
        "continuationRef",
        "pauseId",
        "outcome",
        "requiresTrustedDecision",
    }:
        raise B62OrchestrationError("invalid_approval_intent", "확인 요청 형식이 올바르지 않습니다.", status_code=422)
    continuation_ref = raw.get("continuationRef")
    pause_id = raw.get("pauseId")
    outcome = raw.get("outcome")
    if not isinstance(continuation_ref, str) or not _CONTINUATION_RE.fullmatch(continuation_ref):
        raise B62OrchestrationError("invalid_approval_intent", "확인 요청 형식이 올바르지 않습니다.", status_code=422)
    if not isinstance(pause_id, str) or not _SAFE_ID_RE.fullmatch(pause_id):
        raise B62OrchestrationError("invalid_approval_intent", "확인 요청 형식이 올바르지 않습니다.", status_code=422)
    if outcome not in {"approved", "denied"} or raw.get("requiresTrustedDecision") is not True:
        raise B62OrchestrationError("invalid_approval_intent", "확인 선택이 올바르지 않습니다.", status_code=422)
    return continuation_ref, pause_id, outcome


def parse_cancel_intent(raw: Any) -> str:
    if not isinstance(raw, dict) or set(raw) != {"continuationRef"}:
        raise B62OrchestrationError("invalid_cancel_intent", "취소 요청 형식이 올바르지 않습니다.", status_code=422)
    ref = raw.get("continuationRef")
    if not isinstance(ref, str) or not _CONTINUATION_RE.fullmatch(ref):
        raise B62OrchestrationError("invalid_cancel_intent", "취소 요청 형식이 올바르지 않습니다.", status_code=422)
    return ref


def _latest_user(messages: list[dict[str, str]]) -> str:
    for item in reversed(messages):
        if item.get("role") == "user":
            return item["content"]
    raise B62OrchestrationError("invalid_request", "사용자 질문이 필요합니다.", status_code=422)


class _TerminalSave:
    """Result of one completed-answer save, including the #10034 notice."""

    __slots__ = ("conversation_id", "notice_fields")

    def __init__(self, conversation_id: str | None, notice_fields: dict[str, str] | None = None):
        self.conversation_id = conversation_id
        self.notice_fields = dict(notice_fields or {})


def _answer_to_save(answer: str) -> str:
    """채팅 길과 같은 함수로 상태 꼬리말을 뗀 답. 꼬리말뿐인 답은 그대로 둔다."""
    from .harness_tool_rules import strip_turn_status_footer

    return strip_turn_status_footer(answer) or answer


async def _save_terminal_history(request: Request, **turn: Any) -> _TerminalSave:
    """끝난 답을 저장한다. 저장하는 순간 연결이 끊겨도 질문과 답을 끝까지 남긴다."""
    return await finish_save(_store_terminal_history(request, **turn))


async def _store_terminal_history(
    request: Request,
    *,
    user_id: str,
    conversation_id: str | None,
    user_text: str,
    answer: str | None,
    action: str = "general",
    sources: Any = None,
    project_id: str | None = None,
) -> _TerminalSave:
    if not answer:
        return _TerminalSave(conversation_id)
    answer = _answer_to_save(answer)
    store: HistoryStore | None = request.app.state.history_store
    if store is None:
        return _TerminalSave(conversation_id)
    # #9672: 근거가 붙은 답은 화면에 보인 출처를 저장에도 실어, 다시 열어도
    # 같은 출처 목록이 남는다(#9860과 같은 정규화·능력 확인). 출처가 없으면
    # 종전 저장 모양 그대로다.
    from .chat_failed_turn import save_failed_notice_fields, save_success_exchange
    saved = None
    for attempt in range(2):
        try:
            # 다시 보낸 질문이면 답을 못 받고 남아 있던 자리를 바꿔 채운다(채팅 길과 같은 규칙).
            saved = await save_success_exchange(
                store, user_id, conversation_id, user_text, answer,
                project_id=project_id, assistant_sources=sources,
            )
        except HistoryForbidden:
            return _TerminalSave(None)
        except Exception as exc:
            if attempt == 1:
                log_swallowed_failure(
                    _LOG, event="orchestration_routes",
                    stage="save_terminal_history", exc=exc)
                return _TerminalSave(
                    conversation_id, save_failed_notice_fields(request=request),
                )
            continue
        break
    if saved is not None:
        request.state.chat_saved_conversation_id = saved
    # #7297: the record the Claw lane keeps for a completed turn lives in the
    # same claw_run_history read-model whichever path answered it.
    from .claw_general_run_history import project_completed_chat_turn
    await project_completed_chat_turn(
        request, user_text=user_text, answer=answer, conversation_id=saved, action=action,
    )
    return _TerminalSave(saved)


def _turn_guard(
    request: Request, *, user_id: str, conversation_id: str | None,
    user_text: str, project_id: str | None = None, sources: Any = None,
):
    """#9673: chat_routes와 같은 턴 저장 가드를 orchestration 경로에도 쓴다."""
    from .chat_failed_turn import TurnSaveGuard

    _app = getattr(request, "app", None)
    _state = getattr(_app, "state", None)
    if _state is None:
        _state = getattr(request, "state", None)
    store = getattr(_state, "history_store", None) if _state is not None else None
    from .pc_dispatch_wait_window import request_language

    return TurnSaveGuard(
        store, user_id, conversation_id, user_text, project_id,
        assistant_sources=sources, notice_language=request_language(request),
    )


def _incomplete_handler(guard: Any):
    """끝까지 못 받은 턴을 가드로 저장하는 통지 처리기."""

    async def _handler(partial_text: str, code: str, started: bool) -> dict[str, str]:
        if code == "cancelled":
            await guard.interrupt(asyncio.CancelledError(), partial_text)
            return {}
        from .chat_failed_turn import fail_turn

        await fail_turn(guard, code, started=started, partial=partial_text)
        return dict(getattr(guard, "failure_fields", {}) or {})

    return _handler


def _guard_for(request, uid, conversation_id, user_text, *, project_id=None, sources=None):
    """#9673: 턴 저장 가드를 만드는 짧은 진입점."""
    return _turn_guard(
        request, user_id=uid, conversation_id=conversation_id,
        user_text=user_text, project_id=project_id, sources=sources,
    )


async def _guard_fail_code(guard, code, started, partial=""):
    """#9673: 코드에 맞는 실패 문구로 턴을 남긴다."""
    from .chat_failed_turn import fail_turn

    await fail_turn(guard, code, started=started, partial=partial)
    return dict(getattr(guard, "failure_fields", {}) or {})


async def _guard_fail_generic(guard, partial):
    """#9673: 일반 실패 문구로 받은 글을 남긴다."""
    from .chat_failed_turn import COPY_GENERIC

    await guard.fail(COPY_GENERIC, partial=partial)
    return dict(getattr(guard, "failure_fields", {}) or {})


def _pc_interrupt_handler(finish, uid, pc_run_id, sources):
    """#9673: 이미 저장된 사용자 턴에 받은 글을 부분 답으로 남긴다.

    받은 글이 없으면 실패 문구 턴으로 남긴다(chat_routes와 같은 문구).
    """

    async def _handler(partial_text: str, *, failed: bool = False):
        from .chat_failed_turn import COPY_INTERRUPTED
        from .harness_tool_rules import strip_turn_status_footer

        text = strip_turn_status_footer(partial_text or "")
        status_kwargs: dict[str, Any] = {}
        try:
            parameters = inspect.signature(finish).parameters
        except (TypeError, ValueError):
            parameters = {}
        if "assistant_status" in parameters or any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD
            for parameter in parameters.values()
        ):
            status_kwargs["assistant_status"] = (
                "partial" if text.strip() else "failed")
        try:
            await finish(
                user_id=uid, run_id=pc_run_id,
                answer=text if text.strip() else COPY_INTERRUPTED,
                **_finish_sources_kwargs(finish, sources),
                **status_kwargs,
            )
        except Exception:
            pass

    return _handler


def _completed_stream_handler(request, uid, grounded_evidence, guard, grounding_notice):
    """#9673: 끝난 스트림의 답을 저장하고 완료 필드를 만든다."""

    async def _handler(result):
        guard.settled = True
        outcome = await _save_terminal_history(
            request, user_id=uid, conversation_id=result.conversation_id,
            user_text=result.user_text, answer=result.answer,
            action="web_search" if grounded_evidence else "general",
            sources=grounded_evidence, project_id=getattr(guard, "project_id", None),
        )
        saved = outcome.conversation_id
        fields = {
            "conversation_id": saved or result.conversation_id,
            "message_id": saved or result.conversation_id,
            "usage": None,
        }
        fields.update(outcome.notice_fields)
        fields.update(grounding_notice)
        if grounded_evidence:
            fields.update(answer_status="answered_with_evidence",
                          evidence=grounded_evidence, tool={"id": "web_search", "title": "웹 검색"})
        fields.update(
            turn_status_fields(result.answer) or {"turn_status": "complete"}
        )
        return fields

    return _handler


def _finish_sources_kwargs(finish: Any, sources: Any) -> dict[str, Any]:
    """#9672: finish_chat_stream_turn이 출처 인자를 받을 때만 실어 준다.

    받지 못하는 저장소 대역에 넘기면 TypeError가 저장 실패로 삼켜지므로
    (append_exchange_with_sources와 같은 이유), 호출 전에 능력을 확인한다.
    """
    if not sources:
        return {}
    try:
        parameters = inspect.signature(finish).parameters
    except (TypeError, ValueError):
        return {}
    if "sources" in parameters or any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    ):
        return {"sources": sources}
    return {}


def public_grounding_evidence(items: Any) -> list[dict[str, Any]]:
    """The browser-safe evidence projection for a grounded answer.

    The same allowlisted projection the Chat stream route uses: a title, a
    public URL, a snippet, the retrieval time and the source type. The
    provider identity stays server-side.
    """
    raw = [
        {
            "id": item.id,
            "title": item.title,
            "url": item.url,
            "snippet": item.snippet,
            "retrieved_at": item.retrieved_at,
            "provider": item.provider,
            "source_type": item.source_type,
        }
        for item in items
    ]
    projected = public_chat_result({"evidence": raw})
    evidence = projected.get("evidence", [])
    return evidence if isinstance(evidence, list) else []


async def api_orchestration(request: Request) -> JSONResponse:
    # #6732: 구간 시간만 남긴다. 실패·예외 경로에서도 그때까지 잠긴 구간을 남긴다.
    timing = OrchestrationTiming()
    response = None
    _turn_metrics(request)
    try:
        response = await _answer_orchestration(request, timing)
    except Exception:
        # #6812 계측: 예외로 끝난 턴도 한 줄 남긴다. 원문은 남기지 않는다.
        _emit_turn_summary(request, timing, "internal_error")
        raise
    finally:
        # NDJSON은 응답이 끝날 때 생성기가 직접 남긴다(engine_ms·save_ms 포함).
        if getattr(response, "media_type", None) != NDJSON_MEDIA_TYPE:
            timing.emit()
    if getattr(response, "media_type", None) == NDJSON_MEDIA_TYPE:
        _stream_turn_summary(request, response, timing)
    else:
        _emit_turn_summary(request, timing, _result_code(response))
    return response


def _turn_metrics(request: Request) -> dict[str, object]:
    """This turn's own counters, created once per request."""
    metrics = getattr(request.state, "orchestration_turn", None)
    if not isinstance(metrics, dict):
        metrics = {}
        request.state.orchestration_turn = metrics
    return metrics


def _conversation_hash(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    import hashlib

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]


def _b14_input_chars(messages: list[dict[str, str]], context: str | None) -> int:
    """Characters this turn hands to B14: history text plus system context."""
    total = len(context or "")
    for message in messages:
        content = message.get("content")
        if isinstance(content, str):
            total += len(content)
    return total


def _turn_summary_fields(request: Request) -> dict[str, object]:
    from .request_telemetry import stage_events

    metrics = dict(_turn_metrics(request))
    first_byte = next(
        (event.get("duration_ms") for event in stage_events()
         if event.get("stage") == "b14.stream.first_delta"),
        None,
    )
    metrics["first_byte_ms"] = first_byte if isinstance(first_byte, (int, float)) else None
    return metrics


def _emit_turn_summary(request: Request, timing: "OrchestrationTiming",
                      code: str | None) -> None:
    from .request_telemetry import emit_turn_summary

    try:
        duration_ms = timing.elapsed_ms()
    except Exception:
        duration_ms = 0.0
    emit_turn_summary(
        duration_ms=duration_ms, metrics=_turn_summary_fields(request), code=code,
    )


def _result_code(response: Any) -> str | None:
    status = getattr(response, "status_code", 200)
    return None if int(status) < 400 else "http_" + str(int(status))


def _stream_turn_summary(request: Request, response: Any, timing: "OrchestrationTiming") -> None:
    """Emit the one summary line when the stream actually ends."""
    original = response.body_iterator

    async def wrapped():
        code = None
        try:
            async for chunk in original:
                yield chunk
        except Exception:
            code = "stream_error"
            raise
        finally:
            _emit_turn_summary(request, timing, code)

    response.body_iterator = wrapped()


async def _answer_orchestration_intake(
    request: Request, timing: OrchestrationTiming
) -> tuple[JSONResponse | None, dict[str, object]]:
    """입력·턴 시작, 정책, 대화·사용량·PC 문맥 구간.

    본문은 리팩터 전 `_answer_orchestration`의 연속 구간을 글자 그대로 옮긴다.
    대역 호출과 `app.state` 접근 순서, timing mark 순서를 그대로 지킨다.
    """
    existing: Any = None
    bridge = _bridge(request)
    if bridge is None:
        return _error("orchestration_unavailable", "작업 진행 상태 기능을 현재 사용할 수 없습니다.", 503), {}
    uid = _user_id(request)
    if uid is None:
        return _error("unauthorized", "이 기능을 사용하려면 로그인이 필요합니다.", 401), {}
    try:
        raw = await _json_body(request)
        # Assign the same canonical run before logging even for older clients
        # that do not supply one; the PC branch below reuses it for the Engine.
        trace_run_id = raw.get("pc_run_id") if isinstance(raw, dict) else None
        if isinstance(raw, dict) and trace_run_id is None:
            from .chat_pc_drive import _new_lane_run_id
            trace_run_id = _new_lane_run_id()
        trace_run = run_hash(trace_run_id)
        ensure_journal_visible(_PC_TRACE_LOG)
        _PC_TRACE_LOG.info("pc_chat stage=request_received run_hash=%s dispatch_id=none", trace_run or "none")
        # ``stream`` is a presentation choice, not a chat payload field. On the
        # model-first lane it is kept out of the browser contract validator while
        # the route still uses it to select the NDJSON response shape. With the
        # switch off the request stays byte-for-byte on the old contract.
        model_first_on = getattr(request.app.state, "model_first_enabled", False)
        validation_raw = (
            {key: value for key, value in raw.items() if key != "stream"}
            if model_first_on and isinstance(raw, dict) and "stream" in raw
            else raw
        )
        messages, skill, tool_request, attachments, conversation_id, project_id, custom = await _validate_payload_async(validation_raw, file_resolver=file_resolver(request))
        # #9864 PR1: mask pasted provider keys before any later lane reads the
        # turn; a key in the newest turn falls back to the Chat stream lane,
        # which answers with the masked confirmation card (transport already
        # treats orchestration_not_applicable as that fallback signal).
        from .chat_key_intake import mask_user_messages
        if mask_user_messages(messages):
            return _error(
                "orchestration_not_applicable",
                "키가 포함된 대화는 채팅 경로의 등록 확인으로 처리합니다.",
                409,
            ), {}
        from .request_contract import declared_product_surface
        request.state.chat_product_surface = declared_product_surface(raw, request)
        _PC_TRACE_LOG.info("pc_chat stage=contract_accepted run_hash=%s dispatch_id=none", trace_run or "none")
        timing.mark("validated")
        from .chat_pc_session import reserved_turn_error, reserves_turn
        session_denial = reserved_turn_error(request, user_text=_latest_user(messages),
            owner_turn=messages[-1].get("role") == "user",
            has_attachments=bool(attachments or tool_request or project_id or custom))
        if session_denial is not None:
            return session_denial, {}
        if custom is not None:
            return _error(
                "orchestration_not_applicable",
                "BYOK는 Chat 직접 호출 경로를 사용합니다.",
                409,
            ), {}
        if tool_request is not None or attachments or project_id is not None:
            return _error(
                "orchestration_not_applicable",
                "이 요청은 기존 채팅 경로에서 처리합니다.",
                409,
            ), {}
        # The connector READ tools are declared on the main chat turn. An
        # explicit Google name, or a broad calendar/drive read intent whose
        # named service is granted, falls back to /api/chat/stream here. The
        # check is bounded (3s, granted result cached 5min, one journal line);
        # grant-less or unverified owners keep this search path unchanged: the
        # check answers False without widening anything.
        from .work_lane_handover import calendar_store_answers, turn_needs_the_chat_lane

        if not reserves_turn(request, _latest_user(messages)):
            if turn_needs_the_chat_lane(raw, _latest_user(messages)):
                return _error(
                    "orchestration_not_applicable",
                    "이 요청은 기존 채팅 경로에서 처리합니다.",
                    409,
                ), {}
            from .chat_connector_tools import (
                connector_tools_granted_for_fallback,
                google_connector_broad_intent,
                google_connector_intent,
            )

            latest_turn_text = next(
                (item.get("content") for item in reversed(messages)
                 if isinstance(item, Mapping) and item.get("role") == "user"),
                None,
            )
            explicit_intent = google_connector_intent(latest_turn_text)
            broad_service = None if explicit_intent else google_connector_broad_intent(latest_turn_text)
            if (explicit_intent or broad_service is not None) and await connector_tools_granted_for_fallback(
                request, uid=uid, service=broad_service,
            ):
                return _error(
                    "orchestration_not_applicable",
                    "이 요청은 커넥터 도구가 있는 기존 채팅 경로에서 처리합니다.",
                    409,
                ), {}
            if calendar_store_answers(request, raw, latest_turn_text, connector_named=explicit_intent):
                return _error(
                    "orchestration_not_applicable",
                    "일정은 달력을 쓰는 기존 채팅 경로에서 처리합니다.",
                    409,
                ), {}
        # #5015: an explicit browser tier is a preference, not authority.
        # Reuse the same server-side grade/administrator gates and resolver the
        # Chat stream route applies. A request without a tier resolves the
        # default product tier; slash-prefixed text stays ordinary prompt text.
        if "tier" in raw:
            if raw.get("tier") == "admin":
                admin_denial = await selected_admin_denial(request, uid)
                if admin_denial is not None:
                    return admin_denial, {}
            else:
                tier_denial = await selected_grade_denial(request, uid, raw["tier"])
                if tier_denial is not None:
                    return tier_denial, {}
        refusal, plan = await prepare_conversation_turn(request, uid, raw, _latest_user(messages), conversation_id)
        if refusal is not None:
            return refusal, {}
        request.state.conversation_model_plan = plan
        if "tier" in raw or plan is not None:
            async with chat_request_tier_context(request, raw.get("tier", "free")):
                policy = resolve_request_model_policy(messages)
                product_identity = _chat_product_identity_instruction()
        else:
            policy = resolve_model_policy(messages)
            product_identity = PADIEM_IDENTITY_INSTRUCTION
    except BrowserRequestError as exc:
        return _error(exc.code, str(exc), 422), {}
    except ModelPolicyError as exc:
        return _error(exc.code, exc.message, 422), {}
    except CentralRouteUnavailable:  # #10034: blocks unread, refused as "try again"
        return options_unavailable(), {}
    except B62OrchestrationError as exc:
        return _error(exc.code, exc.user_message, exc.status_code), {}

    timing.mark("policy")
    store: HistoryStore | None = request.app.state.history_store
    if conversation_id is not None and store is not None:
        try:
            existing = await store.get_conversation(uid, conversation_id, product_scope=PRODUCT_SCOPE_CHAT)
        except Exception:
            return _error("history_unavailable", "대화 기록을 현재 사용할 수 없습니다.", 503), {}
        if existing is None:
            return _error("conversation_not_found", "대화를 찾을 수 없습니다.", 404), {}
    timing.mark("conversation")

    if getattr(request.app.state, "usage_gate_enforced", False):
        usage_gate: UsageGate = request.app.state.usage_gate
        decision = await usage_gate.authorize(
            raw_ip=request.headers.get("cf-connecting-ip"),
            user_id=uid,
        )
        if not decision.allowed:
            headers = {"Retry-After": str(decision.retry_after_seconds)} if decision.retry_after_seconds is not None else None
            return JSONResponse(
                {"error": {"code": decision.code, "message": decision.user_message}},
                status_code=decision.status_code,
                headers=headers,
            ), {}

    timing.mark("usage")
    user_text = _latest_user(messages)
    from .chat_pc_session import handle_owner_turn
    session_response = await handle_owner_turn(request, user_text=user_text,
        conversation_id=conversation_id, selected_device=raw.get("device_id"),
        owner_turn=messages[-1].get("role") == "user")
    if session_response is not None:
        return session_response, {}
    # The server verification chooses only whether PC tools may be offered.
    # Model interpretation stays inside the same Engine turn.
    from .chat_pc_drive import resolve_chat_pc_stream_context
    from .chat_pc_drive import confirmation_followup
    stored_messages = (existing.get("messages") if isinstance(existing, Mapping)
                      else getattr(existing, "messages", None))
    confirmation_text = (
        confirmation_followup(messages, user_text)
        or confirmation_followup(stored_messages, user_text)
    )
    request.state.pc_confirmation_text = confirmation_text
    from .chat_attachment_pc_confirm import pending_attachment_response
    confirmed_attachment = await pending_attachment_response(
        request, uid=uid, user_text=user_text, conversation_id=conversation_id,
    )
    if confirmed_attachment is not None:
        return confirmed_attachment, {}
    pc_context = await resolve_chat_pc_stream_context(
        request, uid=uid, requested_device_id=raw.get("device_id"),
        user_text=user_text,
    )
    # #7826: a closed PC lane used to leave no trace — the turn was simply answered
    # by the plain path. The reason the resolver recorded joins the existing stage
    # line, so the next measurement names the condition instead of guessing it.
    timing.set_pc_lane_closed(getattr(request.state, "pc_lane_closed", "none"))
    timing.mark("pc_context")
    return None, {
        "bridge": bridge,
        "uid": uid,
        "raw": raw,
        "trace_run_id": trace_run_id,
        "messages": messages,
        "skill": skill,
        "conversation_id": conversation_id,
        "policy": policy,
        "product_identity": product_identity,
        "store": store,
        "existing": existing,
        "pc_context": pc_context,
        "user_text": user_text,
        "confirmation_text": confirmation_text,
        "model_first_on": model_first_on,
    }


async def _answer_orchestration_direct(
    request: Request,
    timing: OrchestrationTiming,
    bridge: Any,
    uid: str,
    policy: Any,
    skill: Any,
    user_text: str,
    conversation_id: str | None,
    answer_context: str | None,
    product_identity: str | None,
    answer_budget_seconds: float,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
) -> JSONResponse:
    """모델 직접 호출·기록·응답 조립 구간.

    본문은 리팩터 전 `_answer_orchestration`의 마지막 연속 구간을 글자 그대로
    옮긴다. `timing.mark` 순서와 elapsed 기준점, await 순서를 그대로 지킨다.
    """
    from .chat_failed_turn import COPY_GENERIC, fail_turn, failure_copy_for

    guard = _turn_guard(
        request, user_id=uid, conversation_id=conversation_id,
        user_text=user_text, sources=grounded_evidence,
    )
    try:
        result = await asyncio.wait_for(
            bridge.start(
                user_id=uid,
                messages=policy.messages,
                skill=skill,
                model_id=policy.model_id,
                user_text=user_text,
                conversation_id=conversation_id,
                additional_system_context=answer_context,
                product_identity=product_identity,
                timeout_seconds=answer_budget_seconds,
                **turn_dispatch_kwargs(request),
            ),
            timeout=answer_budget_seconds,
        )
    except asyncio.TimeoutError:
        await guard.fail(failure_copy_for("upstream_timeout", started=False)[1])
        return _error(
            "upstream_timeout", ENGINE_TIMEOUT_MESSAGE, 504,
            extra_fields=getattr(guard, "failure_fields", None),
        )
    except B62OrchestrationError as exc:
        await fail_turn(guard, exc.code, started=False)
        return _error(
            exc.code, exc.user_message, exc.status_code,
            extra_fields=getattr(guard, "failure_fields", None),
        )
    except asyncio.CancelledError as exc:
        await guard.interrupt(exc, "")
        raise
    except Exception:
        await guard.fail(COPY_GENERIC)
        raise

    timing.mark("engine")
    outcome = await _save_terminal_history(
        request,
        user_id=uid,
        conversation_id=result.conversation_id,
        user_text=result.user_text,
        answer=result.answer,
        action="web_search" if grounded_evidence else "general",
        sources=grounded_evidence,
    )
    saved_id = outcome.conversation_id
    timing.mark("save")
    payload: dict[str, Any] = {
        "orchestration": dict(result.orchestration),
        "answer": result.answer,
        "decision_status": result.decision_status,
    }
    payload.update(outcome.notice_fields)
    payload.update(grounding_notice)
    if grounded_evidence:
        # The browser contract for a grounded answer: the same tool marker and
        # the same public evidence the Chat stream route already returns.
        payload["answer_status"] = "answered_with_evidence"
        payload["evidence"] = grounded_evidence
        payload["tool"] = {"id": "web_search", "title": "웹 검색"}
    if saved_id is not None:
        payload["conversation_id"] = saved_id
    return JSONResponse(payload)


async def _answer_orchestration(request: Request, timing: OrchestrationTiming) -> JSONResponse:
    resp, bundle = await _answer_orchestration_intake(request, timing)
    if resp is not None:
        return resp
    bridge = bundle["bridge"]
    uid = bundle["uid"]
    raw = bundle["raw"]
    trace_run_id = bundle["trace_run_id"]
    messages = bundle["messages"]
    skill = bundle["skill"]
    conversation_id = bundle["conversation_id"]
    policy = bundle["policy"]
    product_identity = bundle["product_identity"]
    store = bundle["store"]
    existing = bundle["existing"]
    pc_context = bundle["pc_context"]
    user_text = bundle["user_text"]
    model_first_on = bundle["model_first_on"]
    # #7165: the owner's own explicit command on a verified PC runs through
    # Claw's composer rule and dispatch (same markers, same backtick span, same
    # confirmation). Chat therefore runs the command instead of answering that
    # a remote AI cannot reach the computer, and nothing model-written can
    # authorize one: the model has no shell tool here.
    if pc_context is not None and isinstance(raw, Mapping):
        from .chat_pc_command import (
            chat_pc_command_for_turn,
            dispatch_chat_pc_command,
            resolve_confirmed_pc_command,
            stage_pc_command_confirmation,
        )
        store = request.app.state.history_store
        if store is None:
            return _error("history_unavailable", "대화 기록을 현재 사용할 수 없습니다.", 503)
        # 2026-11-11: a bare affirmative turn confirms the staged PC command
        # card; the command is re-derived from the server-staged turn.
        confirmed = await resolve_confirmed_pc_command(store, uid, user_text, conversation_id)
        if confirmed is not None:
            return await dispatch_chat_pc_command(
                request, uid=uid, raw=raw, user_text=user_text, command=confirmed,
                pc_context=pc_context, conversation_id=conversation_id, store=store,
            )
        command = chat_pc_command_for_turn(user_text)
        if command is not None:
            from .pc_command_confirmation import direct_command_eligible
            if direct_command_eligible(user_text, command):
                return await dispatch_chat_pc_command(
                    request, uid=uid, raw=raw, user_text=user_text, command=command,
                    pc_context=pc_context, conversation_id=conversation_id, store=store,
                )
            return await stage_pc_command_confirmation(
                request, uid=uid, user_text=user_text, command=command,
                pc_context=pc_context, conversation_id=conversation_id, store=store,
            )
    from .chat_connection_guidance import orchestration_connection_guide

    guidance_response = await orchestration_connection_guide(
        request, uid=uid, user_text=user_text, raw=raw, pc_context=pc_context,
        conversation_id=conversation_id, save_terminal_history=_save_terminal_history)
    if guidance_response is not None: return guidance_response
    # #4469: in production the PADIEM Chat composer is answered by THIS lane
    # (the browser tries the orchestration route first), so the shared public
    # web search has to run here as well. The existing Core search decision,
    # the existing TinyFish/Daum provider and the existing evidence
    # projection are reused unchanged: only the lane that actually answers the
    # turn now runs the retrieval. A request that needs no current external
    # fact still performs no provider call.
    auto_grounding = getattr(request.app.state, "auto_grounding", None)
    prepare_grounding = getattr(auto_grounding, "prepare", None)
    grounding_context: str | None = None
    grounded_evidence: list[dict[str, Any]] = []
    grounding_notice: dict[str, Any] = {}
    auto_plan = None
    if callable(prepare_grounding):
        try:
            _explicit = bool(raw.get("web_search")) if isinstance(raw, dict) else False
            try:
                auto_plan = await prepare_grounding(
                    messages,
                    skill=skill,
                    additional_system_context=None,
                    explicit_search=_explicit,
                )
            except TypeError:
                auto_plan = await prepare_grounding(
                    messages,
                    skill=skill,
                    additional_system_context=None,
                )
        except GroundingError as exc:
            grounding_notice = grounding_fallback_fields(exc)
        if getattr(auto_plan, "error", None) is not None:
            grounding_notice = grounding_fallback_fields(auto_plan.error)
        prepared = getattr(auto_plan, "prepared", None)
        if prepared is not None:
            grounding_context = prepared.context
            grounded_evidence = public_grounding_evidence(prepared.evidence)

    timing.mark("grounding")
    # #6812 계측: 이 턴이 무엇을 얼마나 B14로 보냈는지 한 줄로 남긴다. 새 상한도,
    # 새 차단도 없다 — 숫자만 기록한다.
    _turn_metrics(request).update({
        "tier": str(raw.get("tier") or "free") if isinstance(raw, dict) else "free",
        "conversation": _conversation_hash(conversation_id),
        "web_search": bool(grounded_evidence),
        "evidence_count": len(grounded_evidence),
        "evidence_chars": sum(
            len(str(item.get("snippet") or "")) for item in grounded_evidence
        ),
        "history_turns": len(messages),
        "input_chars": _b14_input_chars(messages, grounding_context),
    })
    # #7165: this lane (the browser tries it first) must carry the same
    # tool-presence sentence the plain Chat lane does. Without it a PC-capable
    # turn still answered "PADIEM is a remote AI, it cannot reach the PC".
    from .chat_routes import join_system_context, pc_note_applies, pc_turn_note

    pc_offer = pc_context.get("pc_tools") if isinstance(pc_context, Mapping) else None
    note_applies = pc_note_applies(user_text, pc_offer)
    pc_connected = bool(pc_offer)
    if note_applies and not pc_connected:
        from .chat_pc_drive import chat_pc_connection_available

        pc_connected = await chat_pc_connection_available(
            request, uid=uid,
            requested_device_id=(raw.get("device_id")
                                 if isinstance(raw, Mapping) else None),
        )
    from .chat_pc_note import orchestration_pc_omission_reason

    reason = orchestration_pc_omission_reason(
        getattr(request.state, "pc_lane_closed", None),
    )
    answer_context = join_system_context(
        grounding_context,
        pc_turn_note(
            pc_offer, pc_connected=pc_connected, omitted_reason=reason,
        ) if note_applies else "",
        # #9655 stage 2: same declared-only guide as the direct Chat lanes.
        declared_card_guide(raw),
    )
    if model_first_on:
        model_first_response = await _answer_model_first(
            request,
            timing=timing,
            uid=uid,
            raw=raw,
            messages=messages,
            skill=skill,
            policy=policy,
            pc_context=pc_context,
            grounding_context=grounding_context,
            grounding_notice=grounding_notice,
            grounded_evidence=grounded_evidence,
            conversation_id=conversation_id,
            user_text=user_text,
            store=store,
            wants_stream=(
                _stream_on_for(request, uid)
                and wants_ndjson(raw, request.headers.get("accept"))
            ),
            confirmation_text=bundle.get("confirmation_text"),
        )
        if model_first_response is not None:
            return model_first_response
    if pc_context is not None:
        from .chat_pc_drive import ChatPCDriveError, _client_lane_run_id, pc_scope_notice_for_run
        from .claw_live_events import chat_pc_orchestration_sse
        begin = getattr(store, "begin_chat_stream_turn", None)
        finish = getattr(store, "finish_chat_stream_turn", None)
        if not callable(begin) or not callable(finish):
            return _error("history_unavailable", "대화 기록을 현재 사용할 수 없습니다.", 503)
        stream_messages = policy.messages
        if conversation_id is not None:
            from .chat_routes import _restore_owner_chat_model_messages
            try:
                stream_messages = await _restore_owner_chat_model_messages(
                    store, uid, conversation_id, existing, list(policy.messages),
                )
            except OverflowError:
                return _error("history_context_too_large", "대화 맥락이 전송 한도를 초과했습니다.", 413)
            except Exception:
                return _error("history_context_incomplete", "대화 맥락을 현재 복원할 수 없습니다.", 503)
        try:
            pc_run_id = _client_lane_run_id(raw.get("pc_run_id")) or trace_run_id
            saved_id = await begin(
                user_id=uid, run_id=pc_run_id, workspace_id=pc_context["workspace_id"],
                user_text=user_text, conversation_id=conversation_id,
            )
        except HistoryForbidden:
            return _error("chat_pc_run_id_conflict", "이미 사용한 PC 작업 실행 ID입니다.", 409)
        except ChatPCDriveError as exc:
            return _error(exc.code, exc.user_message, exc.status_code)
        except Exception as exc:
            error = ChatPCDriveError("chat_pc_store_unavailable", "대화 기록을 현재 사용할 수 없습니다.")
            error.__cause__ = exc
            return JSONResponse({"error": error.public_error()}, status_code=503)
        from .pc_action_context import build_pc_action_context
        action_context = build_pc_action_context(
            stream_messages, user_text=user_text,
            trusted_history=conversation_id is not None,
            tool_results=(("web", grounding_context),),
        ) if pc_context["pc_tools"] is not None else None
        from .pc_delegation_routes import load_pc_delegation

        pc_delegation = (await load_pc_delegation(request, uid)
                         if pc_context["pc_tools"] is not None else None)
        stream = bridge.start_stream(
            user_id=uid, messages=stream_messages, skill=skill, model_id=policy.model_id,
            user_text=user_text, conversation_id=saved_id,
            pc_tools=pc_context["pc_tools"], subject_id=pc_context["subject_id"],
            session_id=pc_run_id, additional_system_context=answer_context,
            product_identity=product_identity,
            **turn_dispatch_kwargs(request),
            **({"pc_action_context": action_context} if action_context is not None else {}),
            **({"pc_delegation": pc_delegation} if pc_delegation is not None else {}),
        )
        async def scope_notice():
            return await pc_scope_notice_for_run(request, run_id=pc_run_id)
        async def fail_stream():
            # A terminal Engine/contract error is evidence of failure; a browser
            # disconnect is not. The existing owner-scoped guard preserves a
            # verified completion and creates no row for an ordinary text turn.
            await store.update_claw_run_status(uid, pc_run_id, "failed")
        async def complete_stream(result):
            fields = {"conversation_id": saved_id}
            try:
                await finish(
                    user_id=uid, run_id=pc_run_id, answer=_answer_to_save(result.answer),
                    **_finish_sources_kwargs(finish, grounded_evidence),
                )
                if pc_context["pc_tools"] is None:
                    from .claw_general_run_history import project_completed_chat_turn
                    await project_completed_chat_turn(
                        request, user_text=user_text, answer=_answer_to_save(result.answer), conversation_id=saved_id,
                    )
            except Exception as exc:
                # Match normal history-save behavior: a verified answer remains
                # visible, and the reader is told that it was not saved.
                fields.update(answer_not_saved(request, exc, stage="finish_chat_stream_turn"))
            fields["turn_status"] = orchestration_turn_status(getattr(result, "orchestration", None), result.answer)
            if (notice := await scope_notice()) is not None:
                fields["scope_notice"] = notice
            return fields
        completion_fields = dict(grounding_notice)
        if grounded_evidence:
            completion_fields.update(answer_status="answered_with_evidence",
                evidence=grounded_evidence, tool={"id": "web_search", "title": "웹 검색"})
        return chat_pc_orchestration_sse(
            stream, pc_run_id=pc_run_id, on_completed=complete_stream,
            on_scope=scope_notice, done_fields=completion_fields, on_failed=fail_stream,
            pending_fields={"run_id": pc_run_id, "conversation_id": saved_id},
            on_interrupted=_pc_interrupt_handler(finish, uid, pc_run_id, grounded_evidence),
        )

    answer_budget_seconds = _answer_budget_seconds(request, timing)
    if _stream_on_for(request, uid) and wants_ndjson(
        raw, request.headers.get("accept")
    ):
        # #6742: 일반 답변도 엔진 토큰이 오는 대로 흘려보낸다. 게이트·등급·PC 순서는 그대로다.
        # #10202: /api/chat/stream 같은 단계별 계약으로 Engine 전체 예산을 보내지 않는다.
        first_token_seconds, idle_seconds = stream_timeout_policy()
        base_kwargs = dict(
            user_id=uid, messages=policy.messages, skill=skill, model_id=policy.model_id,
            user_text=user_text, conversation_id=conversation_id,
            additional_system_context=answer_context, product_identity=product_identity,
            **turn_dispatch_kwargs(request),
        )

        guard = _guard_for(
            request, uid, conversation_id, user_text,
            project_id=(existing or {}).get("project_id")
            if isinstance(existing, dict) else None,
            sources=grounded_evidence,
        )
        completed_stream = _completed_stream_handler(
            request, uid, grounded_evidence, guard, grounding_notice,
        )

        return StreamingResponse(
            ndjson_answer(
                bridge=bridge,
                stream_kwargs={**base_kwargs, "pc_tools": None, "subject_id": None, "session_id": None},
                buffered_kwargs={**base_kwargs, "timeout_seconds": first_token_seconds},
                timing=timing,
                on_completed=completed_stream,
                timeout_seconds=first_token_seconds,
                idle_seconds=idle_seconds,
                on_incomplete=_incomplete_handler(guard),
                notice_language=getattr(guard, "notice_language", None),
            ),
            media_type=NDJSON_MEDIA_TYPE,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    return await _answer_orchestration_direct(
        request, timing, bridge, uid, policy, skill, user_text,
        conversation_id, answer_context, product_identity,
        answer_budget_seconds, grounding_notice, grounded_evidence,
    )


def _model_first_payload(
    answer: str,
    saved_id: str | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    *,
    save_notice: str | None = None,
    turn_status: str = "complete",
    error_code: str | None = None,
    pc_pending: bool = False,
    run_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "orchestration": {
            "events": [],
            "approval_pause": None,
            "continuation_ref": None,
            "answer": answer,
        },
        "answer": answer,
        "decision_status": None,
    }
    payload.update(grounding_notice)
    payload["turn_status"] = turn_status
    if error_code is not None:
        payload["error_code"] = error_code
    if pc_pending:
        payload["pc_pending"] = True
        if run_id is not None:
            payload["run_id"] = run_id
    if grounded_evidence:
        payload.update(
            answer_status="answered_with_evidence",
            evidence=grounded_evidence,
            tool={"id": "web_search", "title": "웹 검색"},
        )
    if saved_id is not None:
        payload["conversation_id"] = saved_id
    if save_notice:
        payload["save_notice"] = save_notice
    return payload


def _model_first_done_fields(
    saved_id: str | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    *,
    save_notice: str | None = None,
    turn_status: str = "complete",
    error_code: str | None = None,
) -> dict[str, Any]:
    fields: dict[str, Any] = dict(grounding_notice)
    fields["turn_status"] = turn_status
    if error_code is not None:
        fields["error_code"] = error_code
    if grounded_evidence:
        fields.update(
            answer_status="answered_with_evidence",
            evidence=grounded_evidence,
            tool={"id": "web_search", "title": "웹 검색"},
        )
    fields["usage"] = None
    if saved_id is not None:
        fields["conversation_id"] = saved_id
        fields["message_id"] = saved_id
    if save_notice:
        fields["save_notice"] = save_notice
    return fields


def _model_first_done_frame(
    saved_id: str | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    *,
    save_notice: str | None = None,
    turn_status: str = "complete",
    error_code: str | None = None,
) -> dict[str, Any]:
    return {
        "type": "done",
        "done": True,
        **_model_first_done_fields(
            saved_id, grounding_notice, grounded_evidence,
            save_notice=save_notice, turn_status=turn_status, error_code=error_code,
        ),
    }


def _model_first_error_response(
    exc: BaseException, *, extra_fields: Mapping[str, str] | None = None,
):
    from .chat_pc_drive import ChatPCDriveError

    if isinstance(exc, (ChatRuntimeError, ChatPCDriveError, B62OrchestrationError)):
        code = exc.code if isinstance(exc.code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", exc.code) else "model_first_failed"
        status = exc.status_code if isinstance(exc.status_code, int) else 502
        return _error(code, exc.user_message, status, extra_fields=extra_fields)
    return _error(
        "model_first_failed",
        "답변을 불러오지 못했습니다. 다시 시도해 주세요.",
        502,
        extra_fields=extra_fields,
    )


def _model_first_error_code(exc: BaseException) -> str:
    from .chat_pc_drive import ChatPCDriveError

    if isinstance(exc, (ChatRuntimeError, ChatPCDriveError, B62OrchestrationError)):
        code = exc.code
        if isinstance(code, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
            return code
    return "model_first_failed"


async def _close_model_first_stream(stream: Any) -> None:
    closer = getattr(stream, "aclose", None)
    if not callable(closer):
        return
    try:
        await closer()
    except Exception:
        pass


async def _first_model_first_event(stream: Any):
    async for event in stream:
        if getattr(event, "tool_call", None) is not None:
            return event
        if getattr(event, "delta_thought", None):
            return event
        if getattr(event, "delta_content", None):
            return event
        if getattr(event, "done", False):
            return event
    return None


async def _model_first_open_stream(
    request: Request,
    *,
    raw: dict[str, Any],
    messages: list[dict[str, str]],
    skill: Any,
    policy: ResolvedModelPolicy,
    context: str | None,
    tools: tuple[Any, ...],
    tool_choice: str = "auto",
):
    guard = await create_guard_from_request(
        request,
        policy.model_id,
        getattr(request.app.state, "central_model_policy_store", None),
        getattr(request.app.state, "b14_catalog_source", None),
    )
    client = apply_guard_to_client(request.app.state.b14_client, guard)
    # The orchestration route itself is surface-neutral; stamp the declared
    # Chat/Claw surface (validated at intake) as the request attribution —
    # the B14 client reads it from the telemetry context, so wrapped and
    # substituted clients keep their existing call shape.
    from .request_contract import declared_product_surface
    from .request_telemetry import set_current_product

    set_current_product(declared_product_surface(request=request))
    if tools:
        return client.stream_text_auto(
            messages,
            skill=skill,
            additional_system_context=context,
            tools=tools,
            tool_choice=tool_choice,
        )
    return client.stream_text_auto(
        messages, skill=skill, additional_system_context=context
    )


#: #7841: the provider keyword that makes a clear PC turn call a tool.
FORCED_REQUIRED = "required"


async def _answer_model_first(
    request: Request,
    *,
    timing: OrchestrationTiming,
    uid: str,
    raw: dict[str, Any],
    messages: list[dict[str, str]],
    skill: Any,
    policy: ResolvedModelPolicy,
    pc_context: dict[str, Any] | None,
    grounding_context: str | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    conversation_id: str | None,
    user_text: str,
    store: HistoryStore | None,
    wants_stream: bool,
    confirmation_text: str | None = None,
):
    if pc_context is not None:
        if not model_supports_pc_tools(policy.model_id):
            return None
        from .chat_pc_drive import chat_pc_route_declares_tools

        if not await chat_pc_route_declares_tools(request, policy.model_id):
            return None
    if getattr(request.app.state, "b14_client", None) is None:
        return None
    # #7841: a reason belongs to this turn only; a reused context must not
    # inherit the previous turn's word.
    reset_wait_reason()
    tools = pc_tools_for_context(pc_context, user_text)
    if confirmation_text is not None:  # "네": the question it answers names the work.
        tools = pc_tools_for_context(pc_context, user_text, confirmation_text=confirmation_text)
    # #7841: the count this turn actually handed the model. A number, not a list:
    # tool names, the device and the account stay out of the timing line.
    timing.set_pc_tools_offered(len(tools))
    # #7841: a turn that clearly asks to work ON the PC must not be answered as
    # prose about PCs. Only such a turn presses for a tool call; every other turn
    # keeps the unchanged "auto" request.
    tool_choice = "auto"
    # The browser sends no device id on an ordinary turn, so an id in the body is
    # the turn naming a device; every other turn has to earn it with its words.
    pressed = confirmation_text is not None
    if tools and pc_task_intent(
        user_text, requested_device=bool(raw.get("device_id")),
    ):
        pressed = True
    if tools and pressed:
        tool_choice = "required"
        timing.set_forced(FORCED_REQUIRED)
    context = grounding_context
    if pc_context is not None or pc_context_is_relevant(
        user_text, requested_device=bool(raw.get("device_id"))
    ):
        context = await model_first_context(
            request, owner_id=uid, grounding_context=grounding_context
        )
    # #7165: the sentence follows the tool tuple this dispatch actually carries.
    from .chat_routes import join_system_context, pc_note_applies, pc_turn_note

    context = join_system_context(
        context,
        pc_turn_note(tools) if pc_note_applies(user_text, tools) else "",
        declared_card_guide(raw),
    )
    common = dict(
        timing=timing,
        raw=raw,
        messages=messages,
        skill=skill,
        policy=policy,
        context=context,
        tools=tools,
        tool_choice=tool_choice,
        uid=uid,
        user_text=user_text,
        conversation_id=conversation_id,
        store=store,
        grounding_notice=grounding_notice,
        grounded_evidence=grounded_evidence,
        grounding_context=grounding_context,
    )
    if wants_stream:
        timing.set_path(PATH_DIRECT)
        return StreamingResponse(
            _model_first_ndjson(request, **common),
            media_type=NDJSON_MEDIA_TYPE,
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )
    return await _model_first_json(request, **common)


async def _model_first_json(
    request: Request,
    *,
    timing: OrchestrationTiming,
    raw: dict[str, Any],
    messages: list[dict[str, str]],
    skill: Any,
    policy: ResolvedModelPolicy,
    context: str | None,
    tools: tuple[Any, ...],
    uid: str,
    user_text: str,
    conversation_id: str | None,
    store: HistoryStore | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    grounding_context: str | None,
    tool_choice: str = "auto",
):
    tool_call = None
    last_event = None
    parts: list[str] = []
    first_token_marked = False
    from .chat_failed_turn import COPY_GENERIC, fail_turn, failure_copy_for

    guard = _turn_guard(
        request, user_id=uid, conversation_id=conversation_id,
        user_text=user_text, sources=grounded_evidence,
    )

    async def _consume_json_stream(active_policy: ResolvedModelPolicy, active_tools: tuple[Any, ...]) -> None:
        nonlocal tool_call, last_event, first_token_marked
        stream = await _model_first_open_stream(
            request,
            raw=raw,
            messages=messages,
            skill=skill,
            policy=active_policy,
            context=context,
            tools=active_tools,
            tool_choice=tool_choice,
        )
        try:
            first = await _first_model_first_event(stream)
            if first is None or (
                first.delta_content is None
                and getattr(first, "delta_thought", None) is None
                and first.tool_call is None
            ):
                return
            if first.tool_call is not None:
                tool_call = first.tool_call
                return
            if getattr(first, "delta_thought", None) and not first_token_marked:
                # A thinking summary is the first visible byte; it is
                # presentation-only and stays out of `parts`.
                first_token_marked = True
                timing.mark("first_token")
            if first.delta_content is not None:
                parts.append(first.delta_content)
                if not first_token_marked:
                    first_token_marked = True
                    timing.mark("first_token")
            async for event in stream:
                candidate_tool_call = getattr(event, "tool_call", None)
                if candidate_tool_call is not None:
                    tool_call = candidate_tool_call
                    break
                if event.delta_content:
                    parts.append(event.delta_content)
                if event.done:
                    last_event = event
                    break
        except ChatRuntimeError as exc:
            if not ended_without_mark(exc.code, parts):
                raise
        finally:
            await _close_model_first_stream(stream)

    try:
        # The declared product tier order is B14's roster: B14 walks every
        # candidate before it returns an error. Chat never substitutes another
        # model after that; one B14 dispatch is the whole attempt.
        async with chat_request_tier_context(request, raw.get("tier", "free")):
            await _consume_json_stream(policy, tools)
        if tool_call is None and not "".join(parts).strip():
            await guard.fail(failure_copy_for("empty_upstream_answer", started=False)[1])
            return _error(
                "model_first_empty",
                "AI가 표시할 답변을 만들지 못했습니다.",
                502,
                extra_fields=getattr(guard, "failure_fields", None),
            )
    except asyncio.CancelledError as exc:
        await guard.interrupt(exc, "".join(parts))
        raise
    except Exception as exc:
        await fail_turn(
            guard, _model_first_error_code(exc), started=bool(parts), partial="".join(parts))
        return _model_first_error_response(
            exc, extra_fields=getattr(guard, "failure_fields", None),
        )

    if tool_call is not None:
        timing.set_tool_called(1)
        offered = {tool.name for tool in tools}
        if tool_call.name not in offered:
            await guard.fail(COPY_GENERIC, partial="".join(parts))
            return _error(
                "model_first_tool_not_allowed",
                "요청한 도구를 실행할 수 없습니다.",
                403,
                extra_fields=getattr(guard, "failure_fields", None),
            )
        timing.set_path(PATH_TOOL)
        from .chat_pc_errors import ChatPCApprovalPause

        try:
            outcome = await execute_model_first_tool(
                request,
                tool_name=tool_call.name,
                policy=policy,
                messages=messages,
                skill=skill,
                raw=raw,
                user_text=user_text,
                conversation_id=conversation_id,
                store=store,
                grounding_context=grounding_context,
                result_wait_seconds=_answer_budget_seconds(request, timing),
            )
            reason = last_wait_reason()
            if reason != PC_DISPATCH_WAIT_NONE:
                timing.set_reason(reason)
        except ChatPCApprovalPause as paused:
            guard.settled = True
            timing.mark("engine")
            paused_payload: dict[str, Any] = {
                "orchestration": dict(paused.orchestration),
                "answer": None,
                "decision_status": None,
            }
            paused_payload.update(grounding_notice)
            if paused.conversation_id is not None:
                paused_payload["conversation_id"] = paused.conversation_id
            return JSONResponse(paused_payload)
        except Exception as exc:
            await fail_turn(
                guard, _model_first_error_code(exc), started=bool(parts), partial="".join(parts))
            return _model_first_error_response(
                exc, extra_fields=getattr(guard, "failure_fields", None),
            )
        if outcome is None:
            await guard.fail(COPY_GENERIC, partial="".join(parts))
            return _error(
                "model_first_tool_unavailable",
                "PC 작업을 시작하지 못했습니다. 다시 시도해 주세요.",
                502,
                extra_fields=getattr(guard, "failure_fields", None),
            )
        guard.settled = True
        answer, saved_id = outcome
        save_notice = getattr(outcome, "save_notice", None)
        timing.mark("engine")
        timing.mark("save")
        pending, needs_confirmation, lane_failed, error_code, turn_status = (
            model_first_turn_state(
                outcome, reason,
                still_pending=result_still_pending(),
                no_result_code=PC_DISPATCH_NO_RESULT_CODE,
            )
        )
        waiting = pending and not lane_failed and not needs_confirmation
        return JSONResponse(
            _model_first_payload(
                answer, saved_id, grounding_notice, grounded_evidence,
                save_notice=save_notice,
                turn_status=turn_status,
                error_code=error_code,
                pc_pending=waiting,
                run_id=pending_run_id() if waiting else None,
            )
        )

    timing.set_path(PATH_DIRECT)
    # #7841: the model answered in text, so it requested none of the tools it was
    # given. Recorded next to the count so a reader can tell "nothing offered"
    # from "offered and not taken".
    timing.set_tool_called(0)
    answer = "".join(parts).strip()
    if not answer:
        await guard.fail(failure_copy_for("empty_upstream_answer", started=False)[1])
        return _error(
            "model_first_empty", "AI가 표시할 답변을 만들지 못했습니다.", 502,
            extra_fields=getattr(guard, "failure_fields", None),
        )
    if answer_cut_short(last_event):
        timing.mark("engine")
        cut = await keep_cut_answer(guard, answer)
        timing.mark("save")
        return JSONResponse({
            **_model_first_payload(answer, None, grounding_notice, grounded_evidence), **cut})
    guard.settled = True
    timing.mark("engine")
    outcome = await _save_terminal_history(
        request,
        user_id=uid,
        conversation_id=conversation_id,
        user_text=user_text,
        answer=answer,
        sources=grounded_evidence,
    )
    saved_id = outcome.conversation_id
    timing.mark("save")
    return JSONResponse(
        _model_first_payload(
            answer, saved_id, grounding_notice, grounded_evidence,
            save_notice=outcome.notice_fields.get("save_notice"),
            turn_status=turn_status_fields(answer).get("turn_status", "complete"),
        )
    )


async def _model_first_ndjson(
    request: Request,
    *,
    timing: OrchestrationTiming,
    raw: dict[str, Any],
    messages: list[dict[str, str]],
    skill: Any,
    policy: ResolvedModelPolicy,
    context: str | None,
    tools: tuple[Any, ...],
    uid: str,
    user_text: str,
    conversation_id: str | None,
    store: HistoryStore | None,
    grounding_notice: dict[str, Any],
    grounded_evidence: list[dict[str, Any]],
    grounding_context: str | None,
    tool_choice: str = "auto",
):
    tool_call = None
    last_event = None
    parts: list[str] = []
    thought_emitted = False
    first_token_marked = False
    answer_started_emitted = False
    progress = ProgressFrameBuilder()
    guard = _guard_for(request, uid, conversation_id, user_text, sources=grounded_evidence)

    def _answer_started_frame() -> dict[str, Any] | None:
        nonlocal answer_started_emitted
        if answer_started_emitted:
            return None
        answer_started_emitted = True
        return progress.frame("answer_started")

    async def _iter_ndjson_attempt(active_policy: ResolvedModelPolicy, active_tools: tuple[Any, ...]):
        nonlocal tool_call, last_event, thought_emitted, first_token_marked
        stream = await _model_first_open_stream(
            request,
            raw=raw,
            messages=messages,
            skill=skill,
            policy=active_policy,
            context=context,
            tools=active_tools,
            tool_choice=tool_choice,
        )
        try:
            first = await _first_model_first_event(stream)
            if first is None or (
                first.delta_content is None
                and getattr(first, "delta_thought", None) is None
                and first.tool_call is None
            ):
                return
            if first.tool_call is not None:
                if getattr(first, "delta_thought", None):
                    thought_emitted = True
                    if not first_token_marked:
                        first_token_marked = True
                        timing.mark("first_token")
                    yield line({"type": "thought", "text": getattr(first, "delta_thought", None)})
                tool_call = first.tool_call
                return
            if getattr(first, "delta_thought", None):
                thought_emitted = True
                if not first_token_marked:
                    first_token_marked = True
                    timing.mark("first_token")
                yield line({"type": "thought", "text": getattr(first, "delta_thought", None)})
            if first.delta_content is not None:
                if not first_token_marked:
                    first_token_marked = True
                    timing.mark("first_token")
                parts.append(first.delta_content)
                started = _answer_started_frame()
                if started is not None:
                    yield line(started)
                yield line({"type": "delta", "text": first.delta_content})
            async for event in stream:
                candidate_tool_call = getattr(event, "tool_call", None)
                if candidate_tool_call is not None:
                    if getattr(event, "delta_thought", None):
                        thought_emitted = True
                        yield line({"type": "thought", "text": getattr(event, "delta_thought", None)})
                    tool_call = candidate_tool_call
                    break
                if getattr(event, "delta_thought", None):
                    thought_emitted = True
                    yield line({"type": "thought", "text": getattr(event, "delta_thought", None)})
                if event.delta_content:
                    parts.append(event.delta_content)
                    started = _answer_started_frame()
                    if started is not None:
                        yield line(started)
                    yield line({"type": "delta", "text": event.delta_content})
                if event.done:
                    last_event = event
                    break
        except ChatRuntimeError as exc:
            if not ended_without_mark(exc.code, parts):
                raise
        finally:
            await _close_model_first_stream(stream)

    try:
        yield line({"type": "meta", "stream": True})
        if grounding_context or grounded_evidence:
            # Grounding ran before this stream opened; show its stage pair at
            # the head of the sequence instead of hiding it entirely.
            web_started = progress.frame("tool_started", tool_name="web_search")
            if web_started is not None:
                yield line(web_started)
            web_completed = progress.frame("tool_completed", tool_name="web_search")
            if web_completed is not None:
                yield line(web_completed)
        # B14 owns the declared tier roster and walks it in order before an
        # error reaches Chat; never retry a second model here.
        async with chat_request_tier_context(request, raw.get("tier", "free")):
            async for chunk in _iter_ndjson_attempt(policy, tools):
                yield chunk
        if tool_call is None and not "".join(parts).strip():
            extra = await _guard_fail_code(guard, "empty_upstream_answer", False)
            yield line({"type": "error", "code": "model_first_empty", **extra})
            return

        if tool_call is not None:
            timing.set_tool_called(1)
            if tool_call.name not in {tool.name for tool in tools}:
                extra = await _guard_fail_generic(guard, "".join(parts))
                yield line(
                    {"type": "error", "code": "model_first_tool_not_allowed", **extra}
                )
                return
            timing.set_path(PATH_TOOL)
            from .chat_pc_errors import ChatPCApprovalPause

            started = progress.frame("tool_started", tool_name=tool_call.name)
            if started is not None:
                yield line(started)
            try:
                outcome = await execute_model_first_tool(
                    request,
                    tool_name=tool_call.name,
                    policy=policy,
                    messages=messages,
                    skill=skill,
                    raw=raw,
                    user_text=user_text,
                    conversation_id=conversation_id,
                    store=store,
                    grounding_context=grounding_context,
                    result_wait_seconds=_answer_budget_seconds(request, timing),
                )
                reason = last_wait_reason()
                if reason != PC_DISPATCH_WAIT_NONE:
                    timing.set_reason(reason)
            except ChatPCApprovalPause as paused:
                guard.settled = True
                timing.mark("engine")
                pause_frame: dict[str, Any] = {
                    "type": "orchestration_pause",
                    "orchestration": dict(paused.orchestration),
                }
                if paused.conversation_id is not None:
                    pause_frame["conversation_id"] = paused.conversation_id
                yield line(pause_frame)
                return
            except Exception as exc:
                extra = await _guard_fail_code(
                    guard, _model_first_error_code(exc), bool(parts), "".join(parts))
                failed = progress.frame("tool_failed", tool_name=tool_call.name)
                if failed is not None:
                    yield line(failed)
                yield line(
                    {"type": "error", "code": _model_first_error_code(exc), **extra}
                )
                return
            if outcome is None:
                extra = await _guard_fail_generic(guard, "".join(parts))
                failed = progress.frame("tool_failed", tool_name=tool_call.name)
                if failed is not None:
                    yield line(failed)
                yield line(
                    {"type": "error", "code": "model_first_tool_unavailable", **extra}
                )
                return
            guard.settled = True
            answer, saved_id = outcome
            save_notice = getattr(outcome, "save_notice", None)
            timing.mark("engine")
            timing.mark("save")
            pending, needs_confirmation, failed_lane, error_code, _ = model_first_turn_state(outcome, reason,
                still_pending=result_still_pending(), no_result_code=PC_DISPATCH_NO_RESULT_CODE)
            if needs_confirmation and not failed_lane:
                if (started_answer := _answer_started_frame()) is not None:
                    yield line(started_answer)
                yield line({"type": "delta", "text": answer})
                yield line(_model_first_done_frame(saved_id, grounding_notice, grounded_evidence,
                    save_notice=save_notice, turn_status="needs_confirmation"))
                return
            if failed_lane:
                # The server's verdict owns the card and the turn state, not
                # the model's prose. PR1.1 (나): no dispatch visible at the
                # check may still register late, so the card names only that
                # the result was not confirmed.
                failed = progress.frame(
                    "tool_failed", tool_name=tool_call.name,
                    label=("PC 작업 결과를 확인하지 못했어요"
                           if reason == PC_DISPATCH_NO_RESULT_CODE
                           and last_dispatch_state() == "none" else None),
                )
                if failed is not None:
                    yield line(failed)
                yield line({"type": "delta", "text": answer})
                yield line(_model_first_done_frame(saved_id, grounding_notice, grounded_evidence,
                    save_notice=save_notice, turn_status="failed", error_code=error_code))
                return
            if pending:
                # Still working on the PC: the card stays open and the turn
                # state matches the waiting answer. Never mark the tool done.
                started_answer = _answer_started_frame()
                if started_answer is not None:
                    yield line(started_answer)
                yield line({"type": "delta", "text": answer})
                yield line({"type": "done", "done": True, "pc_pending": True,
                    "run_id": pending_run_id(), **_model_first_done_frame(saved_id,
                        grounding_notice, grounded_evidence, save_notice=save_notice,
                        turn_status="in_progress")})
                return
            completed = progress.frame("tool_completed", tool_name=tool_call.name)
            if completed is not None:
                yield line(completed)
            started_answer = _answer_started_frame()
            if started_answer is not None:
                yield line(started_answer)
            yield line({"type": "delta", "text": answer})
            yield line(_model_first_done_frame(saved_id, grounding_notice, grounded_evidence,
                save_notice=save_notice, turn_status="complete"))
            return

        timing.set_path(PATH_DIRECT)
        timing.set_tool_called(0)
        answer = "".join(parts).strip()
        if not answer:
            extra = await _guard_fail_code(guard, "empty_upstream_answer", False)
            yield line({"type": "error", "code": "model_first_empty", **extra})
            return
        if answer_cut_short(last_event):
            timing.mark("engine")
            cut = await keep_cut_answer(guard, answer)
            timing.mark("save")
            # 끝 신호가 없었으면 완료 신호를 지어내지 않는다.
            ending = (_model_first_done_frame(None, grounding_notice, grounded_evidence)
                      if last_event is not None else {"type": "error", "code": NO_END_MARK_CODE})
            yield line({**ending, **cut})
            return
        guard.settled = True
        timing.mark("engine")
        outcome = await _save_terminal_history(
            request,
            user_id=uid,
            conversation_id=conversation_id,
            user_text=user_text,
            answer=answer,
            sources=grounded_evidence,
        )
        saved_id = outcome.conversation_id
        timing.mark("save")
        yield line(
            {
                "type": "done",
                "done": True,
                **_model_first_done_fields(
                    saved_id, grounding_notice, grounded_evidence,
                    save_notice=outcome.notice_fields.get("save_notice"),
                    turn_status=turn_status_fields(answer).get(
                        "turn_status", "complete"
                    ),
                ),
            }
        )
    except (asyncio.CancelledError, GeneratorExit) as exc:
        await guard.interrupt(exc, "".join(parts))
        raise
    except Exception as exc:
        extra = await _guard_fail_code(
            guard, _model_first_error_code(exc), bool(parts), "".join(parts))
        yield line({"type": "error", "code": _model_first_error_code(exc), **extra})
    finally:
        timing.emit()


def _resume_skill():
    try:
        from .task_modes import get_task_mode

        return get_task_mode("auto")
    except Exception:
        from types import SimpleNamespace

        return SimpleNamespace(id="auto")

async def api_orchestration_resume(request: Request) -> JSONResponse:
    from .connector_tool_continuation import (
        load_active_connector_tool_pause,
        resume_connector_tool_pause,
    )

    bridge = _bridge(request)
    connector_engine = getattr(request.app.state, "connector_tool_engine_client", None)
    if bridge is None and connector_engine is None:
        return _error("orchestration_unavailable", "작업 진행 상태 기능을 현재 사용할 수 없습니다.", 503)
    uid = _user_id(request)
    if uid is None:
        return _error("unauthorized", "이 기능을 사용하려면 로그인이 필요합니다.", 401)
    is_connector_continuation = False
    try:
        raw = await _json_body(request)
        continuation_ref, pause_id, outcome = parse_approval_intent(raw)
        connector_paused = (
            await load_active_connector_tool_pause(
                request,
                user_id=uid,
                continuation_ref=continuation_ref,
                has_bridge=bridge is not None,
            )
            if (
                connector_engine is not None
                or getattr(request.app.state, "connector_tool_pause_store", None) is not None
            )
            else None
        )
        if connector_paused is not None:
            is_connector_continuation = True
            pause_store, snapshot = connector_paused
            result = await resume_connector_tool_pause(
                request,
                store=pause_store,
                snapshot=snapshot,
                pause_id=pause_id,
                outcome=outcome,
            )
        else:
            if bridge is None:
                return _error("orchestration_unavailable", "작업 진행 상태 기능을 현재 사용할 수 없습니다.", 503)

            async def user_credential_resolver(selection):
                raise B62OrchestrationError(
                    "byok_direct_only",
                    "BYOK는 Chat 직접 호출 경로를 사용합니다.",
                    status_code=409,
                )

            result = await bridge.resume(
                user_id=uid,
                continuation_ref=continuation_ref,
                pause_id=pause_id,
                outcome=outcome,
                user_credential_resolver=user_credential_resolver,
            )
    except B62OrchestrationError as exc:
        return _error(exc.code, exc.user_message, exc.status_code)

    # #4469: resume must keep the same public evidence contract as the
    # original grounded turn, so the sources survive an approval continuation.
    grounded_evidence: list[dict[str, Any]] = []
    auto_grounding = getattr(request.app.state, "auto_grounding", None)
    prepare_grounding = getattr(auto_grounding, "prepare", None)
    if (
        not is_connector_continuation
        and callable(prepare_grounding)
        and isinstance(result.user_text, str)
        and result.user_text.strip()
    ):
        try:
            try:
                auto_plan = await prepare_grounding(
                    [{"role": "user", "content": result.user_text}],
                    skill=_resume_skill(),
                    additional_system_context=None,
                    explicit_search=False,
                )
            except TypeError:
                auto_plan = await prepare_grounding(
                    [{"role": "user", "content": result.user_text}],
                    skill=_resume_skill(),
                    additional_system_context=None,
                )
        except GroundingError:
            auto_plan = None
        prepared = getattr(auto_plan, "prepared", None) if auto_plan is not None else None
        if prepared is not None:
            grounded_evidence = public_grounding_evidence(prepared.evidence)

    stream_run_id = getattr(result, "stream_run_id", None)
    if stream_run_id is not None:
        # The first stream already persisted its user turn before pausing.
        # Resume appends only the answer, under the same owner/run receipt.
        saved_id = result.conversation_id
        save_notice_fields = {}
        finish = getattr(getattr(request.app.state, "history_store", None), "finish_chat_stream_turn", None)
        if isinstance(result.answer, str) and result.answer and callable(finish):
            try:
                saved_id = await finish(
                    user_id=uid, run_id=stream_run_id, answer=_answer_to_save(result.answer),
                    **_finish_sources_kwargs(finish, grounded_evidence),
                )
            except Exception as exc:
                save_notice_fields = answer_not_saved(request, exc, stage="finish_resumed_turn")
    else:
        if isinstance(result.answer, str) and result.answer:
            outcome = await _save_terminal_history(
                request,
                user_id=uid,
                conversation_id=result.conversation_id,
                user_text=result.user_text,
                answer=result.answer,
                action="connector" if is_connector_continuation else "general",
                sources=grounded_evidence,
            )
            saved_id = outcome.conversation_id
            save_notice_fields = outcome.notice_fields
        else:
            # 빈 답 이어가기는 새로 저장하지 않는다: 일시 정지 때 이미 저장된
            # 원래 턴이 그대로 남는다(거부·취소 결정도 새 교환을 만들지 않는다).
            saved_id = result.conversation_id
            save_notice_fields = {}
    payload: dict[str, Any] = {
        "orchestration": dict(result.orchestration),
        "answer": result.answer,
        "decision_status": result.decision_status,
    }
    payload.update(save_notice_fields)
    if grounded_evidence:
        payload["answer_status"] = "answered_with_evidence"
        payload["evidence"] = grounded_evidence
        payload["tool"] = {"id": "web_search", "title": "웹 검색"}
    if saved_id is not None:
        payload["conversation_id"] = saved_id
    return JSONResponse(payload)


async def api_orchestration_cancel(request: Request) -> JSONResponse:
    from .connector_tool_continuation import (
        cancel_connector_tool_pause,
        load_active_connector_tool_pause,
    )

    bridge = _bridge(request)
    connector_engine = getattr(request.app.state, "connector_tool_engine_client", None)
    if bridge is None and connector_engine is None:
        return _error("orchestration_unavailable", "작업 진행 상태 기능을 현재 사용할 수 없습니다.", 503)
    uid = _user_id(request)
    if uid is None:
        return _error("unauthorized", "이 기능을 사용하려면 로그인이 필요합니다.", 401)
    try:
        raw = await _json_body(request)
        continuation_ref = parse_cancel_intent(raw)
        connector_paused = (
            await load_active_connector_tool_pause(
                request,
                user_id=uid,
                continuation_ref=continuation_ref,
                has_bridge=bridge is not None,
            )
            if (
                connector_engine is not None
                or getattr(request.app.state, "connector_tool_pause_store", None) is not None
            )
            else None
        )
        if connector_paused is not None:
            pause_store, snapshot = connector_paused
            result = await cancel_connector_tool_pause(
                request,
                store=pause_store,
                snapshot=snapshot,
            )
        else:
            if bridge is None:
                return _error("orchestration_unavailable", "작업 진행 상태 기능을 현재 사용할 수 없습니다.", 503)
            result = await bridge.cancel(user_id=uid, continuation_ref=continuation_ref)
    except B62OrchestrationError as exc:
        return _error(exc.code, exc.user_message, exc.status_code)
    return JSONResponse(
        {
            "orchestration": dict(result.orchestration),
            "answer": None,
            "decision_status": "cancelled",
        }
    )


def install_orchestration_routes(
    app: Any,
    bridge: B62EngineOrchestrationBridge | None,
    *,
    stream_enabled: bool = False,
    stream_users: frozenset[str] | None = None,
    model_first_enabled: bool = False,
) -> None:
    """Install routes ahead of the catch-all static Mount without changing app_factory."""
    app.state.orchestration_bridge = bridge
    app.state.orchestration_stream_enabled = stream_enabled
    app.state.orchestration_stream_users = frozenset(stream_users or ())
    app.state.model_first_enabled = model_first_enabled
    routes = [
        Route("/api/orchestration/status", orchestration_status, methods=["GET"]),
        Route("/api/orchestration", api_orchestration, methods=["POST"]),
        Route("/api/orchestration/resume", api_orchestration_resume, methods=["POST"]),
        Route("/api/orchestration/cancel", api_orchestration_cancel, methods=["POST"]),
    ]
    for route in reversed(routes):
        app.router.routes.insert(0, route)
