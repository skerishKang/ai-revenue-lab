"""#9622 formal free-rank execution and content-free persistence for lovetree.

The registry remains the sole model-order and credential authority. Each rank
is attempted once on the streaming provider path with the scout's agreed time
bounds. Only rank numbers and operational outcomes are logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sqlite3
import threading
import time
from typing import Any

from .lovetree_assistant import (
    LOVETREE_ATTEMPT_SECONDS,
    LOVETREE_BUDGET_SECONDS,
    LOVETREE_DAILY_LIMIT_DEFAULT,
    LOVETREE_FIRST_BYTE_SECONDS,
    LovetreeModelUnavailable,
    extract_first_json_object,
)

logger = logging.getLogger("korean-ai-platform.pilot.lovetree-assistant")

LOVETREE_CLIENT_KEY_ENV = "PADIEM_LOVETREE_ASSISTANT_CLIENT_KEY"
LOVETREE_STORE_PATH_ENV = "PADIEM_LOVETREE_ASSISTANT_STORE_PATH"
LOVETREE_DAILY_LIMIT_ENV = "PADIEM_LOVETREE_ASSISTANT_DAILY_LIMIT"
LOVETREE_MAX_OUTPUT_TOKENS = 700  # tier-limit-keep: 3 short prose plus optional field proposals


def _setting_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


def daily_limit_setting() -> int:
    raw = os.environ.get(LOVETREE_DAILY_LIMIT_ENV)
    if raw is None or not str(raw).strip():
        return LOVETREE_DAILY_LIMIT_DEFAULT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return LOVETREE_DAILY_LIMIT_DEFAULT
    return value if value > 0 else LOVETREE_DAILY_LIMIT_DEFAULT


class SqliteLovetreeStore:
    """Dedicated usage and call tables; neither table stores conversation text."""

    def __init__(self, path: str):
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._sql_lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_assistant_calls ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, app_id TEXT NOT NULL, "
                "task TEXT NOT NULL, elapsed_ms INTEGER NOT NULL, rank INTEGER, "
                "status TEXT NOT NULL, char_count INTEGER NOT NULL, "
                "recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS lovetree_assistant_usage ("
                "user_hash TEXT NOT NULL, day TEXT NOT NULL, calls INTEGER NOT NULL, "
                "PRIMARY KEY (user_hash, day))"
            )

    async def reserve(self, *, user_hash: str, day: str, limit: int) -> bool:
        with self._sql_lock, self.conn:
            row = self.conn.execute(
                "SELECT calls FROM lovetree_assistant_usage WHERE user_hash=? AND day=?",
                (user_hash, day),
            ).fetchone()
            used = int(row["calls"]) if row else 0
            if used >= limit:
                return False
            self.conn.execute(
                "INSERT INTO lovetree_assistant_usage (user_hash,day,calls) VALUES(?,?,1) "
                "ON CONFLICT(user_hash,day) DO UPDATE SET calls=calls+1",
                (user_hash, day),
            )
            return True

    async def record(self, *, status: str, elapsed_ms: int, rank: int | None,
                     char_count: int):
        with self._sql_lock, self.conn:
            self.conn.execute(
                "INSERT INTO lovetree_assistant_calls "
                "(app_id,task,elapsed_ms,rank,status,char_count) "
                "VALUES('lovetree','lovetree_assistant',?,?,?,?)",
                (elapsed_ms, rank, status, char_count),
            )

    def close(self):
        with self._sql_lock:
            self.conn.close()


def _assistant_shape_ok(parsed: Any) -> bool:
    return (
        isinstance(parsed, dict)
        and isinstance(parsed.get("text"), str)
        and bool(parsed.get("text", "").strip())
        and isinstance(parsed.get("proposals"), dict)
    )


class FormalFreeLovetreeClient:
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
            first_byte_seconds if first_byte_seconds is not None else LOVETREE_FIRST_BYTE_SECONDS
        )
        self.attempt_seconds = attempt_seconds if attempt_seconds is not None else LOVETREE_ATTEMPT_SECONDS
        self.budget_seconds = budget_seconds if budget_seconds is not None else LOVETREE_BUDGET_SECONDS

    async def complete(self, *, system: str, user: str) -> str:
        self.last_rank = None
        self.last_attempts = []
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
            raise LovetreeModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        walk_started = time.perf_counter()
        walk_deadline = walk_started + self.budget_seconds
        for rank, current in enumerate(candidates, start=1):
            if time.perf_counter() >= walk_deadline:
                break
            attempt_started = time.perf_counter()
            first_token: int | None = None
            outcome = "error"
            text = ""
            try:
                text, first_token = await self._stream_rank(
                    call, current, primary, messages, attempt_started, walk_deadline,
                )
                candidate = extract_first_json_object(text)
                if candidate is None:
                    outcome = "bad_json" if text.strip() else "empty"
                else:
                    try:
                        parsed = json.loads(candidate)
                    except (json.JSONDecodeError, TypeError):
                        outcome = "bad_json"
                    else:
                        if _assistant_shape_ok(parsed):
                            outcome = "success"
                            text = candidate
                        else:
                            outcome = "bad_json"
            except _RankTimeout:
                outcome = "timeout"
            except _NoDoneMarker:
                outcome = "empty"
            except Exception:
                outcome = "error"
            elapsed_value = int((time.perf_counter() - attempt_started) * 1000)
            self.last_attempts.append({
                "rank": rank,
                "outcome": outcome,
                "first_token_ms": first_token,
                "elapsed_ms": elapsed_value,
            })
            logger.warning(
                "lovetree_assistant_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d",
                rank, outcome, first_token, elapsed_value,
            )
            if outcome == "success":
                self.last_rank = rank
                return text
        raise LovetreeModelUnavailable()

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, walk_deadline: float):
        stream = call(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=current.get("platform_provider_id") or primary.platform_provider_id,
            messages=messages,
            max_tokens=LOVETREE_MAX_OUTPUT_TOKENS,
            transport=self.transport,
        )
        parts: list[str] = []
        first_token_at: int | None = None
        saw_done = False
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
            # A done marker with no content is an empty provider answer.
            if saw_done:
                raise _NoDoneMarker()
            raise _RankTimeout()
        if not saw_done:
            raise _NoDoneMarker()
        return "".join(parts).strip(), first_token_at


class _RankTimeout(RuntimeError):
    pass


class _NoDoneMarker(RuntimeError):
    pass
