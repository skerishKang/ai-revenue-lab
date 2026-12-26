"""#6724: one same-route retry for an upstream that failed before answering.

CTO decision 2026-11-10: a B14 upstream call that has not put a single answer
byte in front of the caller may be dispatched once more on the SAME provider
route, after a 0.5 s pause. Same model, same route — nothing else is
substituted here, and the grade roster keeps its own decision (#6821). Once a
visible answer byte has left B14 a failure stays terminal: the caller already
has part of the answer, so replaying the call would deliver a second answer
instead of an honest error.

#9865 adds two pauses decisions on top of that fixed policy: when a failed
response carried a usable ``Retry-After`` header, the pause is the value the
answer asked for (plus the same jitter) — but only while the whole walk still
has budget left for it; when it does not fit, the retry is skipped and the
walk advances to the next candidate at once. The fixed pause itself gains
0–50% jitter so several callers do not re-hit a recovering answer in lockstep.

Retried (pre-answer only):

* a transport/connection failure or an upstream 5xx (``UpstreamServerError``),
  except a broken read after the request body was fully sent;
* a timeout that expired while connecting or sending the request
  (``timeout_phase`` connect/pool/write). A provider that received the request
  and was merely slow is a different class and is deliberately not retried;
* the first streamed frame carrying an error envelope (``{"error": ...}``),
  which some providers send with HTTP 200 (``error_envelope``);
* #9865: any error that carries a usable ``Retry-After`` value — a 429 or 503
  that names its own wait is retryable even when its class is not (other 429
  classes keep their no-retry contract).

Never retried: any 4xx (auth, hourly quota/limit, rejected request), a
malformed body that is not an error envelope, an empty answer, an exhausted
chain budget, and anything that arrived after the first visible byte.

The ledger keeps both physical attempts: the failed one closes with its own
error code and no usage, the answered one carries the consumption.
"""

from __future__ import annotations

import email.utils
import random
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from .errors import (
    MalformedUpstreamResponse,
    UpstreamClientError,
    UpstreamServerError,
    UpstreamTimeout,
)
from .provider_http import lost_post_reply

#: One extra dispatch, never two. A second retry would multiply a failing
#: provider's outage into the caller's latency for no new evidence.
PRESTREAM_RETRY_LIMIT = 1

#: Fixed pause before the retry. Short enough to stay inside the first-byte
#: expectation the caller already has, long enough to outlast a 5xx blip.
#: #9865: an answer may widen it with Retry-After, and jitter spreads it.
PRESTREAM_RETRY_DELAY_SECONDS = 0.5

#: Jitter adds up to this share of the pause (#9865: 0–50% of the interval,
#: never a shortening). Randomness is injectable so a test can name the
#: exact pause a retry will take.
PRESTREAM_RETRY_JITTER_FRACTION = 0.5

# Transport phases that fail before the provider has the request in hand.
# ``read`` is excluded on purpose: the request was delivered, so a slow answer
# is the provider's own latency, not a connect failure.
CONNECT_TIMEOUT_PHASES = frozenset({"connect", "pool", "write"})

#: A streamed frame whose whole payload is an error object. Its presence before
#: the first answer byte is the provider refusing the call, not a wire change.
ERROR_ENVELOPE_REASON = "error_envelope"

#: Header consulted on a failed response. Names are matched lower-cased, the
#: way httpx exposes them.
RETRY_AFTER_HEADER = "retry-after"

#: Day in seconds. A header claiming more than a day of wait is not a usable
#: signal and is ignored; the walk budget decides the real ceiling.
_RETRY_AFTER_MAX_SECONDS = 86_400  # tier-limit-keep: 3 header sanity bound, walked budgets decide

#: Iterable time sources for the injected clock. ``time.time`` is the default.
_now_fn = time.time


def set_retry_clock(now_fn: Callable[[], float] | None) -> None:
    """Replace the wall clock used to read a date-form Retry-After (#9865).

    Tests inject a fixed instant so a date header has an exact remaining
    wait; production code never calls this. Passing ``None`` restores
    ``time.time``.
    """
    global _now_fn
    _now_fn = time.time if now_fn is None else now_fn


def retry_after_seconds(
    headers: Mapping[str, Any] | None,
    *,
    now_fn: Callable[[], float] | None = None,
) -> float | None:
    """Parse a Retry-After header into a wait in seconds, or ``None`` (#9865).

    Both forms HTTP allows are read: a non-negative integer number of
    seconds, and an HTTP date (IMF-fixdate, RFC 850, asctime) measured
    against the injected clock. Anything else — a negative or absurdly
    large number, a float, a malformed date, a date already reached — is
    ignored by returning ``None``, so the caller keeps its fixed interval.
    """
    if not headers:
        return None
    value: Any = None
    for key, candidate in headers.items():
        if str(key).casefold() == RETRY_AFTER_HEADER:
            value = candidate
            break
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if text.isdigit():
        try:
            seconds = int(text)
        except ValueError:
            return None
        # A wait that names a year of seconds is not a usable signal; the
        # walk budget decides the real ceiling, this only rejects nonsense.
        if seconds > _RETRY_AFTER_MAX_SECONDS:
            return None
        return float(seconds)
    try:
        parsed = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    now = (now_fn or _now_fn)()
    remaining = parsed.timestamp() - now
    return remaining if remaining > 0 else None


def jittered_delay(
    base_seconds: float,
    *,
    uniform: Callable[[float, float], float] | None = None,
) -> float:
    """Add 0–50% jitter to a fixed pause (#9865).

    The pause never shrinks below ``base_seconds`` and never exceeds it by
    more than half; ``uniform`` is injectable so a test can name the draw.
    """
    if base_seconds <= 0:
        return 0.0
    draw = (uniform or random.uniform)(0.0, PRESTREAM_RETRY_JITTER_FRACTION)
    return base_seconds * (1.0 + draw)


def retry_delay_for(
    exc: BaseException,
    base_seconds: float,
    *,
    uniform: Callable[[float, float], float] | None = None,
) -> float:
    """Pause before the same-route retry of ``exc`` (#9865, #6724).

    A usable Retry-After on the failed response replaces the fixed pause;
    anything else — no header, an unparsable one, a past date — keeps the
    fixed pause. Jitter is added either way.
    """
    asked = retry_after_seconds(getattr(exc, "retry_after_headers", None))
    return jittered_delay(base_seconds if asked is None else asked, uniform=uniform)


def is_prestream_retryable(exc: BaseException) -> bool:
    """Whether this failure happened before any answer byte and may be retried."""
    if isinstance(exc, UpstreamServerError):
        # A lost reply is not proof that the server did not run the request.
        return not lost_post_reply(exc)
    if isinstance(exc, UpstreamTimeout):
        return getattr(exc, "timeout_phase", None) in CONNECT_TIMEOUT_PHASES
    if isinstance(exc, MalformedUpstreamResponse):
        return exc.reason == ERROR_ENVELOPE_REASON
    # #10054: a 4xx client rejection — including 402 insufficient balance — is
    # never re-sent to the same provider, even when it named a Retry-After:
    # the next candidate is the answer, not a second call on this route.
    if isinstance(exc, UpstreamClientError):
        return False
    # #9865: a failed answer that names its own wait (429/503 Retry-After)
    # may be retried after that wait even when its class is not retryable.
    # The budget check at the call site still decides whether the wait fits.
    return retry_after_seconds(getattr(exc, "retry_after_headers", None)) is not None
