"""#9586 scout_draft wiring: a dedicated app cache/ledger over the formal B14 path.

The registry's free-grade order is the scout route order: the primary model
is tried first, then each fallback in declared order, each once. Provider
credentials resolve through the registry bindings on the formal platform
path, never through scout-only settings. The ledger shares neither the
Chat/Claw call aggregate nor a member-grade quota, and records only the
answering rank number — never a model identity.

Each rank is called on the streaming path: a rank whose first token does
not arrive within the first-byte bound advances at once, an empty or
JSON-unreadable reply advances once, and the whole walk stays inside the
overall budget (default 40 s; the caller waits and shows progress).
Per-attempt rank/outcome/first-token/elapsed rows go to the ledger and
one warning line per attempt goes to the B14 log; names never appear.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import sqlite3
import threading
import time
from typing import Any

from .conversation_policy import WireDepth
from .scout_draft import (
    SCOUT_ATTEMPT_SECONDS,
    SCOUT_FIRST_BYTE_SECONDS,
    ScoutModelUnavailable,
    extract_first_json_object,
    model_response_text,
)

logger = logging.getLogger("korean-ai-platform.pilot.scout")

SCOUT_CLIENT_KEY_ENV = "PADIEM_LOVETREE_SCOUT_CLIENT_KEY"
SCOUT_STORE_PATH_ENV = "PADIEM_LOVETREE_SCOUT_STORE_PATH"
SCOUT_FIRST_BYTE_ENV = "PADIEM_LOVETREE_SCOUT_FIRST_BYTE_SECONDS"
SCOUT_ATTEMPT_ENV = "PADIEM_LOVETREE_SCOUT_ATTEMPT_SECONDS"
SCOUT_BUDGET_ENV = "PADIEM_LOVETREE_SCOUT_BUDGET_SECONDS"
SCOUT_MAX_OUTPUT_TOKENS = 1500  # tier-limit-keep: 3 bounded draft response sized so the draft JSON is not cut off even when a fieldless reply reasons by default, not a member grade
DEFAULT_SCOUT_BUDGET_SECONDS = 40.0  # tier-limit-keep: 3 caller wait budget with progress shown

# Providers whose chat-completions gateway is documented to accept
# response_format {"type": "json_object"} for the routed models: the
# gateway docs describe the field and each provider's model catalog lists
# response_format among the routed model's supported parameters. Every
# other provider keeps the prompt-only JSON instruction, so the field
# never reaches a wire that has not accepted it.
SCOUT_JSON_MODE_PROVIDER_IDS = frozenset({"tokenrouter", "openrouter", "kilo"})
SCOUT_RESPONSE_FORMAT_JSON_OBJECT = {"type": "json_object"}

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")


def _safe_token(value: Any) -> str | None:
    if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value):
        return value
    return None


def _safe_attr(target: Any, name: str) -> Any:
    try:
        return getattr(target, name, None)
    except Exception:
        return None


def _error_fields(exc: BaseException) -> tuple[str, str | None, str | None, int | None]:
    """(type name, error code, error reason, HTTP status) for one log line.

    Only structured, allowlisted fields are read — never the exception
    message, which can carry a response body or credential material.
    """
    error_type = type(exc).__name__
    if not _SAFE_TOKEN.fullmatch(error_type):
        error_type = "Error"
    error_code = None
    for attr in ("code", "error_code"):
        error_code = _safe_token(_safe_attr(exc, attr))
        if error_code is not None:
            break
    error_reason = None
    for attr in ("reason", "timeout_reason"):
        error_reason = _safe_token(_safe_attr(exc, attr))
        if error_reason is not None:
            break
    http_status = None
    for attr in ("upstream_status", "status_code", "status"):
        status = _safe_attr(exc, attr)
        if isinstance(status, int) and not isinstance(status, bool) \
                and 100 <= status <= 599:
            http_status = status
            break
    if http_status is None:
        response = _safe_attr(exc, "response")
        status = _safe_attr(response, "status_code") if response is not None else None
        if isinstance(status, int) and not isinstance(status, bool) \
                and 100 <= status <= 599:
            http_status = status
    return error_type, error_code, error_reason, http_status


def _valid_count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) \
        and value >= 0 else None


def _bad_json_shape(text: str, candidate: str | None,
                    finish_reason: Any, completion_tokens: Any,
                    reasoning_tokens: Any = None) -> dict[str, Any]:
    """Shape-only summary of an unreadable reply; never any of its content."""
    first = next((ch for ch in text if not ch.isspace()), "")
    safe_finish = _safe_token(finish_reason)
    if safe_finish is None:
        safe_finish = "none" if finish_reason is None else "other"
    tokens = _valid_count(completion_tokens)
    return {
        "chars": len(text),
        "starts_with_brace": first == "{",
        "has_code_fence": "```" in text,
        "has_balanced_object": candidate is not None,
        "finish_reason": safe_finish,
        "completion_tokens": tokens,
        "reasoning_tokens": _valid_count(reasoning_tokens),
        "truncated": safe_finish == "length"
            or (tokens is not None and tokens >= SCOUT_MAX_OUTPUT_TOKENS),
    }


def _scout_response_format(platform_provider_id: Any) -> dict[str, str] | None:
    """The json_object field for documented providers, else prompt-only."""
    if isinstance(platform_provider_id, str) and \
            platform_provider_id.strip().lower() in SCOUT_JSON_MODE_PROVIDER_IDS:
        return dict(SCOUT_RESPONSE_FORMAT_JSON_OBJECT)
    return None


def free_rank_stream_kwargs(*, model_id: str, upstream_model: str, provider: str,
                            platform_provider_id: str, messages: list[dict[str, Any]],
                            max_tokens: int, transport: Any = None) -> dict[str, Any]:
    """Streaming-call arguments shared by the free-rank JSON lanes.

    Both lanes ask for a short bounded JSON reply and never ask for deep
    reasoning on this path. The effort value "none" was rejected with
    HTTP 400 by several free ranks in production (#9586 second
    correction), and no smaller effort value is verified for those
    endpoints, so no reasoning field is sent at all: an empty depth
    suppresses the registry default on the platform lane while putting
    nothing on the wire. A fieldless reply may still reason by the
    provider default; the caller's raised output bound keeps its JSON
    intact. Documented JSON-mode providers also get response_format;
    every other provider keeps the prompt-only JSON instruction.
    """
    kwargs: dict[str, Any] = {
        "model_id": model_id,
        "upstream_model": upstream_model,
        "provider": provider,
        "platform_provider_id": platform_provider_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "conversation_depth": WireDepth(),
    }
    response_format = _scout_response_format(platform_provider_id)
    if response_format is not None:
        kwargs["response_format"] = response_format
    if transport is not None:
        kwargs["transport"] = transport
    return kwargs


def _setting_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


class SqliteScoutStore:
    """Small dedicated store: the reuse table and the independent call ledger."""

    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._sql_lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_scout_cache ("
                "video_id TEXT NOT NULL, tag_catalog_version TEXT NOT NULL, locale TEXT NOT NULL, "
                "draft_json TEXT NOT NULL, PRIMARY KEY (video_id, tag_catalog_version, locale))"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_scout_calls ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, "
                "task TEXT NOT NULL, outcome TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, "
                "rank INTEGER, "
                "attempt_rank INTEGER, attempt_outcome TEXT, "
                "first_token_ms INTEGER, attempt_elapsed_ms INTEGER, "
                "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            cols = {row[1] for row in self.conn.execute("PRAGMA table_info(lovetree_scout_calls)")}
            for name, decl in (
                ("attempt_rank", "INTEGER"),
                ("attempt_outcome", "TEXT"),
                ("first_token_ms", "INTEGER"),
                ("attempt_elapsed_ms", "INTEGER"),
            ):
                if name not in cols:
                    self.conn.execute(f"ALTER TABLE lovetree_scout_calls ADD COLUMN {name} {decl}")

    async def get(self, key):
        with self._sql_lock:
            row = self.conn.execute(
                "SELECT draft_json FROM lovetree_scout_cache "
                "WHERE video_id=? AND tag_catalog_version=? AND locale=?", key
            ).fetchone()
        return json.loads(row["draft_json"]) if row else None

    async def put(self, key, draft):
        with self._sql_lock:
            self.conn.execute(
                "INSERT INTO lovetree_scout_cache "
                "(video_id,tag_catalog_version,locale,draft_json) VALUES(?,?,?,?) "
                "ON CONFLICT(video_id,tag_catalog_version,locale) DO UPDATE SET "
                "draft_json=excluded.draft_json",
                (*key, json.dumps(draft, ensure_ascii=False, separators=(",", ":"))),
            )
            self.conn.commit()

    async def record(self, *, outcome: str, elapsed_ms: int, rank: int | None = None,
                     attempts: list[dict[str, Any]] | None = None):
        with self._sql_lock:
            if attempts:
                for attempt in attempts:
                    self.conn.execute(
                        "INSERT INTO lovetree_scout_calls "
                        "(app_id,task,outcome,elapsed_ms,rank,attempt_rank,attempt_outcome,"
                        "first_token_ms,attempt_elapsed_ms) "
                        "VALUES('lovetree','scout_draft',?,?,?,?,?,?,?)",
                        (
                            outcome, elapsed_ms, rank,
                            attempt.get("rank"), attempt.get("outcome"),
                            attempt.get("first_token_ms"), attempt.get("elapsed_ms"),
                        ),
                    )
            else:
                self.conn.execute(
                    "INSERT INTO lovetree_scout_calls (app_id,task,outcome,elapsed_ms,rank) "
                    "VALUES('lovetree','scout_draft',?,?,?)", (outcome, elapsed_ms, rank)
                )
            self.conn.commit()

    def close(self):
        with self._sql_lock:
            self.conn.close()


def _scout_shape_ok(parsed: Any) -> bool:
    """Minimal draft shape check shared with the validator's allowlist."""
    if not isinstance(parsed, dict):
        return False
    if not isinstance(parsed.get("title"), str) or not parsed.get("title", "").strip():
        return False
    if not isinstance(parsed.get("tags"), list):
        return False
    if not isinstance(parsed.get("new_tag_suggestions"), list):
        return False
    if not isinstance(parsed.get("emotions"), list):
        return False
    return True


class FormalFreeScoutClient:
    """Walk the registry free roster through the formal streaming path.

    Each candidate resolves with ``resolve_manual_route`` (credential check
    included) and streams with ``stream_platform_chat_completions``. A rank
    whose first token misses the first-byte bound, an empty reply, a reply
    without a done marker, or a non-JSON reply advances to the next rank at
    once; the whole walk stays inside the overall budget. Rank numbers and
    outcomes only — never a model or provider identity — are recorded.
    """

    def __init__(self, *, caller=None, transport=None,
                 first_byte_seconds: float | None = None,
                 attempt_seconds: float | None = None,
                 budget_seconds: float | None = None):
        self.caller = caller
        self.transport = transport
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []
        self.first_byte_seconds = (
            first_byte_seconds if first_byte_seconds is not None
            else _setting_seconds(SCOUT_FIRST_BYTE_ENV, SCOUT_FIRST_BYTE_SECONDS)
        )
        self.attempt_seconds = (
            attempt_seconds if attempt_seconds is not None
            else _setting_seconds(SCOUT_ATTEMPT_ENV, SCOUT_ATTEMPT_SECONDS)
        )
        self.budget_seconds = (
            budget_seconds if budget_seconds is not None
            else _setting_seconds(SCOUT_BUDGET_ENV, DEFAULT_SCOUT_BUDGET_SECONDS)
        )

    @staticmethod
    def _log_route_failure(outcome: str, exc: BaseException, walk_started: float) -> None:
        error_type, error_code, error_reason, http_status = _error_fields(exc)
        logger.warning(
            "scout_route_failed outcome=%s error_type=%s error_code=%s "
            "error_reason=%s http_status=%s elapsed_ms=%d",
            outcome, error_type, error_code or "none", error_reason or "none",
            http_status if http_status is not None else "none",
            int((time.perf_counter() - walk_started) * 1000),
        )

    async def complete(self, *, system: str, user: str) -> str:
        self.last_rank = None
        self.last_attempts = []
        walk_started = time.perf_counter()
        if self.caller is not None:
            call = self.caller
        else:
            from .platform import stream_platform_chat_completions
            call = stream_platform_chat_completions
        from .router_core import resolve_manual_route

        primary = None
        try:
            from .tier_fallback import effective_tier_default
            primary_id = effective_tier_default()
            if primary_id:
                # The router's credential guard is synchronous: the free
                # candidates' secrets must be loaded into the request scope
                # first, exactly as the gateway does before routing. Without
                # this the primary resolves as credential-missing even when
                # the binding is configured on the host.
                from .platform_secrets import ensure_route_secrets
                await ensure_route_secrets(primary_id, product_tier="free")
                primary = resolve_manual_route(primary_id, product_tier="free")
        except asyncio.CancelledError as exc:
            self._log_route_failure("cancelled", exc, walk_started)
            raise
        except Exception as exc:
            self._log_route_failure("error", exc, walk_started)
            raise ScoutModelUnavailable() from None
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
            logger.warning(
                "scout_route_failed outcome=no_candidate error_type=none "
                "error_code=none error_reason=none http_status=none elapsed_ms=%d",
                int((time.perf_counter() - walk_started) * 1000),
            )
            raise ScoutModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        for rank, current in enumerate(candidates, start=1):
            remaining_budget = self.budget_seconds - (time.perf_counter() - walk_started)
            if remaining_budget <= 0:
                break
            attempt_started = time.perf_counter()
            first_token: int | None = None
            outcome = "error"
            text = ""
            candidate: str | None = None
            finish_reason: Any = None
            completion_tokens: Any = None
            reasoning_tokens: Any = None
            error_type: str | None = None
            error_code: str | None = None
            error_reason: str | None = None
            http_status: int | None = None
            propagate = False
            try:
                text, first_token, meta = await self._stream_rank(
                    call, current, primary, messages, attempt_started, remaining_budget,
                )
                finish_reason = meta.get("finish_reason")
                completion_tokens = meta.get("completion_tokens")
                reasoning_tokens = meta.get("reasoning_tokens")
                candidate = extract_first_json_object(text)
                if candidate is None:
                    outcome = "bad_json" if text.strip() else "empty"
                else:
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, TypeError):
                        outcome = "bad_json"
                    else:
                        if _scout_shape_ok(parsed):
                            outcome = "success"
                            text = candidate
                        else:
                            outcome = "bad_json"
            except _FirstByteTimeout as exc:
                outcome = "timeout"
                error_type = type(exc).__name__
            except _NoDoneMarker as exc:
                outcome = "empty"
                error_type = type(exc).__name__
            except asyncio.CancelledError as exc:
                outcome = "error"
                error_type, error_code, error_reason, http_status = _error_fields(exc)
                propagate = True
            except Exception as exc:
                outcome = "error"
                error_type, error_code, error_reason, http_status = _error_fields(exc)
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
            if error_reason is not None:
                attempt["error_reason"] = error_reason
            if http_status is not None:
                attempt["http_status"] = http_status
            shape: dict[str, Any] | None = None
            if outcome == "bad_json":
                shape = _bad_json_shape(
                    text, candidate, finish_reason, completion_tokens, reasoning_tokens,
                )
                attempt.update(shape)
            self.last_attempts.append(attempt)
            logger.warning(
                "scout_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d "
                "error_type=%s error_code=%s error_reason=%s http_status=%s",
                rank, outcome, first_token, elapsed_value,
                error_type or "none", error_code or "none", error_reason or "none",
                http_status if http_status is not None else "none",
            )
            if shape is not None:
                logger.warning(
                    "scout_bad_json_shape rank=%d chars=%d starts_with_brace=%s "
                    "has_code_fence=%s has_balanced_object=%s finish_reason=%s "
                    "completion_tokens=%s reasoning_tokens=%s truncated=%s",
                    rank, shape["chars"], shape["starts_with_brace"],
                    shape["has_code_fence"], shape["has_balanced_object"],
                    shape["finish_reason"],
                    shape["completion_tokens"]
                    if shape["completion_tokens"] is not None else "none",
                    shape["reasoning_tokens"]
                    if shape["reasoning_tokens"] is not None else "none",
                    shape["truncated"],
                )
            if propagate:
                raise asyncio.CancelledError()
            if outcome == "success":
                self.last_rank = rank
                return text
            # Empty, missing-done and non-JSON replies advance exactly once
            # to the next rank (the loop continues); errors and timeouts
            # advance the same way. No rank is ever retried.
            continue
        logger.warning(
            "scout_route_failed outcome=unavailable attempts=%d elapsed_ms=%d",
            len(self.last_attempts),
            int((time.perf_counter() - walk_started) * 1000),
        )
        raise ScoutModelUnavailable()

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, remaining_budget: float):
        """Collect one rank's streamed text with a first-token bound.

        Returns ``(text, first_token_ms, meta)`` where meta carries the
        last finish_reason, completion_tokens and reasoning_tokens seen
        (shape evidence only). Raises ``_FirstByteTimeout`` when no content arrives inside
        the bound, ``_NoDoneMarker`` when the stream ends without a done
        event, and lets provider errors propagate as ``error`` at the
        caller. The stream is closed on every exit path.
        """
        provider_id = current.get("platform_provider_id") or (
            primary.platform_provider_id if primary is not None else ""
        )
        # A scout draft is a short bounded JSON reply: never ask for deep
        # reasoning on this path (see free_rank_stream_kwargs). The chat
        # depth behaviour itself is unchanged.
        call_kwargs = free_rank_stream_kwargs(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=provider_id,
            messages=messages,
            max_tokens=SCOUT_MAX_OUTPUT_TOKENS,
            transport=self.transport,
        )
        stream = call(**call_kwargs)
        parts: list[str] = []
        first_token_at: int | None = None
        saw_done = False
        finish_reason: Any = None
        completion_tokens: Any = None
        reasoning_tokens: Any = None
        iterator = stream.__aiter__()
        try:
            while True:
                attempt_left = self.attempt_seconds - (time.perf_counter() - attempt_started)
                if attempt_left <= 0:
                    raise _FirstByteTimeout()
                if first_token_at is None:
                    wait = min(self.first_byte_seconds, remaining_budget, attempt_left)
                    try:
                        event = await asyncio.wait_for(iterator.__anext__(), timeout=wait)
                    except StopAsyncIteration:
                        break
                    except (asyncio.TimeoutError, TimeoutError):
                        raise _FirstByteTimeout() from None
                else:
                    try:
                        event = await asyncio.wait_for(
                            iterator.__anext__(), timeout=min(attempt_left, remaining_budget),
                        )
                    except StopAsyncIteration:
                        break
                    except (asyncio.TimeoutError, TimeoutError):
                        raise _FirstByteTimeout() from None
                event_finish = getattr(event, "finish_reason", None)
                if isinstance(event_finish, str) and event_finish:
                    finish_reason = event_finish
                usage = getattr(event, "usage", None)
                event_tokens = getattr(usage, "completion_tokens", None) if usage is not None else None
                if isinstance(event_tokens, int) and not isinstance(event_tokens, bool):
                    completion_tokens = event_tokens
                event_reasoning = getattr(usage, "reasoning_tokens", None) if usage is not None else None
                if isinstance(event_reasoning, int) and not isinstance(event_reasoning, bool):
                    reasoning_tokens = event_reasoning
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
                try:
                    await closer()
                except Exception:
                    pass
        if first_token_at is None:
            # A done marker with no content is an empty reply, not a
            # first-byte timeout: the provider answered, just with nothing.
            if saw_done:
                raise _NoDoneMarker()
            raise _FirstByteTimeout()
        if not saw_done:
            raise _NoDoneMarker()
        return "".join(parts).strip(), first_token_at, {
            "finish_reason": finish_reason,
            "completion_tokens": completion_tokens,
            "reasoning_tokens": reasoning_tokens,
        }


class _FirstByteTimeout(RuntimeError):
    pass


class _NoDoneMarker(RuntimeError):
    pass
