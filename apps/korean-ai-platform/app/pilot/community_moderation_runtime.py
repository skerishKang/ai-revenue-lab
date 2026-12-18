"""#2351 formal free-rank execution and content-free persistence for moderation.

The registry remains the sole model-order and credential authority. Each rank
is attempted once on the streaming provider path. Only rank numbers and
operational outcomes are logged; post content never leaves the request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from .call_ledger_store import _maybe_await, ledger_binding
from .generic_task_shared import (
    _error_fields,
    extract_first_json_object,
    free_rank_stream_kwargs,
)
from .scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from .community_moderation import (
    MODERATION_ATTEMPT_SECONDS,
    MODERATION_BUDGET_SECONDS,
    MODERATION_FIRST_BYTE_SECONDS,
    ModerationModelUnavailable,
    RankedModerationText,
    parse_model_decision,
)

logger = logging.getLogger("korean-ai-platform.pilot.community-moderation")

MODERATION_CLIENT_KEY_ENV = SCOUT_CLIENT_KEY_ENV
MODERATION_MAX_OUTPUT_TOKENS = 1500  # tier-limit-keep: 3 bounded verdict JSON sized so a reasoning reply is not cut off, not a member grade


class D1ModerationStore:
    """Request-scoped D1 access; injected bindings are used by local tests only.

    The production binding is resolved for each operation so one Worker request
    can never leak its D1 handle into another. Committed migrations, not request
    handlers, own both table definitions.
    """

    def __init__(self, binding: Any | None = None):
        self._injected_binding = binding

    def _binding(self) -> Any:
        binding = self._injected_binding or ledger_binding()
        if binding is None or not callable(getattr(binding, "prepare", None)):
            raise RuntimeError("community moderation shared usage storage is unavailable")
        return binding

    async def reserve(self, *, app_id: str, day: str, limit: int) -> bool:
        statement = self._binding().prepare(
            "INSERT INTO moderation_usage (app_id,day,calls) VALUES(?,?,1) "
            "ON CONFLICT(app_id,day) DO UPDATE SET calls=moderation_usage.calls+1 "
            "WHERE moderation_usage.calls < ? RETURNING calls"
        ).bind(app_id, day, limit)
        row = await _maybe_await(statement.first())
        # One conditional UPSERT is the quota authority across isolates and
        # local processes; no SELECT/check-then-act window exists.
        return row is not None

    async def record(self, *, target_type: str, verdict: str | None,
                     category: str | None, confidence: float | None,
                     status: str, rank: int | None, elapsed_ms: int,
                     input_chars: int):
        statement = self._binding().prepare(
            "INSERT INTO moderation_calls "
            "(app_id,target_type,verdict,category,confidence,status,rank,elapsed_ms,input_chars) "
            "VALUES('lovetree',?,?,?,?,?,?,?,?)"
        ).bind(target_type, verdict, category, confidence, status, rank,
               elapsed_ms, input_chars)
        await _maybe_await(statement.run())


def _moderation_shape_ok(parsed: Any) -> bool:
    return parse_model_decision(parsed) is not None


class FormalFreeModerationClient:
    """Walk the registry free roster once, in order, without model identities."""

    def __init__(self, *, caller=None, transport=None,
                 first_byte_seconds: float | None = None,
                 attempt_seconds: float | None = None,
                 budget_seconds: float | None = None):
        self.caller = caller
        self.transport = transport
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []
        self.first_byte_seconds = (
            first_byte_seconds if first_byte_seconds is not None else MODERATION_FIRST_BYTE_SECONDS
        )
        self.attempt_seconds = attempt_seconds if attempt_seconds is not None else MODERATION_ATTEMPT_SECONDS
        self.budget_seconds = budget_seconds if budget_seconds is not None else MODERATION_BUDGET_SECONDS

    async def complete(self, *, system: str, user: str) -> str:
        attempts: list[dict[str, Any]] = []
        self.last_rank = None
        self.last_attempts = []
        deadline = time.perf_counter() + self.budget_seconds
        work = asyncio.create_task(self._complete_within(system, user, deadline, attempts))
        try:
            # Unlike wait_for, asyncio.wait returns at the hard boundary even if
            # third-party preparation/cleanup mishandles cancellation. cleanup
            # itself is also bounded below, so normal completion is prompt.
            done, _ = await asyncio.wait({work}, timeout=self.budget_seconds)
            if work not in done:
                work.cancel()
                work.add_done_callback(_consume_task_outcome)
                raise ModerationModelUnavailable()
            return work.result()
        finally:
            # Only whole request-local snapshots leave this method. Concurrent
            # calls never append into one another's attempt list.
            self.last_attempts = [dict(row) for row in attempts]

    async def _complete_within(self, system: str, user: str, walk_deadline: float,
                               attempts: list[dict[str, Any]]) -> str:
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
            raise ModerationModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        for rank, current in enumerate(candidates, start=1):
            if time.perf_counter() >= walk_deadline:
                break
            attempt_started = time.perf_counter()
            first_token: int | None = None
            outcome = "error"
            text = ""
            finish_reason: Any = None
            completion_tokens: Any = None
            error_type: str | None = None
            error_code: str | None = None
            http_status: int | None = None
            try:
                text, first_token, meta = await self._stream_rank(
                    call, current, primary, messages, attempt_started, walk_deadline,
                )
                finish_reason = meta.get("finish_reason")
                completion_tokens = meta.get("completion_tokens")
                candidate = extract_first_json_object(text)
                if candidate is None:
                    outcome = "bad_json" if text.strip() else "empty"
                else:
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, TypeError):
                        outcome = "bad_json"
                    else:
                        if _moderation_shape_ok(parsed):
                            outcome = "success"
                            text = candidate
                        else:
                            outcome = "bad_json"
            except _RankTimeout as exc:
                outcome = "timeout"
                error_type = type(exc).__name__
            except _NoDoneMarker as exc:
                outcome = "empty"
                error_type = type(exc).__name__
            except Exception as exc:
                outcome = "error"
                error_type, error_code, _reason, http_status = _error_fields(exc)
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
                "community_moderation_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d "
                "error_type=%s error_code=%s http_status=%s finish_reason=%s completion_tokens=%s",
                rank, outcome, first_token, elapsed_value,
                error_type or "none", error_code or "none",
                http_status if http_status is not None else "none",
                finish_reason if isinstance(finish_reason, str) and finish_reason else "none",
                completion_tokens
                if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool)
                else "none",
            )
            if outcome == "success":
                self.last_rank = rank
                return RankedModerationText(text, rank=rank, attempts=attempts)
        raise ModerationModelUnavailable()

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, walk_deadline: float):
        """Collect one rank's streamed text with a first-token bound.

        Returns ``(text, first_token_ms, meta)`` where meta carries the
        last finish_reason and completion_tokens seen (shape evidence
        only). Raises ``_RankTimeout`` when no content arrives inside
        the bound, ``_NoDoneMarker`` when the stream ends without a done
        event, and lets provider errors propagate as ``error`` at the
        caller. The stream is closed on every exit path.
        """
        provider_id = current.get("platform_provider_id") or primary.platform_provider_id
        stream = call(**free_rank_stream_kwargs(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=provider_id,
            messages=messages,
            max_tokens=MODERATION_MAX_OUTPUT_TOKENS,
            transport=self.transport,
        ))
        parts: list[str] = []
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
                    deadline = min(deadline, attempt_started + self.first_byte_seconds)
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
                    if first_token_at is None:
                        first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                    parts.append(delta)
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
            # A done marker with no content is an empty provider answer.
            if saw_done:
                raise _NoDoneMarker()
            raise _RankTimeout()
        if not saw_done:
            raise _NoDoneMarker()
        return "".join(parts).strip(), first_token_at, {
            "finish_reason": finish_reason,
            "completion_tokens": completion_tokens,
        }


def _consume_task_outcome(task: asyncio.Task) -> None:
    """Mark a cancelled preparation/cleanup task as observed without waiting."""
    if not task.cancelled():
        task.exception()


class _RankTimeout(RuntimeError):
    pass


class _NoDoneMarker(RuntimeError):
    pass
