"""#9622 POST-only lovetree_assistant SSE and one-shot JSON windows."""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route, Router

from .lovetree_assistant import (
    LOVETREE_JSON_BUDGET_SECONDS,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeRequestError,
    validate_lovetree_input,
)
from .lovetree_assistant_runtime import (
    LOVETREE_CLIENT_KEY_ENV,
    LOVETREE_JSON_MAX_OUTPUT_TOKENS,
    D1LovetreeStore,
    FormalFreeLovetreeClient,
    current_rank_attempts,
    daily_limit_setting,
    lovetree_web_search,
    reset_progress_reporter,
    set_progress_reporter,
)
from .swallowed_failure_log import log_swallowed_failure

logger = logging.getLogger("korean-ai-platform.pilot.lovetree-assistant")

LOVETREE_ASSISTANT_PATH = "/v1/tasks/lovetree_assistant"
LOVETREE_APP_ID_HEADER = "x-padiem-app-id"
LOVETREE_APP_KEY_HEADER = "x-padiem-app-key"
LOVETREE_REQUEST_BODY_MAX_BYTES = 65536  # tier-limit-keep: 1 bounded capture context
LOVETREE_HEARTBEAT_SECONDS = 12.0  # tier-limit-keep: 1 agreed 10--15 second connection keepalive
LOVETREE_TEXT_CHUNK_CHARS = 24  # tier-limit-keep: 3 small caller text chunks
_JSON_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
    "X-Content-Type-Options": "nosniff",
}


def _timing_ms(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _server_timing_header(timing: Any) -> str:
    """Server-Timing value with rank numbers only; no provider identity."""
    if not isinstance(timing, dict):
        timing = {}
    first_token = timing.get("first_token_ms")
    rank = timing.get("rank")
    parts = [f"wait;dur={_timing_ms(timing.get('wait_ms'))}"]
    if isinstance(first_token, int) and not isinstance(first_token, bool) \
            and first_token >= 0:
        parts.append(f"first-token;dur={first_token}")
    else:
        parts.append('first-token;desc="none"')
    parts.append(f"total;dur={_timing_ms(timing.get('total_ms'))}")
    if isinstance(rank, int) and not isinstance(rank, bool):
        parts.append(f'rank;desc="{rank}"')
    else:
        parts.append('rank;desc="none"')
    return ", ".join(parts)


def _timing_from_attempts(attempts: list[dict[str, Any]], answer: dict[str, Any]) -> dict[str, Any]:
    """Server-Timing snapshot from this request's rank attempts.

    ``wait_ms`` sums the ranks that failed before the successful one.
    """
    wait_total = 0
    total_elapsed = 0
    first_token_value: int | None = None
    rank: Any = None
    for row in attempts:
        elapsed = row.get("elapsed_ms")
        elapsed = elapsed if isinstance(elapsed, int) and not isinstance(elapsed, bool) \
            and elapsed >= 0 else 0
        total_elapsed += elapsed
        if row.get("outcome") == "success":
            raw_first = row.get("first_token_ms")
            if isinstance(raw_first, int) and not isinstance(raw_first, bool) \
                    and raw_first >= 0:
                first_token_value = raw_first
            rank = row.get("rank")
            break
        wait_total += elapsed
    answer_total = answer.get("elapsed_ms")
    if isinstance(answer_total, int) and not isinstance(answer_total, bool) \
            and answer_total >= 0:
        total_elapsed = answer_total
    answer_rank = answer.get("rank")
    if isinstance(answer_rank, int) and not isinstance(answer_rank, bool):
        rank = answer_rank
    return {
        "wait_ms": wait_total,
        "first_token_ms": first_token_value,
        "total_ms": total_elapsed,
        "rank": rank if isinstance(rank, int) and not isinstance(rank, bool) else None,
    }


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}},
                        status_code=status, headers=_JSON_HEADERS)


async def _secret(binding_name: str) -> str:
    from .worker_env import load_request_secret, scoped_secret

    await load_request_secret(binding_name)
    scoped = scoped_secret(binding_name)
    if scoped is not None:
        return scoped
    return os.environ.get(binding_name, "")


async def _read_json(request: Request) -> Any:
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > LOVETREE_REQUEST_BODY_MAX_BYTES:
        raise LovetreeRequestError("request too large", field="", reason="too_long")
    payload = bytearray()
    async for chunk in request.stream():
        payload.extend(chunk)
        if len(payload) > LOVETREE_REQUEST_BODY_MAX_BYTES:
            raise LovetreeRequestError("request too large", field="", reason="too_long")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise LovetreeRequestError(
            "request is not JSON", field="", reason="invalid_type") from None


def _sse(event: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {data}\n\n"


async def _stream_answer(service: LovetreeAssistantService, body: dict[str, Any]):
    """Keep the connection alive while the one shared rank walk is pending."""
    allow_progress = body.get("mode") == "ask" and "screen_context" in body
    if allow_progress:
        yield _sse("progress", {"stage": "accepted"})
    progress_queue: asyncio.Queue = asyncio.Queue()

    def report_progress(payload: dict[str, Any]) -> None:
        try:
            progress_queue.put_nowait(dict(payload))
        except Exception as exc:
            log_swallowed_failure(
                logger, event="lovetree_assistant_routes", stage="progress_queue", exc=exc)

    token = set_progress_reporter(report_progress) if allow_progress else None
    try:
        task = asyncio.create_task(service.assist(body))
    finally:
        if token is not None:
            reset_progress_reporter(token)
    getter: Any = None
    try:
        if allow_progress:
            while True:
                if not progress_queue.empty():
                    yield _sse("progress", progress_queue.get_nowait())
                    continue
                if task.done():
                    break
                if getter is None:
                    getter = asyncio.create_task(progress_queue.get())
                done, _ = await asyncio.wait(
                    {task, getter}, timeout=LOVETREE_HEARTBEAT_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    yield _sse("progress", getter.result())
                    getter = None
                elif task in done:
                    break
                else:
                    yield ": ping\n\n"
        else:
            while True:
                done, _ = await asyncio.wait({task}, timeout=LOVETREE_HEARTBEAT_SECONDS)
                if task in done:
                    break
                yield ": ping\n\n"
        answer = await task
    finally:
        if getter is not None and not getter.done():
            getter.cancel()
            try:
                await getter
            except BaseException:
                pass
        if not task.done():
            task.cancel()
    if allow_progress:
        while not progress_queue.empty():
            yield _sse("progress", progress_queue.get_nowait())
        if answer.get("tool_call"):
            yield _sse("progress", {"stage": "tool_selected"})
    for offset in range(0, len(answer["text"]), LOVETREE_TEXT_CHUNK_CHARS):
        yield _sse("delta", {"delta": answer["text"][offset:offset + LOVETREE_TEXT_CHUNK_CHARS]})
    complete = {
        "status": answer["status"],
        "rank": answer["rank"],
        "elapsed_ms": answer["elapsed_ms"],
        "proposals": answer["proposals"],
    }
    if body.get("mode") == "ask":
        complete["next_action"] = answer.get("next_action")
        if "end_reason" in answer:
            complete["end_reason"] = answer["end_reason"]
        if "timeout_kind" in answer:
            complete["timeout_kind"] = answer["timeout_kind"]
        if "tool_call" in answer:
            complete["tool_call"] = answer["tool_call"]
            complete["tools_supported"] = answer["tools_supported"]
        if "profile_version" in answer:
            complete["profile_version"] = answer["profile_version"]
    yield _sse("complete", complete)


def _service(request: Request) -> LovetreeAssistantService:
    service = getattr(request.app.state, "lovetree_assistant_service", None)
    if service is None:
        model_client = FormalFreeLovetreeClient()
        json_client = FormalFreeLovetreeClient(
            lane="json",
            budget_seconds=LOVETREE_JSON_BUDGET_SECONDS,
            max_output_tokens=LOVETREE_JSON_MAX_OUTPUT_TOKENS,
        )
        # The existing request-scoped D1 binding is shared across isolates.
        # Missing storage fails closed inside reserve without provider spend.
        ledger = D1LovetreeStore()
        service = LovetreeAssistantService(
            LovetreeAssistantModel(
                model_client.complete,
                rank_source=model_client,
                json_complete=json_client.complete,
                json_rank_source=json_client,
                find_search=lovetree_web_search(),
            ),
            ledger,
            daily_limit=daily_limit_setting(),
        )
        request.app.state.lovetree_assistant_service = service
    return service


async def lovetree_assistant(request: Request):
    started_at = time.perf_counter()
    secret = await _secret(LOVETREE_CLIENT_KEY_ENV)
    if not secret:
        return _error("lovetree_client_key_unconfigured", "러브트리 대화 창구를 사용할 수 없습니다.", 503)
    app_id = request.headers.get(LOVETREE_APP_ID_HEADER, "")
    presented = request.headers.get(LOVETREE_APP_KEY_HEADER, "")
    if app_id != "lovetree" or not hmac.compare_digest(presented, secret):
        return _error("lovetree_app_unauthorized", "앱 인증이 필요합니다.", 401)
    parsed_body: Any = None
    try:
        parsed_body = await _read_json(request)
        body = validate_lovetree_input(parsed_body)
    except LovetreeRequestError as exc:
        if isinstance(parsed_body, dict) and parsed_body.get("mode") in {
                "tree_tidy", "tree_review", "ask"}:
            # Field name and fixed reason code only; submitted values stay out.
            field = exc.field or ""
            if parsed_body.get("mode") == "ask" and exc.reason in {"unknown_field", "private_field"}:
                field = "redacted"
            logger.warning(
                "lovetree_assistant_request_rejected mode=%s field=%s reason=%s",
                parsed_body.get("mode"), field, exc.reason or "")
        if isinstance(parsed_body, dict) and parsed_body.get("mode") == "find":
            return JSONResponse(
                {"ok": False, "error": "find_invalid_request"},
                status_code=400, headers=_JSON_HEADERS,
            )
        if exc.field is not None:
            return JSONResponse(
                {"error": {
                    "code": "lovetree_request_invalid",
                    "message": "입력 형식이 올바르지 않습니다.",
                    "details": [{"field": exc.field, "reason": exc.reason or "invalid_value"}],
                }},
                status_code=400, headers=_JSON_HEADERS,
            )
        return _error("lovetree_request_invalid", "입력 형식이 올바르지 않습니다.", 400)
    service = _service(request)
    if body["mode"] not in {"capture", "ask"}:
        # #9723/#9736/#2521: tree_tidy, tree_review, intro and import_sort
        # are one-shot JSON lanes, never streams, with or without the
        # capture format parameter.
        # Lovetree #2538: ask streams on the same SSE shape as capture.
        answer = await service.assist(body)
        timing = _timing_from_attempts(current_rank_attempts(), answer)
        headers = {**_JSON_HEADERS, "Server-Timing": _server_timing_header(timing)}
        return JSONResponse(answer, headers=headers)
    if request.query_params.get("format") == "json":
        answer = await service.assist(body)
        timing = _timing_from_attempts(current_rank_attempts(), answer)
        headers = {**_JSON_HEADERS, "Server-Timing": _server_timing_header(timing)}
        return JSONResponse(answer, headers=headers)
    wait_at_start = int((time.perf_counter() - started_at) * 1000)
    sse_headers = {
        **_SSE_HEADERS,
        # Only the wait-up-to-stream-start entry can be known before the
        # rank walk finishes, so streams cannot carry the final values yet.
        "Server-Timing": f"wait;dur={max(0, wait_at_start)}",
    }
    return StreamingResponse(
        _stream_answer(service, body),
        media_type="text/event-stream",
        headers=sse_headers,
    )


router = Router([Route(LOVETREE_ASSISTANT_PATH, lovetree_assistant, methods=["POST"])])
