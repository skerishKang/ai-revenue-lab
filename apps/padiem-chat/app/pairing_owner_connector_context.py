"""PR-B: the paired owner's connector context row, ensured once and only when judged.

A presence beat from an active, unpaused PC link means that PC's owner should
have a connector context row. The Chat host asks the authority to ensure it, and
the authority judges the account and creates the row only if it is absent.
Nothing here writes a grant, a consent or a ticket, and nothing is deleted when
a pairing ends. A refusal never changes the pairing or the presence receipt; the
owner is retried after a bounded wait. Logs carry no owner or device value.

Operator-registered PCs (the deployment ownership map) are not targets of this hook: with no active,
unpaused link the beat is counted as no_link and nothing is ensured.

The queue process runs the presence beat with no identity authority (and no identity
secret). There, a due owner is left as a mark (connector_context_marks) and the Chat host
takes the marks with drain_context_marks, then ensures them under the same windows.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from typing import Any, Callable

from .control_plane_identity import IdentityBridgeError
from .pairing_context_minute import count_outcome
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
#: Success is remembered for an hour per owner, so a beat does not re-ask.
ENSURED_TTL_SECONDS = 3600.0  # tier-limit-keep: 2 a remembered success stops repeat asks from presence beats
#: A refusal (or an attempt in flight) holds the owner for ten minutes.
RETRY_TTL_SECONDS = 600.0  # tier-limit-keep: 2 a refused or in-flight owner waits before the next attempt
#: The authority's switch is closed: every call is refused until it is turned on,
#: so asking again within the hour would only repeat the same refusal.
DISABLED_TTL_SECONDS = 21600.0  # tier-limit-keep: 2 a closed switch refuses every call until someone turns it on
_DISABLED_CODE = "connector_context_ensure_rpc_disabled"
_NOTED_ATTR = "pairing_connector_unavailable_noted"
_CODE_TOKEN = re.compile(r"[a-z0-9_]{1,64}")
CALL_TIMEOUT_SECONDS = 10.0  # tier-limit-keep: 3 bounded wait so the presence path never stalls on the authority
_MAX_TRACKED_OWNERS = 10_000  # tier-limit-keep: 2 caps the in-memory owner table
#: How often the Chat host takes the owners the queue marked (poll mode), and the cadence it
#: keeps inside a watch window after a pairing change (#261202).
CONTEXT_MARK_DRAIN_SECONDS = 10.0  # tier-limit-keep: 3 the Chat host asks the queue for marks this often
#: After a pairing change, ask at the drain cadence for this long, so a mark the beat
#: leaves later still reaches the host within one cadence even if no other answer comes.
CONTEXT_MARK_WATCH_SECONDS = 600.0  # tier-limit-keep: 3 bounded follow-up after a pairing change
#: One observation line per window: the mode, the calls made to the queue, the owners processed.
CONTEXT_MARK_SUMMARY_SECONDS = 600.0  # tier-limit-keep: 3 observation line cadence only
#: PADIEM_CHAT_CONTEXT_MARK_DRAIN=poll restores the ten-second drain.
CONTEXT_MARK_MODE_ENV = "PADIEM_CHAT_CONTEXT_MARK_DRAIN"
CONTEXT_MARK_TAKE_LIMIT = 50  # tier-limit-keep: 2 owners taken from the queue per drain
_MARKS_ATTR = "connector_context_marks"
_TABLE_ATTR = "pairing_connector_context_ttl"
_BACKGROUND: set[asyncio.Future] = set()


def _table(app: Any) -> dict[str, float]:
    table = getattr(app.state, _TABLE_ATTR, None)
    if not isinstance(table, dict):
        table = {}
        setattr(app.state, _TABLE_ATTR, table)
    return table


def _authority_ensure(app: Any) -> Callable[..., Any] | None:
    authority = getattr(app.state, "control_plane_identity_authority", None)
    ensure = getattr(authority, "ensure_connector_context_for_product_user", None)
    return ensure if callable(ensure) else None


def _note_unavailable(app: Any) -> None:
    """Count every unavailable exit; name the reason once per app, never per beat."""
    count_outcome(app, "unavailable")
    try:
        if getattr(app.state, _NOTED_ATTR, False):
            return
        setattr(app.state, _NOTED_ATTR, True)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pairing_owner_connector_context",
            stage="note_unavailable", exc=exc)
        return
    # A fixed token only: no owner, device or authority value is ever logged.
    reason = ("authority_missing"
              if getattr(app.state, "control_plane_identity_authority", None) is None
              else "method_missing")
    _LOG.warning("pairing_connector_context=unavailable reason=%s", reason)


def _claim(app: Any, owner: str, now: float) -> bool:
    """Reserve the owner for one attempt; False while a window is still open."""
    table = _table(app)
    if table.get(owner, 0.0) > now:
        return False
    if len(table) >= _MAX_TRACKED_OWNERS:
        table.clear()
    table[owner] = now + RETRY_TTL_SECONDS
    return True


def _refusal_code(exc: BaseException) -> str:
    """The authority's refusal code when it is a plain token. Never an owner or device value."""
    if not isinstance(exc, IdentityBridgeError):
        return "none"
    code = exc.code
    if isinstance(code, str) and _CODE_TOKEN.fullmatch(code):
        return code
    return "other"


async def _ensure_claimed(app: Any, owner: str, ensure: Callable[..., Any], clock: Callable[[], float]) -> str:
    try:
        await asyncio.wait_for(ensure(product_user_id=owner), timeout=CALL_TIMEOUT_SECONDS)
    except Exception as exc:
        code = _refusal_code(exc)
        _LOG.warning("pairing_connector_context=retry_later reason=%s code=%s", type(exc).__name__, code)
        if code == _DISABLED_CODE:
            _table(app)[owner] = clock() + DISABLED_TTL_SECONDS
        count_outcome(app, "retry_later")
        return "retry_later"
    _table(app)[owner] = clock() + ENSURED_TTL_SECONDS
    _LOG.info("pairing_connector_context=ensured")
    count_outcome(app, "ensured")
    return "ensured"


async def ensure_pairing_owner_context(app: Any, owner_user_id: Any, *, clock: Callable[[], float] = time.monotonic) -> str:
    """Ensure one owner's row now, unless a window is open. Never raises."""
    if not isinstance(owner_user_id, str) or not owner_user_id:
        return "skipped"
    ensure = _authority_ensure(app)
    if ensure is None:
        _note_unavailable(app)
        return "unavailable"
    if not _claim(app, owner_user_id, clock()):
        count_outcome(app, "throttled")
        return "throttled"
    return await _ensure_claimed(app, owner_user_id, ensure, clock)


def schedule_pairing_owner_context(app: Any, owner_user_id: Any, *, clock: Callable[[], float] = time.monotonic) -> bool:
    """Start the ensure in the background for one owner; never awaits the authority."""
    if not isinstance(owner_user_id, str) or not owner_user_id:
        return False
    ensure = _authority_ensure(app)
    if ensure is None:
        sink = getattr(app.state, _MARKS_ATTR, None)
        if sink is not None:
            return _mark_for_chat(app, sink, owner_user_id, clock)
        _note_unavailable(app)
        return False
    if not _claim(app, owner_user_id, clock()):
        count_outcome(app, "throttled")
        return False
    coro = _ensure_claimed(app, owner_user_id, ensure, clock)
    try:
        from .request_telemetry import _CURRENT_EXPORT_SCHEDULER

        scheduler = _CURRENT_EXPORT_SCHEDULER.get()
    except Exception:
        scheduler = None
    try:
        if scheduler is not None:
            scheduler(coro)
        else:
            task = asyncio.ensure_future(coro)
            _BACKGROUND.add(task)
            task.add_done_callback(_BACKGROUND.discard)
    except Exception:
        coro.close()
        _table(app).pop(owner_user_id, None)
        return False
    count_outcome(app, "scheduled")
    return True


def _mark_for_chat(app: Any, sink: Any, owner: Any, clock: Callable[[], float]) -> bool:
    """The queue holds no authority: leave the owner as a mark for the Chat host."""
    try:
        marked = bool(sink.mark(owner, now=clock()))
    except Exception:
        marked = False
    count_outcome(app, "marked" if marked else "throttled")
    return marked


async def drain_context_marks(app: Any, queue_client: Any) -> int:
    """Take the owners the queue marked, and ensure each one here under this host's rules.

    Returns how many owners were taken. A queue that does not answer means no marks
    this round, and nothing is counted.
    """
    try:
        owners = await queue_client.call(
            "take_connector_context_owners", limit=CONTEXT_MARK_TAKE_LIMIT)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pairing_owner_connector_context",
            stage="drain_context_marks", exc=exc)
        return 0
    if not isinstance(owners, list):
        return 0
    taken = 0
    for owner in owners:
        if isinstance(owner, str) and owner:
            taken += 1
            schedule_pairing_owner_context(app, owner)
    return taken


def _drain_mode() -> str:
    """PADIEM_CHAT_CONTEXT_MARK_DRAIN=poll restores the ten-second drain; anything else asks only when told."""
    return "poll" if os.environ.get(CONTEXT_MARK_MODE_ENV, "").strip().lower() == "poll" else "on_demand"


async def run_context_mark_drain(app: Any, queue_client: Any, *,
                                 interval: float = CONTEXT_MARK_DRAIN_SECONDS,
                                 mode: str | None = None) -> None:
    """Background loop on the Chat host; cancelled at shutdown.

    #261202: by default the host asks the queue once at start and after that only when
    an answer it already gets says marks are waiting, or while a bounded watch window
    after a pairing change is open (then at the old cadence). A queue that does not
    report waiting marks keeps the host asking every interval, so a mixed rollout
    never strands a mark. poll mode asks every interval, as before. One line per
    summary window names the mode, the calls made to the queue and the owners processed.
    """
    chosen = mode or _drain_mode()
    register = getattr(queue_client, "set_context_marks_listeners", None)
    if chosen != "poll" and not callable(register):
        chosen = "poll"
    calls = processed = 0
    next_summary = time.monotonic() + CONTEXT_MARK_SUMMARY_SECONDS

    def emit(label: str) -> None:
        nonlocal calls, processed, next_summary
        _LOG.warning("connector_context_drain mode=%s calls=%d processed=%d", label, calls, processed)
        calls = processed = 0
        next_summary = time.monotonic() + CONTEXT_MARK_SUMMARY_SECONDS

    if chosen == "poll":
        while True:
            await asyncio.sleep(interval)
            calls += 1
            processed += await drain_context_marks(app, queue_client)
            if time.monotonic() >= next_summary:
                emit("poll")

    loop = asyncio.get_running_loop()
    wake = asyncio.Event()
    watch = {"until": 0.0}

    def on_pending(_count: int) -> None:
        loop.call_soon_threadsafe(wake.set)

    def on_change() -> None:
        watch["until"] = time.monotonic() + CONTEXT_MARK_WATCH_SECONDS
        loop.call_soon_threadsafe(wake.set)

    register(on_pending=on_pending, on_change=on_change)
    try:
        ask = True  # the first pass is the startup ask
        while True:
            if ask:
                wake.clear()
                calls += 1
                processed += await drain_context_marks(app, queue_client)
            now = time.monotonic()
            supported = bool(getattr(queue_client, "context_marks_supported", False))
            if now >= next_summary:
                emit("on_demand" if supported else "poll")
                now = time.monotonic()
            ticking = (not supported) or now < watch["until"]
            tick_at = now + interval if ticking else None
            deadline = next_summary if tick_at is None else min(next_summary, tick_at)
            pause = deadline - now
            if pause < 0:
                pause = 0
            try:
                await asyncio.wait_for(wake.wait(), timeout=pause)
                ask = True
            except asyncio.TimeoutError:
                ask = tick_at is not None and tick_at <= next_summary
    finally:
        register(on_pending=None, on_change=None)
