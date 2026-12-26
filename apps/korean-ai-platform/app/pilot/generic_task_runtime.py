"""#9938 formal free-rank execution and content-free persistence for generic tasks.

The registry remains the sole model-order and credential authority. Each
rank is attempted once on the streaming provider path inside the whole-call
budget. Only rank numbers and operational outcomes are logged; request and
answer content never reach the ledger or the log lines.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any

from .call_ledger_store import _maybe_await, ledger_binding
from .conversation_policy import supported_depth_wires
from .generic_task import (
    GENERIC_ATTEMPT_SECONDS,
    GENERIC_BUDGET_SECONDS,
    GENERIC_FIRST_BYTE_SECONDS,
    GenericFormatFailure,
    GenericModelUnavailable,
    RankedGenericText,
    _arguments_match_schema,
)
from .generic_task_shared import (
    WireDepth, _error_fields, extract_first_json_object, free_rank_stream_kwargs,
)
from . import tool_channel
from .provider_http import ConnectionNote
from .errors import PilotError
from .generic_task import select_generic_tool

logger = logging.getLogger("korean-ai-platform.pilot.generic-task")

GENERIC_CLIENT_KEY_ENV = "PADIEM_GENERIC_TASK_CLIENT_KEY"
GENERIC_APP_ID_ENV = "PADIEM_GENERIC_TASK_APP_ID"
GENERIC_BODY_MAX_BYTES_ENV = "PADIEM_GENERIC_TASK_BODY_MAX_BYTES"
GENERIC_BODY_DEFAULT_BYTES = 65536  # tier-limit-keep: 1 bounded generic request default
GENERIC_BODY_CEILING_BYTES = 262144  # tier-limit-keep: 1 server ceiling for an app-key raised cap
GENERIC_MAX_OUTPUT_TOKENS = 8192  # tier-limit-keep: 3 bounded one-shot output, not a member grade


def generic_body_max_bytes() -> int:
    """The request byte cap: the app-key setting may raise it, never the request.

    Anything unparsable keeps the default; the configured value is clamped
    into the server range so a setting cannot open an unbounded body.
    """
    raw = os.environ.get(GENERIC_BODY_MAX_BYTES_ENV)
    try:
        value = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        value = None
    if value is None:
        return GENERIC_BODY_DEFAULT_BYTES
    return min(GENERIC_BODY_CEILING_BYTES, max(GENERIC_BODY_DEFAULT_BYTES, value))


class D1GenericTaskStore:
    """Request-scoped D1 access; injected bindings are used by local tests only."""

    def __init__(self, binding: Any | None = None):
        self._injected_binding = binding

    def _binding(self) -> Any:
        binding = self._injected_binding or ledger_binding()
        if binding is None or not callable(getattr(binding, "prepare", None)):
            raise RuntimeError("generic task shared usage storage is unavailable")
        return binding

    async def reserve(self, *, app_id: str, user_hash: str, day: str, limit: int) -> bool:
        statement = self._binding().prepare(
            "INSERT INTO generic_task_usage (app_id,user_hash,day,calls) VALUES(?,?,?,1) "
            "ON CONFLICT(app_id,user_hash,day) DO UPDATE SET calls=generic_task_usage.calls+1 "
            "WHERE generic_task_usage.calls < ? RETURNING calls"
        ).bind(app_id, user_hash, day, limit)
        row = await _maybe_await(statement.first())
        # One conditional UPSERT is the quota authority across isolates and
        # local processes; no SELECT/check-then-act window exists.
        return row is not None

    async def record(self, *, app_id: str, status: str, rank: int | None,
                     elapsed_ms: int, tier: str, request_chars: int,
                     response_chars: int) -> int | None:
        statement = self._binding().prepare(
            "INSERT INTO generic_task_calls "
            "(app_id,status,rank,elapsed_ms,tier,request_chars,response_chars) "
            "VALUES(?,?,?,?,?,?,?) RETURNING id"
        ).bind(app_id, status, rank, elapsed_ms, tier, request_chars, response_chars)
        row = await _maybe_await(statement.first())
        if isinstance(row, dict):
            value = row.get("id")
        else:
            value = getattr(row, "id", None) if row is not None else None
        return value if isinstance(value, int) and not isinstance(value, bool) else None


def _generic_reasoning_depth(reasoning_effort: Any, model_id: str,
                             platform_provider_id: str) -> WireDepth:
    """The caller's shallow effort, only on a rank whose wire can carry it."""
    if not reasoning_effort:
        return WireDepth()
    if "effort" not in supported_depth_wires(platform_provider_id, None):
        return WireDepth()
    from .reasoning_policy import reasoning_effort_for_model

    if reasoning_effort_for_model(model_id) is None:
        return WireDepth()
    return WireDepth(effort=str(reasoning_effort))


class FormalFreeGenericTaskClient:
    """Walk the registry free roster once, in order, without model identities."""

    def __init__(self, *, caller=None, transport=None,
                 first_byte_seconds: float | None = None,
                 attempt_seconds: float | None = None,
                 budget_seconds: float | None = None):
        self.caller = caller
        self.transport = transport
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []
        self.first_byte_seconds = first_byte_seconds
        self.attempt_seconds = attempt_seconds if attempt_seconds is not None else GENERIC_ATTEMPT_SECONDS
        self.budget_seconds = budget_seconds if budget_seconds is not None else GENERIC_BUDGET_SECONDS

    async def complete(self, *, system: str, messages: list[dict[str, Any]],
                       first_content_seconds: float | None = None,
                       reasoning_effort: str | None = None,
                       response_schema: Any = None, tools=None, publish=None) -> str:
        attempts: list[dict[str, Any]] = []
        self.last_rank = None
        self.last_attempts = []
        first_byte = (
            first_content_seconds
            if isinstance(first_content_seconds, (int, float))
            and not isinstance(first_content_seconds, bool)
            and first_content_seconds > 0
            else self.first_byte_seconds if self.first_byte_seconds
            else GENERIC_FIRST_BYTE_SECONDS)
        deadline = time.perf_counter() + self.budget_seconds
        work = asyncio.create_task(self._complete_within(
            system, messages, first_byte, reasoning_effort, response_schema,
            deadline, attempts, tools or [], publish))
        try:
            done, _ = await asyncio.wait({work}, timeout=self.budget_seconds)
            if work not in done:
                work.cancel()
                work.add_done_callback(_consume_task_outcome)
                raise GenericModelUnavailable()
            if work.cancelled():
                raise GenericModelUnavailable()
            return work.result()
        except asyncio.CancelledError:
            work.cancel()
            work.add_done_callback(_consume_task_outcome)
            raise
        finally:
            self.last_attempts = [dict(row) for row in attempts]

    async def _complete_within(self, system: str, messages: list[dict[str, Any]],
                               first_byte_seconds: float, reasoning_effort: str | None,
                               response_schema: Any, walk_deadline: float,
                               attempts: list[dict[str, Any]], tools, publish) -> str:
        if self.caller is not None:
            call = self.caller
        else:
            from .platform import stream_platform_chat_completions
            call = stream_platform_chat_completions
        from .router_core import resolve_manual_route
        from .tier_fallback import effective_tier_default

        primary = None
        primary_id = effective_tier_default()
        if primary_id:
            from .platform_secrets import ensure_route_secrets
            await ensure_route_secrets(primary_id, product_tier="free")
            primary = resolve_manual_route(primary_id, product_tier="free")
        candidates: list[dict[str, str]] = []
        if primary is not None:
            candidates.append({
                "model_id": primary.selected_model,
                "upstream_model": primary.selected_upstream_model,
                "provider": primary.selected_provider,
                "platform_provider_id": primary.platform_provider_id,
            })
            candidates.extend(primary.eligible_fallback)
        if not candidates:
            raise GenericModelUnavailable()
        wire_messages = [{"role": "system", "content": system}] + list(messages)
        format_failures = 0
        other_failures = 0
        published = False

        async def send(event, payload):
            nonlocal published
            if publish is not None:
                published = True
                await publish(event, payload)

        for rank, current in enumerate(candidates, start=1):
            if time.perf_counter() >= walk_deadline:
                break
            attempt_started = time.perf_counter()
            provider_id = current.get("platform_provider_id") or (
                primary.platform_provider_id if primary is not None else "")
            depth = _generic_reasoning_depth(
                reasoning_effort, str(current.get("model_id") or ""), provider_id)
            reasoning_label = depth.effort or "none"
            first_token: int | None = None
            outcome = "error"
            text = ""
            finish_reason: Any = None
            completion_tokens: Any = None
            error_type: str | None = None
            error_code: str | None = None
            http_status: int | None = None
            tool_call = None
            wire_tools = None
            connection = ConnectionNote()
            try:
                if tools:
                    try:
                        tool_channel.require_stream_tool_wire(current["model_id"], provider_id)
                    except PilotError:
                        pass  # Unsupported ranks can still produce ordinary text.
                    else:
                        wire_tools = tools
                with connection:
                    text, first_token, meta = await self._stream_rank(
                        call, current, primary, wire_messages, attempt_started,
                        walk_deadline, first_byte_seconds, depth, rank, wire_tools,
                        send if publish is not None and response_schema is None else None)
                finish_reason = meta.get("finish_reason")
                completion_tokens = meta.get("completion_tokens")
                if wire_tools:
                    tool_call = meta.get("tool_call")
                if not text.strip():
                    if tool_call is None:
                        outcome = "empty"
                        other_failures += 1
                    else:
                        outcome = "success"
                        text = ""
                elif response_schema is None:
                    outcome = "success"
                else:
                    candidate = extract_first_json_object(text)
                    parsed: Any = None
                    if candidate is not None:
                        try:
                            parsed = json.loads(candidate)
                        except (json.JSONDecodeError, TypeError):
                            parsed = None
                    if candidate is not None and parsed is not None and _arguments_match_schema(
                            response_schema, parsed):
                        outcome = "success"
                        text = candidate
                    else:
                        outcome = "schema_mismatch"
                        format_failures += 1
            except _RankTimeout as exc:
                outcome = "timeout"
                error_type = type(exc).__name__
                other_failures += 1
            except _NoDoneMarker as exc:
                outcome = "empty"
                error_type = type(exc).__name__
                other_failures += 1
            except Exception as exc:
                outcome = "error"
                error_type, error_code, _reason, http_status = _error_fields(exc)
                other_failures += 1
            elapsed_value = int((time.perf_counter() - attempt_started) * 1000)
            attempt: dict[str, Any] = {
                "rank": rank,
                "outcome": outcome,
                "first_token_ms": first_token,
                "elapsed_ms": elapsed_value,
            }
            if error_type is not None:
                attempt["error_type"] = error_type
            if error_code is not None:
                attempt["error_code"] = error_code
            if http_status is not None:
                attempt["http_status"] = http_status
            if isinstance(finish_reason, str) and finish_reason:
                attempt["finish_reason"] = finish_reason
            if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool):
                attempt["completion_tokens"] = completion_tokens
            attempts.append(attempt)
            logger.warning(
                "generic_task_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d "
                "error_type=%s error_code=%s http_status=%s finish_reason=%s "
                "completion_tokens=%s reasoning_effort=%s connection=%s",
                rank, outcome, first_token, elapsed_value,
                error_type or "none", error_code or "none",
                http_status if http_status is not None else "none",
                finish_reason if isinstance(finish_reason, str) and finish_reason else "none",
                completion_tokens
                if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool)
                else "none",
                reasoning_label, connection.value,
            )
            if outcome == "success":
                if publish is not None and not published:
                    await send("first_content", {"rank": rank, "elapsed_ms": first_token})
                    if text:
                        await send("delta", {"delta": text})
                self.last_rank = rank
                return RankedGenericText(text, rank=rank, attempts=attempts,
                                         tool_call=tool_call, tools_supported=wire_tools is not None)
            if published:
                # A later rank must not append a different answer to visible text.
                break
        if format_failures and not other_failures:
            raise GenericFormatFailure()
        raise GenericModelUnavailable()

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, walk_deadline: float,
                           first_byte_seconds: float, conversation_depth: WireDepth, rank: int,
                           tools=None, publish=None):
        """Collect one rank's streamed text with a first-content bound."""
        provider_id = current.get("platform_provider_id") or primary.platform_provider_id
        stream = call(**free_rank_stream_kwargs(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=provider_id,
            messages=messages,
            max_tokens=GENERIC_MAX_OUTPUT_TOKENS,
            transport=self.transport,
            conversation_depth=conversation_depth,
            tools=tools,
        ))
        parts: list[str] = []
        tool_calls: list[Any] = []
        text_published = False
        first_token_at: int | None = None
        saw_done = False
        finish_reason: Any = None
        completion_tokens: Any = None
        iterator = stream.__aiter__()
        attempt_deadline = attempt_started + self.attempt_seconds
        try:
            while True:
                now = time.perf_counter()
                deadline = min(attempt_deadline, walk_deadline)
                if first_token_at is None:
                    deadline = min(deadline, attempt_started + first_byte_seconds)
                wait = deadline - now
                if wait <= 0:
                    raise _RankTimeout()
                try:
                    event = await asyncio.wait_for(iterator.__anext__(), timeout=wait)
                except StopAsyncIteration:
                    break
                except (asyncio.TimeoutError, TimeoutError):
                    raise _RankTimeout() from None
                event_finish = getattr(event, "finish_reason", None)
                if isinstance(event_finish, str) and event_finish:
                    finish_reason = event_finish
                usage = getattr(event, "usage", None)
                event_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None
                if isinstance(event_tokens, int) and not isinstance(event_tokens, bool):
                    completion_tokens = event_tokens
                delta = getattr(event, "delta_content", None)
                if isinstance(delta, str) and delta:
                    if first_token_at is None and (publish is None or delta.strip()):
                        first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                    parts.append(delta)
                    if publish is not None:
                        if text_published:
                            await publish("delta", {"delta": delta})
                        elif delta.strip():
                            await publish("first_content", {"rank": rank, "elapsed_ms": first_token_at})
                            await publish("delta", {"delta": "".join(parts)})
                            text_published = True
                emitted_call = getattr(event, "tool_call", None)
                if tools and emitted_call is not None:
                    tool_calls.append(emitted_call)
                    if first_token_at is None and select_generic_tool(tool_calls, tools) is not None:
                        first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                if getattr(event, "done", False):
                    saw_done = True
                    break
        finally:
            closer = getattr(stream, "aclose", None)
            if closer is not None:
                close_task = asyncio.ensure_future(closer())
                close_left = max(0.0, walk_deadline - time.perf_counter())
                done, _ = await asyncio.wait({close_task}, timeout=close_left)
                if close_task not in done:
                    close_task.cancel()
                    close_task.add_done_callback(_consume_task_outcome)
                else:
                    try:
                        close_task.result()
                    except Exception:
                        pass
        if first_token_at is None:
            if saw_done:
                raise _NoDoneMarker()
            raise _RankTimeout()
        if not saw_done:
            raise _NoDoneMarker()
        return "".join(parts).strip(), first_token_at, {
            "finish_reason": finish_reason,
            "completion_tokens": completion_tokens,
            "tool_call": select_generic_tool(tool_calls, tools or []),
        }


def _consume_task_outcome(task: asyncio.Task) -> None:
    """Mark a cancelled preparation/cleanup task as observed without waiting."""
    if not task.cancelled():
        task.exception()


class _RankTimeout(RuntimeError):
    pass


class _NoDoneMarker(RuntimeError):
    pass
