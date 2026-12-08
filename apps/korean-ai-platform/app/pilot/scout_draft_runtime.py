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
import sqlite3
import threading
import time
from typing import Any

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
SCOUT_MAX_OUTPUT_TOKENS = 260  # tier-limit-keep: 3 bounded draft response, not a member grade
DEFAULT_SCOUT_BUDGET_SECONDS = 40.0  # tier-limit-keep: 3 caller wait budget with progress shown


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
                        "VALUES('lovetree','scout_draft',?,?,?,?,?,?,?,?)",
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

    async def complete(self, *, system: str, user: str) -> str:
        if self.caller is not None:
            call = self.caller
        else:
            from .platform import stream_platform_chat_completions
            call = stream_platform_chat_completions
        from .router_core import resolve_manual_route

        primary = None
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
            raise ScoutModelUnavailable()
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        self.last_attempts = []
        walk_started = time.perf_counter()
        for rank, current in enumerate(candidates, start=1):
            remaining_budget = self.budget_seconds - (time.perf_counter() - walk_started)
            if remaining_budget <= 0:
                break
            attempt_started = time.perf_counter()
            first_token_at: int | None = None
            first_token: int | None = None
            outcome = "error"
            text = ""
            try:
                text = await self._stream_rank(
                    call, current, primary, messages, attempt_started, remaining_budget,
                )
                first_token = text[1]
                text = text[0]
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
            except _FirstByteTimeout:
                outcome = "timeout"
            except _NoDoneMarker:
                outcome = "empty"
            except Exception:
                outcome = "error"
            elapsed_value = int((time.perf_counter() - attempt_started) * 1000)
            attempt = {
                "rank": rank,
                "outcome": outcome,
                "first_token_ms": first_token,
                "elapsed_ms": elapsed_value,
            }
            self.last_attempts.append(attempt)
            logger.warning(
                "scout_attempt rank=%d outcome=%s first_token_ms=%s elapsed_ms=%d",
                rank, outcome, first_token, elapsed_value,
            )
            if outcome == "success":
                self.last_rank = rank
                return text
            # Empty, missing-done and non-JSON replies advance exactly once
            # to the next rank (the loop continues); errors and timeouts
            # advance the same way. No rank is ever retried.
            continue
        raise ScoutModelUnavailable()

    async def _stream_rank(self, call, current, primary, messages,
                           attempt_started: float, remaining_budget: float):
        """Collect one rank's streamed text with a first-token bound.

        Returns ``(text, first_token_ms)``. Raises ``_FirstByteTimeout``
        when no content arrives inside the bound, ``_NoDoneMarker`` when
        the stream ends without a done event, and lets provider errors
        propagate as ``error`` at the caller.
        """
        stream = call(
            model_id=current["model_id"],
            upstream_model=current["upstream_model"],
            provider=current["provider"],
            platform_provider_id=current.get("platform_provider_id") or primary.platform_provider_id,
            messages=messages,
            max_tokens=SCOUT_MAX_OUTPUT_TOKENS,
            transport=self.transport,
        )
        parts: list[str] = []
        first_token_at: int | None = None
        saw_done = False
        iterator = stream.__aiter__()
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
            delta = getattr(event, "delta_content", None)
            if isinstance(delta, str) and delta:
                if first_token_at is None:
                    first_token_at = int((time.perf_counter() - attempt_started) * 1000)
                parts.append(delta)
            if getattr(event, "done", False):
                saw_done = True
                break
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
        return "".join(parts).strip(), first_token_at


class _FirstByteTimeout(RuntimeError):
    pass


class _NoDoneMarker(RuntimeError):
    pass
