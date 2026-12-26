"""Bounded B14 provider-attempt and fallback-chain timeout policy.

The request deadline is split into observable phases: time to the first response
body byte, total time for one provider attempt, idle time between stream chunks,
and a cumulative fallback-chain budget. The gateway and HTTP adapters read the
effective policy at request time so Worker env bindings collected on the first
request remain effective.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
from dataclasses import dataclass
import math
import os
import time

import httpx

from padiem_ai_core.tier_limits import MEMBER_LIMITS

from .provider_timeout_diagnostics import timeout_phase_of
from .provider_http import ProviderBorrow, mark_connection, post_sent

FIRST_BYTE_TIMEOUT_ENV = "BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS"
ATTEMPT_TIMEOUT_ENV = "BUSINESS14_ATTEMPT_TIMEOUT_SECONDS"
STREAM_FIRST_TOKEN_TIMEOUT_ENV = "BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS"
STREAM_IDLE_TIMEOUT_ENV = "BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS"
CHAIN_BUDGET_ENV = "BUSINESS14_CHAIN_BUDGET_SECONDS"
#: The scan-page read lane (``/v1/scan-pages/read``) uses its own total bound.
#: It never changes the defaults above for any other route.
SCAN_READ_TIMEOUT_ENV = "B14_SCAN_READ_TIMEOUT_SECONDS"
SCAN_READ_FIRST_BYTE_ENV = "B14_SCAN_READ_FIRST_BYTE_SECONDS"
DEFAULT_SCAN_READ_SECONDS = MEMBER_LIMITS.scan_read_seconds
DEFAULT_SCAN_READ_FIRST_BYTE_SECONDS = MEMBER_LIMITS.scan_first_byte_seconds

DEFAULT_FIRST_BYTE_SECONDS = MEMBER_LIMITS.provider_first_byte_seconds
DEFAULT_ATTEMPT_SECONDS = MEMBER_LIMITS.provider_attempt_seconds
DEFAULT_STREAM_FIRST_TOKEN_SECONDS = MEMBER_LIMITS.provider_stream_first_token_seconds  # tier-limit-keep: 3 받는 쪽 한계 — 관측 최대 50.2초의 약 2.4배
DEFAULT_STREAM_IDLE_SECONDS = MEMBER_LIMITS.provider_idle_seconds
DEFAULT_CHAIN_BUDGET_SECONDS = MEMBER_LIMITS.provider_chain_seconds
WRITE_SECONDS = MEMBER_LIMITS.provider_write_seconds
POOL_SECONDS = MEMBER_LIMITS.provider_pool_seconds
ENGINE_MAX_WALL_SECONDS = 60.0  # legacy Engine setting; not a B14 inference limit

# Backwards-compatible default aliases for diagnostics/tests. Runtime callers
# use get_timeout_policy() so per-deployment env overrides are read dynamically.
CONNECT_SECONDS = DEFAULT_FIRST_BYTE_SECONDS
READ_SECONDS = DEFAULT_STREAM_IDLE_SECONDS
ATTEMPT_SECONDS = DEFAULT_ATTEMPT_SECONDS
GATEWAY_WALL_SECONDS = DEFAULT_CHAIN_BUDGET_SECONDS


@dataclass(frozen=True, slots=True)
class B14TimeoutPolicy:
    first_byte_seconds: float = DEFAULT_FIRST_BYTE_SECONDS
    attempt_seconds: float = DEFAULT_ATTEMPT_SECONDS
    stream_first_token_seconds: float = DEFAULT_STREAM_FIRST_TOKEN_SECONDS
    stream_idle_seconds: float = DEFAULT_STREAM_IDLE_SECONDS
    chain_budget_seconds: float = DEFAULT_CHAIN_BUDGET_SECONDS


def _positive_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    return value if math.isfinite(value) and value > 0 else default


#: Set only for the duration of one scan-page read. A ContextVar keeps the
#: bound per request task, so a concurrent text call cannot inherit it.
_SCAN_READ_POLICY: contextvars.ContextVar[B14TimeoutPolicy | None] = contextvars.ContextVar(
    "b14_scan_read_policy", default=None
)


def scan_read_policy() -> B14TimeoutPolicy:
    """The scan lane's own policy: one long attempt, one long chain."""

    total = _positive_seconds(SCAN_READ_TIMEOUT_ENV, DEFAULT_SCAN_READ_SECONDS)
    first_byte = min(
        total, _positive_seconds(SCAN_READ_FIRST_BYTE_ENV, DEFAULT_SCAN_READ_FIRST_BYTE_SECONDS)
    )
    return B14TimeoutPolicy(
        first_byte_seconds=first_byte,
        attempt_seconds=total,
        stream_idle_seconds=DEFAULT_STREAM_IDLE_SECONDS,
        chain_budget_seconds=total,
    )


@contextlib.contextmanager
def scan_read_timeout():
    """Apply the scan policy to the enclosed call and nothing outside it."""

    token = _SCAN_READ_POLICY.set(scan_read_policy())
    try:
        yield
    finally:
        _SCAN_READ_POLICY.reset(token)


def get_timeout_policy() -> B14TimeoutPolicy:
    """Read non-secret deployment overrides without exposing their values."""
    override = _SCAN_READ_POLICY.get()
    if override is not None:
        return override
    return B14TimeoutPolicy(
        first_byte_seconds=_positive_seconds(FIRST_BYTE_TIMEOUT_ENV, DEFAULT_FIRST_BYTE_SECONDS),
        attempt_seconds=_positive_seconds(ATTEMPT_TIMEOUT_ENV, DEFAULT_ATTEMPT_SECONDS),
        stream_first_token_seconds=_positive_seconds(
            STREAM_FIRST_TOKEN_TIMEOUT_ENV, DEFAULT_STREAM_FIRST_TOKEN_SECONDS),
        stream_idle_seconds=_positive_seconds(STREAM_IDLE_TIMEOUT_ENV, DEFAULT_STREAM_IDLE_SECONDS),
        chain_budget_seconds=_positive_seconds(CHAIN_BUDGET_ENV, DEFAULT_CHAIN_BUDGET_SECONDS),
    )


# #7156: on a completed (non-streaming) response the provider sends its first
# body byte only once the whole answer, reasoning included, is generated, so the
# first-byte clock is in effect a total-generation clock there. Cutting early is
# right while another candidate can still answer (the chain falls back sooner);
# on the final candidate there is nothing to fall back to, and an early cut only
# turns a slow answer into a 504. Only that attempt waits up to the attempt
# budget for its first byte; the connect bound, the attempt-total bound, the
# chain budget and every streaming call keep their phase limits unchanged.
_FINAL_COMPLETED_ATTEMPT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "b14_final_completed_attempt", default=False,
)
#: The last streaming candidate has no fallback left: its first visible token
#: may wait the generous streaming first-token budget instead of the 40 s
#: attempt wall (#10202). This is separate from the completed lane's
#: attempt-total rule above.
_FINAL_STREAM_FIRST_TOKEN: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "b14_final_stream_first_token_seconds", default=None,
)


@contextlib.contextmanager
def final_completed_attempt(active: bool):
    """Mark the enclosed provider call as the chain's last completed attempt."""
    token = _FINAL_COMPLETED_ATTEMPT.set(bool(active))
    try:
        yield
    finally:
        _FINAL_COMPLETED_ATTEMPT.reset(token)


@contextlib.contextmanager
def final_stream_attempt(first_token_seconds: float):
    """Mark the enclosed provider call as the chain's last streaming attempt."""
    if (
        isinstance(first_token_seconds, bool)
        or not isinstance(first_token_seconds, (int, float))
        or not math.isfinite(float(first_token_seconds))
        or float(first_token_seconds) <= 0
    ):
        raise ValueError("first_token_seconds must be positive")
    token = _FINAL_STREAM_FIRST_TOKEN.set(float(first_token_seconds))
    try:
        yield
    finally:
        _FINAL_STREAM_FIRST_TOKEN.reset(token)


def final_stream_first_token_seconds() -> float | None:
    """Return the final-stream first-token budget while inside that attempt."""
    return _FINAL_STREAM_FIRST_TOKEN.get()


def first_byte_bound_is_attempt_total() -> bool:
    """True when the enclosing call waits for its first byte up to the attempt budget."""
    return _FINAL_COMPLETED_ATTEMPT.get()


def stream_attempt_wall_seconds(
    policy: B14TimeoutPolicy, remaining_seconds: float, successors: int,
) -> float:
    """Pre-answer wall of one streamed attempt that has ``successors`` behind it.

    12-22 production calls: the first candidate's first byte timed out at 15 s,
    the second candidate then held the rest of the 55 s chain to its own wall
    and the third was recorded ``dispatched=false`` — never called (5 of 24
    calls that day). While a candidate remains behind this attempt, the wall
    keeps one configured first-byte window (``first_byte_seconds``, 15 s) for
    every successor: ``max(first byte, remaining - 15 s x successors)``, capped
    by what is left. The configured first-byte bound is the floor (a healthy
    first candidate's answer start is not cut below the bound it always had),
    and there is no equal-share split: with a long roster the early candidates
    each get their first-byte window and whatever is left reaches the next one.

    With no successor left (or nothing left in the chain) the remaining chain
    seconds are returned unchanged: the last candidate keeps its own generous
    rule, which the callers apply on top of this value.
    """
    if successors <= 0:
        return remaining_seconds
    per_successor = policy.first_byte_seconds
    kept_for_successors = max(per_successor, remaining_seconds - per_successor * successors)
    return min(remaining_seconds, kept_for_successors)


def effective_first_byte_seconds(policy: B14TimeoutPolicy | None = None) -> float:
    """The first-byte limit for the current call (see the final-attempt scopes)."""
    stream_budget = final_stream_first_token_seconds()
    if stream_budget is not None:
        return stream_budget
    policy = policy or get_timeout_policy()
    if first_byte_bound_is_attempt_total():
        return policy.attempt_seconds
    return policy.first_byte_seconds


class ProviderAttemptTimeout(TimeoutError):
    """A bounded upstream wait, classified without preserving vendor text."""

    def __init__(
        self, reason: str, *, phase: str | None = None,
        source: httpx.Request | httpx.Response | None = None,
    ) -> None:
        # #9632: "stream_idle" names a post-first-byte stall of the idle bound
        # itself, so the journal can tell it from the attempt-total wall. The
        # ledger vocabulary stays {"first_byte", "attempt_total",
        # "chain_budget"} (migration 0004 CHECK); UpstreamTimeout maps it.
        if reason not in {"first_byte", "attempt_total", "stream_idle"}:
            raise ValueError("unknown provider timeout reason")
        self.reason = reason
        self.timeout_reason = reason
        # #6724: the transport phase the wait was in, when the cause names one.
        # A connect/pool/write expiry never reached the provider; a read expiry
        # did, so only the former may be retried on the same route.
        self.timeout_phase = phase
        # A wall deadline has no transport phase. Preserve only the write
        # evidence across exception conversion, not the request or its headers.
        self.lost_post_reply = phase in (None, "read") and post_sent(source)
        super().__init__(reason)


async def send_provider_request(
    client: httpx.AsyncClient | ProviderBorrow,
    method: str,
    url: str,
    **kwargs,
) -> tuple[httpx.Response, float]:
    """Open a streaming response under the first-byte deadline.

    The first-byte clock includes response headers and the first non-empty body
    chunk. The body iterator below carries the same start time across both
    phases, so fast headers cannot grant another full first-byte interval.
    """
    policy = get_timeout_policy()
    started_at = time.monotonic()
    kwargs.setdefault("timeout", client.timeout)
    if isinstance(client, ProviderBorrow):
        client = client.client
    request = client.build_request(method, url, **kwargs)
    mark_connection(request)
    first_byte_seconds = effective_first_byte_seconds(policy)
    if final_stream_first_token_seconds() is not None:
        # #10202: the last streaming candidate waits the generous streaming
        # first-token budget, not the 40 s attempt wall.
        first_deadline = first_byte_seconds
        first_byte_is_limiting = True
    else:
        first_deadline = min(first_byte_seconds, policy.attempt_seconds)
        first_byte_is_limiting = (
            not first_byte_bound_is_attempt_total()
            and first_byte_seconds <= policy.attempt_seconds
        )
    try:
        async with asyncio.timeout(first_deadline):
            response = await client.send(
                request, stream=True, follow_redirects=False,
            )
    except (TimeoutError, httpx.TimeoutException) as exc:
        reason = "first_byte" if first_byte_is_limiting else "attempt_total"
        raise ProviderAttemptTimeout(
            reason, phase=timeout_phase_of(exc), source=request,
        ) from exc
    return response, started_at


async def iter_provider_response_bytes(
    response: httpx.Response,
    *,
    started_at: float,
):
    """Yield upstream bytes with first-byte, attempt-total and stream-idle limits."""
    policy = get_timeout_policy()
    first_byte_seconds = effective_first_byte_seconds(policy)
    final_completed = first_byte_bound_is_attempt_total()
    final_stream = final_stream_first_token_seconds() is not None
    iterator = response.aiter_bytes().__aiter__()
    first_byte_seen = False
    while True:
        elapsed = time.monotonic() - started_at
        if first_byte_seen:
            # #10202: after the first byte, only the gap between chunks bounds
            # the stream. A reply that keeps arriving is never cut by the
            # attempt or chain wall.
            timeout_seconds = policy.stream_idle_seconds
            timeout_reason = "stream_idle"
        elif final_stream:
            # The last streaming candidate waits its own first-token budget;
            # the 40 s attempt wall does not cut it.
            first_remaining = first_byte_seconds - elapsed
            if first_remaining <= 0:
                raise ProviderAttemptTimeout("first_byte", source=response)
            timeout_seconds = first_remaining
            timeout_reason = "first_byte"
        else:
            attempt_remaining = policy.attempt_seconds - elapsed
            if attempt_remaining <= 0:
                raise ProviderAttemptTimeout("attempt_total", source=response)
            if final_completed:
                # The whole answer is the first byte; only the attempt budget bounds it.
                timeout_seconds = attempt_remaining
                timeout_reason = "attempt_total"
            else:
                first_remaining = first_byte_seconds - elapsed
                if first_remaining <= 0:
                    raise ProviderAttemptTimeout("first_byte", source=response)
                timeout_seconds = min(first_remaining, attempt_remaining)
                timeout_reason = (
                    "first_byte" if first_remaining <= attempt_remaining else "attempt_total"
                )
        try:
            async with asyncio.timeout(timeout_seconds):
                chunk = await iterator.__anext__()
        except StopAsyncIteration:
            return
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ProviderAttemptTimeout(
                timeout_reason, phase=timeout_phase_of(exc), source=response,
            ) from exc
        if not chunk:
            continue
        first_byte_seen = True
        yield chunk


def build_provider_http_timeout(model_id: str | None = None) -> httpx.Timeout:
    """Build phase-specific HTTPX guards; total/idle budgets live in policy helpers."""
    del model_id
    policy = get_timeout_policy()
    # #7156: a completed final attempt waits for its whole answer; a socket read
    # must not end that wait before the attempt budget does. Connect stays bound.
    # #5568: the socket read bound must not end the first-byte wait early. A
    # completed answer sends no byte until it is fully generated, so a read
    # bound of stream_idle (30 s, #9632) cut the scan lane's 60 s first-byte
    # wait at 30 s and handed the page to the next candidate. The read bound
    # is now at least the first-byte limit in force; the shared defaults
    # (15 s < 30 s)
    # and the final-attempt rule (#7156) come out unchanged.
    read_seconds = max(policy.stream_idle_seconds, effective_first_byte_seconds(policy))
    return httpx.Timeout(
        None,
        connect=policy.first_byte_seconds,
        read=read_seconds,
        write=WRITE_SECONDS,
        pool=POOL_SECONDS,
    )
