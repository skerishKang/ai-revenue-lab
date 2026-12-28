"""Same-origin browser routes for B62 orchestration presentation/approval intent."""

from __future__ import annotations


import inspect
import json
import logging
import math
import re
from collections.abc import Mapping
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .grounding import GroundingError
from .history import HistoryForbidden, HistoryStore
from .orchestration_bridge import (
    B62EngineOrchestrationBridge,
    B62OrchestrationError,
)
from .orchestration_timing import OrchestrationTiming
from .public_chat import public_chat_result
from .answer_save_truth import (
    answer_not_saved,
)
from .swallowed_failure_log import log_swallowed_failure
from .turn_save_recovery import finish_save
from .work_lane_handover import hand_over_every_start


_LOG = logging.getLogger(__name__)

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
            "snippet": getattr(item, "screen_snippet", item.snippet),
            "retrieved_at": item.retrieved_at,
            "provider": item.provider,
            "source_type": item.source_type,
        }
        for item in items
    ]
    projected = public_chat_result({"evidence": raw})
    evidence = projected.get("evidence", [])
    return evidence if isinstance(evidence, list) else []


def _turn_metrics(request: Request) -> dict[str, object]:
    """This turn's own counters, created once per request."""
    state = getattr(request, "state", None)
    metrics = getattr(state, "orchestration_turn", None)
    if not isinstance(metrics, dict):
        metrics = {}
        if state is not None:
            state.orchestration_turn = metrics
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


def note_turn_metrics(
    request: Request, raw: Any, *, conversation_id: object, messages: list[dict[str, str]],
    context: str | None, evidence: list[dict[str, Any]],
) -> None:
    """이 턴이 모델에게 무엇을 얼마나 보냈는지 숫자로만 적는다. 두 길이 같이 쓴다."""
    _turn_metrics(request).update({
        "tier": str(raw.get("tier") or "free") if isinstance(raw, dict) else "free",
        "conversation": _conversation_hash(conversation_id),
        "web_search": bool(evidence),
        "evidence_count": len(evidence),
        "evidence_chars": sum(len(str(item.get("snippet") or "")) for item in evidence),
        "history_turns": len(messages),
        "input_chars": _b14_input_chars(messages, context),
    })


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


def _stream_turn_summary(request: Request, response: Any, timing: Any, *, ended: Any = None) -> None:
    """Emit the one summary line when the stream actually ends.

    ``ended`` names how a stream that raised nothing ended; the Chat stream route sends
    its failures as frames.
    """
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
            try:
                # 받는 쪽이 떠나면 안쪽 흐름도 바로 끝내, 끊긴 턴을 남기게 한다.
                if callable(close := getattr(original, "aclose", None)):
                    await close()
            finally:
                _emit_turn_summary(request, timing, code or (ended() if ended is not None else None))

    response.body_iterator = wrapped()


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


def _resume_skill():
    try:
        from .task_modes import get_task_mode

        return get_task_mode("auto")
    except Exception:
        from types import SimpleNamespace

        return SimpleNamespace(id="auto")

async def api_orchestration_resume(request: Request) -> JSONResponse:
    """승인이나 거절을 받아 멈춘 일을 잇는다. 화면이 떠나도 끝까지 하고 저장한다."""
    from .pc_resume import finish_even_if_left

    return await finish_even_if_left(_resume_orchestration(request))


async def _resume_orchestration(request: Request) -> JSONResponse:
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
    from .pc_resume import ResumedPcRun
    pc_run = ResumedPcRun(request, getattr(request.app.state, "history_store", None), uid)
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
                pc_run=pc_run,
            )
    except B62OrchestrationError as exc:
        if exc.code == "continuation_expired":
            await pc_run.close("timed_out")
        if pc_run.sent:
            return _resumed_pc_response(await pc_run.after_error(), pc_run.run_id, None)
        return _error(exc.code, exc.user_message, exc.status_code)
    if result.decision_status == "denied":
        await pc_run.close("cancelled")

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

    if pc_run.run_id is not None and result.decision_status != "denied" \
            and result.orchestration.get("approval_pause") is None:
        # 질문과 실행 기록은 멈추기 전에 이미 남았다. 답만 붙이고 그 기록을 닫는다.
        settled = await pc_run.settle(result, sources=grounded_evidence)
        return _resumed_pc_response(
            settled, pc_run.run_id, result.decision_status,
            orchestration=result.orchestration, evidence=grounded_evidence)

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


def _resumed_pc_response(
    outcome: Any, run_id: str | None, decision_status: str | None, *,
    orchestration: Mapping[str, Any] | None = None, evidence: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    """이어 간 PC 일의 답. 끝남, 실패, 확인 필요, 일하는 중을 다른 길과 같은 칸으로 알린다."""
    answer, saved_id = outcome
    waiting = outcome.turn_status == "in_progress"
    payload = _model_first_payload(
        answer, saved_id, {}, evidence or [], save_notice=getattr(outcome, "save_notice", None),
        turn_status=outcome.turn_status or "complete", error_code=getattr(outcome, "error_code", None),
        pc_pending=waiting, run_id=run_id if waiting else None)
    if orchestration is not None:
        payload["orchestration"] = dict(orchestration)
    return JSONResponse({**payload, "decision_status": decision_status})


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
            from .pc_resume import ResumedPcRun

            pc_run = ResumedPcRun(request, getattr(request.app.state, "history_store", None), uid)
            result = await bridge.cancel(user_id=uid, continuation_ref=continuation_ref, pc_run=pc_run)
            await pc_run.close("cancelled")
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
) -> None:
    """Install routes ahead of the catch-all static Mount without changing app_factory."""
    app.state.orchestration_bridge = bridge
    routes = [
        Route("/api/orchestration/status", orchestration_status, methods=["GET"]),
        Route("/api/orchestration", hand_over_every_start, methods=["POST"]),
        Route("/api/orchestration/resume", api_orchestration_resume, methods=["POST"]),
        Route("/api/orchestration/cancel", api_orchestration_cancel, methods=["POST"]),
    ]
    for route in reversed(routes):
        app.router.routes.insert(0, route)
