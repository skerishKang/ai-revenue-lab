"""#9591 2단계: 끊긴 턴 이어서 받기 — 마지막 부분 답을 같은 질문으로 이어 쓴다.

chat_routes에서 옮긴 분리 모듈이다. 등록은 member_tier_read_routes와 같은
방식(register_chat_continue_routes)으로 하고, 공통 응답·스트림 도구는
chat_routes의 기존 정의를 그대로 가져다 쓴다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from .auth_routes import auth_ready, current_user_id
from .bounded_request_body import RequestBodyTooLarge, read_bounded_request_body
from .b14_client import ChatRuntimeError
from .chat_failed_turn import (
    COPY_INTERRUPTED,
    FAILED_CONTENTS,
    TurnSaveGuard,
    continuation_capable,
    continuation_tail,
    continuation_turn,
)
from .chat_routes import (
    _api_chat_stream_response,
    _close_stream,
    _conversation_not_found,
    _login_required_response,
    _public_sse,
    _too_large_response,
    _usage_denied_response,
)
from .central_model_route_runtime import CentralRouteUnavailable, chat_request_tier_context
from .conversation_model_options import options_unavailable, prepare_conversation_turn, turn_options_for_request
from .conversation_routes import _history_unavailable
from .final_dispatch_guard_wiring import apply_guard_to_client, create_guard_from_request
from .harness_tool_rules import strip_turn_status_footer, turn_status_fields
from .history import HistoryForbidden, PRODUCT_SCOPE_CHAT
from .history_ids import validate_conversation_id
from .member_grade_access import selected_admin_denial, selected_grade_denial
from .model_policy import request_tier_context, resolve_request_model_policy
from .request_contract import MAX_BROWSER_BODY_BYTES
from .pc_dispatch_wait_window import request_language
from .usage_gate import UsageGate
from padiem_ai_core.conversation_bounds import conversation_turn_scope

from .answer_save_truth import (
    NO_END_MARK_CODE, answer_cut_short, answer_not_saved, keep_cut_answer, stopped_answer_fields,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


def _continuation_unavailable() -> JSONResponse:
    return JSONResponse(
        {"error": {"code": "continuation_unavailable", "message": "이어서 받기를 사용할 수 없습니다. 다시 시도를 이용해 주세요."}},
        status_code=409,
    )


async def api_chat_continue(request: Request):
    try:
        response = await _api_chat_continue_body(request)
    except CentralRouteUnavailable:  # #10034: blocks unread, refused as "try again"
        response = options_unavailable()
    return _name_the_turn(response, getattr(getattr(request, "state", None), "continued_turn", None))


def _name_the_turn(response, turn: tuple[str, bool] | None):
    """답을 만들기 전에 거절했으면 일부 답은 그대로 있다. 어느 대화이고 다시 이어 받을 수 있는지 알린다."""
    if turn is None or not isinstance(response, JSONResponse):
        return response
    conversation_id, continuable = turn
    headers = {name: value for name, value in response.headers.items() if name != "content-length"}
    return JSONResponse(
        {**json.loads(response.body), "conversation_id": conversation_id, "continuable": continuable},
        status_code=response.status_code, headers=headers)


async def _api_chat_continue_body(request: Request):
    """#9591 2단계: 마지막 부분 답 턴을 같은 질문으로 이어 쓰기한다.

    저장된 일부 답의 끝을 B14에 continuation으로 보내고, 이어진 글을 같은
    턴에 붙여 완성으로 저장한다. 다시 끊기면 늘어난 일부 답으로 남는다.
    """
    try:
        body = await read_bounded_request_body(request, max_bytes=MAX_BROWSER_BODY_BYTES)
    except RequestBodyTooLarge:
        return _too_large_response()
    try:
        raw = json.loads(body.decode("utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("object body required")
        cid = validate_conversation_id(raw.get("conversation_id"))
        if cid is None:
            raise ValueError("conversation_id required")
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return JSONResponse({"error": {"code": "invalid_request", "message": "요청 형식이 올바르지 않습니다."}}, status_code=422)

    uid = current_user_id(request) if auth_ready(request) else None
    if uid is None and getattr(getattr(request.app.state, "settings", None), "runtime_mode", None) != "mock":
        return _login_required_response()
    store = getattr(request.app.state, "history_store", None)
    if store is None:
        return _history_unavailable()
    if not continuation_capable(store):
        return _continuation_unavailable()
    try:
        conversation = await store.get_conversation(uid, cid, product_scope=PRODUCT_SCOPE_CHAT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="chat_continue_routes", stage="load_conversation", exc=exc)
        return _history_unavailable()
    if conversation is None:
        return _conversation_not_found()
    request.state.continued_turn = (cid, False)
    messages = conversation.get("messages") or []
    turn = continuation_turn(messages)
    if turn is None:
        return _continuation_unavailable()
    question, partial_text = turn
    request.state.continued_turn = (cid, True)
    stored_project = conversation.get("project_id")
    project_id = stored_project if isinstance(stored_project, str) and stored_project else None

    if "tier" in raw:
        if raw.get("tier") == "admin":
            admin_denial = await selected_admin_denial(request, uid)
            if admin_denial is not None:
                return admin_denial
        else:
            tier_denial = await selected_grade_denial(request, uid, raw["tier"])
            if tier_denial is not None:
                return tier_denial

    if getattr(request.app.state, "usage_gate_enforced", False):
        usage_gate: UsageGate = request.app.state.usage_gate
        usage_decision = await usage_gate.authorize(
            raw_ip=request.headers.get("cf-connecting-ip"),
            user_id=uid,
        )
        if usage_decision is not None and not usage_decision.allowed:
            return _usage_denied_response(usage_decision)

    refusal, plan = await prepare_conversation_turn(request, uid, raw, question, cid)
    if refusal is not None:
        return refusal
    request.state.conversation_model_plan = plan

    context_messages = []
    context_source = list(messages)
    context_source.pop()
    for message in context_source:
        if not isinstance(message, dict) or message.get("role") not in ("user", "assistant"):
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        if message["role"] == "assistant" and (
            message.get("status") in ("partial", "failed") or content in FAILED_CONTENTS
        ):
            continue
        context_messages.append({"role": message["role"], "content": content})
    tail = continuation_tail(partial_text)
    # #9673: 부분 답에 실린 출처는 이어 쓴 완성본에도 남긴다.
    existing_sources = messages[-1].get("sources") if messages else None

    async with chat_request_tier_context(request, raw.get("tier", "free")) as tier_binding:
        tier_id, route_model = tier_binding
        policy = resolve_request_model_policy(context_messages)
        try:
            dispatch_guard = await create_guard_from_request(
                request,
                policy.model_id,
                request.app.state.central_model_policy_store,
                request.app.state.b14_catalog_source,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="chat_continue_routes", stage="create_dispatch_guard", exc=exc)
            return _history_unavailable()
        if isinstance(dispatch_guard, BaseException):
            return _history_unavailable()
        client = apply_guard_to_client(request.app.state.b14_client, dispatch_guard)
        save_guard = TurnSaveGuard(
            store, uid, cid, question, project_id,
            notice_language=request_language(request),
        )
        stream = client.stream_text_auto(context_messages, continuation=tail)

        async def body_iterator():
            with request_tier_context(tier_id, model_id=route_model), conversation_turn_scope(turn_options_for_request(request)):
                yield _public_sse("meta", {"stream": True})
                parts: list[str] = [partial_text]

                async def stopped(code: str, message: str) -> str:
                    saved = await save_guard.fail(
                        COPY_INTERRUPTED, partial=strip_turn_status_footer("".join(parts)))
                    return _public_sse("error", {
                        "error": {"code": code, "message": message}, "conversation_id": cid,
                        **stopped_answer_fields(save_guard, code, parts, saved),
                    })
                try:
                    finished = False
                    async for event in stream:
                        delta = getattr(event, "delta_content", None)
                        if delta:
                            parts.append(delta)
                            yield _public_sse("delta", {"delta": delta})
                        if getattr(event, "done", False):
                            finished = True
                            break
                    if not finished:
                        yield await stopped(NO_END_MARK_CODE, "AI 응답 형식을 확인할 수 없습니다. 다시 시도해 주세요.")
                        return
                    if answer_cut_short(event) or turn_status_fields(
                            "".join(parts)).get("turn_status") == "in_progress":
                        # 길이 한도에서 멈췄거나 덜 끝났다고 적었다: 늘어난 일부 답으로 남긴다.
                        # 스스로 이어 가지 않고, 회원이 다시 이어서 받을 수 있게 한다.
                        yield _public_sse("done", {
                            "done": True,
                            **await keep_cut_answer(save_guard, "".join(parts), existing_sources),
                        })
                        return
                    answer = strip_turn_status_footer("".join(parts))
                    payload: dict[str, Any] = {"done": True}
                    try:
                        saved = await save_guard.success(
                            answer, assistant_sources=existing_sources)
                    except HistoryForbidden:
                        yield _public_sse(
                            "error",
                            {"error": {"code": "conversation_not_found", "message": "대화를 찾을 수 없습니다."}},
                        )
                        return
                    except Exception as exc:
                        saved = None
                        payload.update(answer_not_saved(request, exc, stage="continued_answer"))
                    if saved is not None:
                        payload["conversation_id"] = saved
                    from .claw_general_run_history import project_completed_chat_turn

                    await project_completed_chat_turn(
                        request, user_text=question, answer=answer, conversation_id=saved)
                    yield _public_sse("done", payload)
                except (asyncio.CancelledError, GeneratorExit) as exc:
                    await save_guard.interrupt(
                        exc, partial=strip_turn_status_footer("".join(parts)),
                    )
                    raise
                except ChatRuntimeError as exc:
                    yield await stopped(exc.code, exc.user_message)
                except Exception:
                    yield await stopped("stream_error", "스트리밍 답변을 계속하지 못했습니다. 다시 시도해 주세요.")
                finally:
                    await _close_stream(stream)

        return _api_chat_stream_response(body_iterator(), save_guard.background())


def register_chat_continue_routes(routes: list) -> None:
    from starlette.routing import Route
    routes.append(Route("/api/chat/continue", api_chat_continue, methods=["POST"]))
