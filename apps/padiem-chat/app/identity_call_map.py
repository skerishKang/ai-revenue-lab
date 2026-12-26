"""Request-local identity measurements. No decision reads this state.

One lookup is a hit, a join, or the first send. Replay attempts are sends,
not new lookups. The wait is the union of transport and joined waits, not
an estimate obtained by adding the durations of parallel calls.

A question also leaves one timeline line: every lookup with its stage, how it
was answered and when it started and ended, counted from the question's own
start. Lookups that asked the same thing share a number, which means nothing
outside that line. The signed callbacks of its PC run are told in the same
line; a callback whose question is not in this process tells its own.
"""
from __future__ import annotations

import json
import logging
from contextlib import nullcontext, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps
from time import perf_counter

from .identity_cache_metrics import RPC_METHODS
from .journal_host import ensure_journal_visible
from .pc_correlation import run_hash

_LOG = logging.getLogger("padiem_chat.identity_call_map")
_LOG.setLevel(logging.INFO)
CLIENT = logging.getLogger("padiem_chat.identity_rpc_client")
CLIENT.setLevel(logging.INFO)
TIMELINE = logging.getLogger("padiem_chat.identity_call_timeline")
TIMELINE.setLevel(logging.INFO)
_STAGES = ("login", "preflight", "tools", "engine", "save", "keepwarm", "other")
_CALLBACKS = frozenset({
    "/internal/chat/engine-pc-files", "/internal/chat/engine-pc-drive",
    "/internal/chat/engine-pc-browser", "/internal/claw/engine-pc-files",
    "/internal/claw/engine-pc-drive", "/internal/claw/engine-pc-browser",
    "/internal/claw/engine-desktop",
})
_current: ContextVar[_Map | None] = ContextVar("identity_call_map", default=None)
_override: ContextVar[str | None] = ContextVar("identity_call_stage", default=None)
#: Questions still running in this process, by the PC run they started.
_open_runs: dict[str, _Map] = {}


def best_effort(function):
    """Only wrap observation code, never a lookup, retry or response."""
    @wraps(function)
    def guarded(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception:
            with suppress(Exception):
                _LOG.warning("identity_measurement_unavailable")
    return guarded


def _union_ms(intervals):
    total = 0.0
    right = None
    for start, end in sorted(intervals):
        if right is None:
            right = start
        total += max(0.0, end - max(right, start))
        right = max(right, end)
    return total * 1000.0


@dataclass
class _Counts:
    calls: int = 0
    sent: int = 0
    duplicate_sent: int = 0
    waits: list = field(default_factory=list)

    def fields(self, prefix=""):
        return (f"{prefix}calls={self.calls} {prefix}sent={self.sent} "
                f"{prefix}wait_ms={_union_ms(self.waits):.1f} "
                f"{prefix}duplicate_sent={self.duplicate_sent}")


@dataclass
class _Span:
    """One lookup on the timeline. ``asked`` is compared, never written out."""
    stage: str
    method: str
    product: str
    how: str
    time: list
    asked: tuple | None


class _Map:
    def __init__(self, kind):
        self.kind = kind
        self.started = perf_counter()
        self.spans = []
        self.stage = "engine" if kind == "engine" else "preflight"
        self.run: str | None = None
        self.counts = {}
        # Equality only, local to this request. Never format keys or export them.
        self.seen = set()
        self.closed = False

    def line(self):
        total = _Counts()
        stages = []
        for stage in _STAGES:
            if stage not in self.counts:
                continue
            row = self.counts[stage]
            total.calls += row.calls
            total.sent += row.sent
            total.duplicate_sent += row.duplicate_sent
            total.waits.extend(row.waits)
            stages.append(row.fields(stage + "_"))
        link = f" run_hash={self.run}" if self.run else ""
        return " ".join([f"identity_call_map kind={self.kind}{link}", total.fields(), *stages])

    def timeline(self):
        numbers, rows = {}, []
        for span in sorted(self.spans, key=lambda one: one.time[0]):
            number = "-" if span.asked is None else numbers.setdefault(span.asked, len(numbers) + 1)
            begin, end = (round((at - self.started) * 1000.0) for at in span.time)
            rows.append(f"{number} {span.stage} {span.method} {span.product} {span.how} {begin}-{end}")
        link = f" run_hash={self.run}" if self.run else ""
        return " | ".join([f"identity_call_timeline kind={self.kind}{link} calls={len(rows)} asks={len(numbers)}", *rows])

    @best_effort
    def tell_timeline(self):
        spans = self.spans
        try:
            question = _open_runs.get(self.run)
            if question is self:
                del _open_runs[self.run]
            elif question is not None and self.kind == "engine":
                question.spans.extend(spans)
                return
            if spans:
                ensure_journal_visible(TIMELINE)
                TIMELINE.info(self.timeline())
        finally:
            self.spans = []

    @best_effort
    def finish(self):
        self.closed = True
        self.seen.clear()
        # A shielded lookup may still be running after its caller disconnected.
        # End its observed wait here, without waiting for or cancelling it.
        ended = perf_counter()
        for row in self.counts.values():
            for span in row.waits:
                if span[1] is None:
                    span[1] = ended
        self.tell_timeline()
        ensure_journal_visible(_LOG)
        _LOG.info(self.line())


# Generator context managers assign __traceback__ on exit, which frozen
# IdentityBridgeError instances reject. Keep these observation scopes plain.
class _IdentityRequest:
    def __init__(self, scope):
        self.scope = scope

    def __enter__(self):
        path = self.scope.get("path")
        self.state = None
        if self.scope.get("method") == "POST":
            if path in ("/api/chat/stream", "/api/chat"):
                self.state = _Map("question")
            elif path in _CALLBACKS:
                self.state = _Map("engine")
        self.token = _current.set(self.state)
        self.phase = _override.set(None)

    def __exit__(self, exc_type, exc, traceback):
        _override.reset(self.phase)
        _current.reset(self.token)
        if self.state is not None:
            self.state.finish()
        return False


def identity_request(scope):
    """Cover login through the last stream frame, including refused requests."""
    return _IdentityRequest(scope)


class _IdentityStage:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        self.token = _override.set(self.name if self.name in _STAGES else "other")

    def __exit__(self, exc_type, exc, traceback):
        _override.reset(self.token)
        return False


def identity_stage(name):
    return _IdentityStage(name)


@best_effort
def selecting_tools():
    state = _current.get()
    if state is not None and state.kind == "question":
        state.stage = "tools"


@best_effort
def link_run(value):
    state = _current.get()
    if state is not None and not state.closed:
        before, state.run = state.run, run_hash(value) or state.run
        if state.kind == "question" and state.run:
            if before != state.run and _open_runs.get(before) is state:
                del _open_runs[before]
            _open_runs[state.run] = state


def _product(method, product_id):
    # The owner-scope query only carries a session, but uses the PC bridge.
    if product_id in ("b54-padiem-claw", "pc"):
        return "pc"
    if not product_id and method in ("resolve_connector_owner_scope", "resolve_connector_owner_scope_for_subject"):
        return "pc"
    return "chat"


@dataclass
class _Sample:
    method: str
    product: str
    stage: str
    cache: str
    attempt: int
    wait: list | None = None


@best_effort
def begin(method, cache, *, product_id=None, payload=None, attempt=1):
    state = _current.get()
    stage = _override.get() or (state.stage if state is not None else "other")
    if payload is not None:
        product_id = payload.get("product_id")
    sample = _Sample(method if method in RPC_METHODS else "other",
                     _product(method, product_id), stage, cache, attempt)
    if state is None or state.closed or stage == "keepwarm":
        return sample
    row = state.counts.setdefault(stage, _Counts())
    if attempt == 1:
        row.calls += 1
    # Equal inputs in a different field order still ask the same question.
    # Do not touch the bytes sent, or put comparison material in the log.
    key = (method, json.dumps(payload, sort_keys=True, separators=(",", ":")))
    if cache == "sent":
        row.sent += 1
        if key in state.seen:
            row.duplicate_sent += 1
        state.seen.add(key)
    if cache != "hit":
        sample.wait = [perf_counter(), None]
        row.waits.append(sample.wait)
    state.spans.append(_Span(
        stage, sample.method, sample.product, "resent" if attempt > 1 else cache,
        sample.wait or [perf_counter()] * 2, None if payload is None else key))
    return sample


@best_effort
def finish(sample, transport=""):
    if sample is None:
        return
    if sample.wait is not None and sample.wait[1] is None:
        sample.wait[1] = perf_counter()
    ensure_journal_visible(CLIENT)
    attempt = f" attempt={sample.attempt}" if transport else ""
    CLIENT.info("identity_rpc_client method=%s%s%s product=%s stage=%s cache=%s",
                sample.method, transport, attempt, sample.product, sample.stage, sample.cache)


def cache_hit(method, product_id, payload=None):
    """``payload`` is what the lookup would have sent; it only tells equal questions apart."""
    finish(begin(method, "hit", product_id=product_id, payload=payload))


class _ObservedCall:
    def __init__(self, method, cache, **options):
        self.method = method
        self.cache = cache
        self.options = options

    def __enter__(self):
        self.sample = begin(self.method, self.cache, **self.options)

    def __exit__(self, exc_type, exc, traceback):
        finish(self.sample)
        return False


def joined(method, product_id, payload=None):
    return _ObservedCall(method, "join", product_id=product_id, payload=payload)


def native_attempt(binding, method, payload):
    # HTTPS already records every POST. Native bindings expose no HTTP fields.
    if getattr(type(binding), "journals_identity_attempts", False):
        return nullcontext()
    return _ObservedCall(method, "sent", payload=payload)
