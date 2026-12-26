"""Bounded request telemetry for the Business 62 Worker (#1975).

Why this exists
---------------
Before #1975 the B62 Worker had a richly instrumented ``/health`` (binding and
readiness truth) but **zero per-request observability**: no request identifier,
no latency signal, no error-rate signal, and no structured log channel. Any
"monitoring" question ("is it slow?", "is it erroring?") was unanswerable
without attaching a debugger to a live isolate.

Why not Prometheus / Grafana
----------------------------
Cloudflare Workers execute in many short-lived isolates with no shared memory
and no scrape target. An in-process counter is therefore a *sample of one
isolate*, never a fleet-wide rate; a ``/metrics`` endpoint returning such
counters would look authoritative while being silently wrong. Standing up a
Prometheus server or a Grafana board would also require external provisioning
that this change is not allowed to perform.

The minimum-viable improvement that fits the current stack is therefore:

* emit **one structured event per request** (latency is measured locally and is
  exact; count and error-rate are derived downstream),
* leave aggregation, alerting and dashboards to the log pipeline that
  Cloudflare already provides (``wrangler tail`` / Workers Logs / Logpush),

and deliberately **not** introduce in-process counters or a scrape endpoint.

Evidence boundary
-----------------
An emitted event is bounded evidence. It may never contain request material:
no query string, no headers, no cookies, no body, no client address, no tenant
or user identifier. Path data is reduced to the matched **route template**, so
document ids / project ids / conversation ids never enter the log line. Client
supplied identifiers are accepted only when they match a conservative charset,
which also removes newline-injection into the log stream.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from contextvars import ContextVar
from collections.abc import Awaitable, Callable, MutableMapping
from datetime import datetime, timezone
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.routing import Match, Route
from .identity_call_map import identity_request
from .request_timing import start_timing, reset_timing, record_duration
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

SERVICE_NAME = "padiem-chat"
REQUEST_ID_HEADER = "X-Request-Id"
EVENT_NAME = "http_request"

# Emitted for paths that do not match a declared API Route (static assets and
# unknown paths). A single bounded label keeps log cardinality flat.
UNMATCHED_ROUTE = "<unmatched>"

OUTCOME_OK = "ok"
OUTCOME_CLIENT_ERROR = "client_error"
OUTCOME_SERVER_ERROR = "server_error"

_REQUEST_ID_PREFIX = "req_"
_REQUEST_ID_BODY_LENGTH = 24
_REQUEST_ID_MIN_LENGTH = 8
_REQUEST_ID_MAX_LENGTH = 64
# Conservative charset: alphanumeric plus a small separator set. It excludes
# whitespace and control characters, so a client-supplied value can never break
# the single-line event shape.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")

# #5015: a refused request already names its exact branch in the response body.
# Retain only that one bounded identifier on the request event, so a repeated
# 503 can be attributed without re-running the turn. The body itself is never
# kept: it is read once, capped, and discarded before the event is built.
_REFUSAL_BODY_MAX_BYTES = 2048
_REFUSAL_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")

LoggerEmitter = Callable[[dict[str, object]], None]

_LOGGER = logging.getLogger("padiem_chat.request")
_LOGGER.setLevel(logging.INFO)
# Keep the event stream off the root logger so this module never reconfigures
# logging for the rest of the Worker.
_LOGGER.propagate = False
if not _LOGGER.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _LOGGER.addHandler(_handler)


def new_request_id() -> str:
    return f"{_REQUEST_ID_PREFIX}{uuid.uuid4().hex[:_REQUEST_ID_BODY_LENGTH]}"


def is_safe_request_id(value: Any) -> bool:
    """Accept a client-supplied request id only when it is bounded and inert."""
    if not isinstance(value, str):
        return False
    if len(value) < _REQUEST_ID_MIN_LENGTH or len(value) > _REQUEST_ID_MAX_LENGTH:
        return False
    return bool(_REQUEST_ID_RE.fullmatch(value))


def refusal_code_from_body(body: bytes | bytearray) -> str | None:
    """The response's own bounded refusal identifier, or ``None`` (#5015).

    A Chat refusal already answers with ``{"error": {"code": "..."}}``. Only
    that identifier crosses this boundary: the message, any nested detail and
    every other field in the body stay in the response. An unrecognized,
    unbounded or non-text code is dropped rather than truncated.
    """
    if not isinstance(body, (bytes, bytearray)) or not body:
        return None
    if len(body) > _REFUSAL_BODY_MAX_BYTES:
        return None
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    error = payload.get("error")
    if not isinstance(error, dict):
        return None
    code = error.get("code")
    if isinstance(code, str) and _REFUSAL_CODE_RE.fullmatch(code):
        return code
    return None


def _retryable_application_error(body: bytes) -> bool:
    """Recognize only the explicit application-level retryable error envelope."""
    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return False
    if not isinstance(payload, dict) or payload.get("ok") is not False:
        return False
    error = payload.get("error")
    return isinstance(error, dict) and error.get("retryable") is True


def classify_outcome(status_code: int) -> str:
    """Collapse a status code into the three outcomes an alert rule needs."""
    if status_code < 400:
        return OUTCOME_OK
    if status_code < 500:
        return OUTCOME_CLIENT_ERROR
    return OUTCOME_SERVER_ERROR


def resolve_route_template(app: Any, scope: MutableMapping[str, Any]) -> str:
    """Return the matched route template, never the raw request path.

    Only declared ``Route`` objects are considered. The catch-all static
    ``Mount`` is intentionally skipped so asset traffic and unknown paths both
    collapse to :data:`UNMATCHED_ROUTE` instead of leaking a raw path.
    """
    routes = getattr(app, "routes", None)
    if not routes:
        return UNMATCHED_ROUTE

    partial_template: str | None = None
    for route in routes:
        if not isinstance(route, Route):
            continue
        try:
            match, _ = route.matches(scope)
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="request_telemetry",
                stage="resolve_route_template", exc=exc)
            continue
        if match is Match.FULL:
            path = getattr(route, "path", None)
            return path if isinstance(path, str) and path else UNMATCHED_ROUTE
        if match is Match.PARTIAL and partial_template is None:
            path = getattr(route, "path", None)
            if isinstance(path, str) and path:
                partial_template = path
    return partial_template or UNMATCHED_ROUTE


def classify_product(route: str) -> str:
    # No user/tenant/model values, only fixed template prefix.
    if route.startswith("/api/claw"):
        return "claw"
    if route.startswith("/api/b66"):
        return "b66"
    if route.startswith("/api/chat"):
        return "chat"
    return "other"


def _journal_timings(timings: dict[str, float]) -> dict[str, float]:
    """엔진을 부르지 않은 요청은 p01 키를 생략한다(0으로 채우지 않는다).

    p01은 엔진 호출 구간만 남긴다. 값이 0이면 '엔진 호출 없음'과 '즉시 끝난
    호출'을 구분할 수 없으므로, 엔진을 호출하지 않은 요청의 http_request
    이벤트에서는 p01 키 자체를 생략한다.
    """
    if timings.get("p01"):
        return timings
    return {key: value for key, value in timings.items() if key != "p01"}


def build_request_event(
    *,
    request_id: str,
    request_id_source: str,
    method: str,
    route: str,
    status: int,
    duration_ms: float,
    service: str = SERVICE_NAME,
    occurred_at: datetime | None = None,
    error_code: str | None = None,
    timings_ms: dict[str, float] | None = None,
    application_server_error: bool = False,
) -> dict[str, object]:
    """Build the single bounded event emitted per request."""
    moment = occurred_at or datetime.now(timezone.utc)
    event: dict[str, object] = {
        "event": EVENT_NAME,
        "service": service,
        "ts": moment.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "request_id": request_id,
        "request_id_source": request_id_source,
        "method": method,
        "route": route,
        "product": classify_product(route),
        "status": status,
        "duration_ms": duration_ms,
        "outcome": OUTCOME_SERVER_ERROR if application_server_error else classify_outcome(status),
    }
    if timings_ms is not None:
        event['timings_ms'] = _journal_timings(timings_ms)
    # Only a refused request carries the code, and only when it is the bounded
    # identifier shape. A successful request never gains an empty field.
    if (status >= 400 or application_server_error) and isinstance(error_code, str) and _REFUSAL_CODE_RE.fullmatch(error_code):
        event["error_code"] = error_code
    return event


def default_emitter(event: dict[str, object]) -> None:
    """Write the event as one line of JSON on the Worker log channel."""
    _LOGGER.info(json.dumps(event, separators=(",", ":"), sort_keys=True))


# PADIEM_CORRELATED_STAGE_TELEMETRY_261016
# Never record request text, headers, auth, IP, customer IDs or paths.
# Context propagation lets Chat/Claw/B66 B14 stage events share the same
# opaque request id as the already-existing HTTP middleware event.
_CURRENT_REQUEST_ID: ContextVar[str | None] = ContextVar("padiem_trace_id", default=None)
_CURRENT_STAGE_EVENTS: ContextVar[list[dict[str, object]] | None] = ContextVar(
    "padiem_stage_events", default=None
)
# PADIEM_BACKGROUND_GRAFANA_SCHEDULER: set only for the active Worker invocation.
# Do not capture a first request's self.ctx in a process-wide ASGI singleton.
_CURRENT_EXPORT_SCHEDULER: ContextVar[Callable[[Awaitable[None]], None] | None] = (
    ContextVar("padiem_export_scheduler", default=None)
)


#: The Starlette application serving the current request. Set by the telemetry
#: layer so a route helper called without the request object can still reach the
#: app state it was composed with (#7543 5단계). Holds an application reference
#: only, never request content, headers or identity.
_CURRENT_APP: ContextVar[Any] = ContextVar("padiem_request_app", default=None)


def current_app() -> Any:
    return _CURRENT_APP.get()


#: Answers one request reads once and reuses until it ends (#10034). The telemetry
#: layer opens an empty holder for each HTTP request and drops it when the request
#: ends, so nothing in it outlives the request or reaches another one. The holder
#: is created before the route runs: every task the request starts sees the same
#: object. Outside a request (a scheduled run, a helper called directly) there is
#: no holder and nothing is reused.
_CURRENT_REQUEST_VALUES: ContextVar[dict[Any, Any] | None] = ContextVar(
    "padiem_request_values", default=None
)


def current_request_values() -> dict[Any, Any] | None:
    return _CURRENT_REQUEST_VALUES.get()


def install_export_scheduler(scheduler: Callable[[Awaitable[None]], None]):
    return _CURRENT_EXPORT_SCHEDULER.set(scheduler)


def reset_export_scheduler(token) -> None:
    _CURRENT_EXPORT_SCHEDULER.reset(token)


def background_scheduler() -> Callable[[Awaitable[None]], None] | None:
    """What keeps work alive after this request ends, or None on a host that needs no help."""
    return _CURRENT_EXPORT_SCHEDULER.get()


_SAFE_STAGE = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:-]{0,119}$")


def current_request_id() -> str | None:
    return _CURRENT_REQUEST_ID.get()


# Fixed-string B14 ledger attribution for the calling surface ("chat" /
# "claw" / "b66"), derived from the matched route template by the telemetry
# middleware. The B14 client stamps it as ``x-padiem-product``; it never
# carries a user identifier or request content. Outside a traced request it
# stays None and no product header is sent (the ledger's "unknown").
_CURRENT_PRODUCT: ContextVar[str | None] = ContextVar(
    "padiem_b14_product", default=None
)
_PRODUCT_HEADERS = frozenset({"chat", "claw", "b66"})


def current_product() -> str | None:
    return _CURRENT_PRODUCT.get()


def set_current_product(value: str | None):
    return _CURRENT_PRODUCT.set(value if value in _PRODUCT_HEADERS else None)


def reset_current_product(token) -> None:
    _CURRENT_PRODUCT.reset(token)


def _safe_label(value: Any, *, fallback: str = "unknown") -> str:
    return value if isinstance(value, str) and _SAFE_VALUE.fullmatch(value) else fallback


def build_stage_event(
    *, request_id: str, stage: str, outcome: str, duration_ms: float,
    code: str | None = None, model: str | None = None,
    provider: str | None = None, b14_request_id: str | None = None,
) -> dict[str, object]:
    """Bounded diagnostic projection; never pass arbitrary exception messages."""
    if not is_safe_request_id(request_id):
        raise ValueError("UNSAFE_TRACE_ID")
    if not _SAFE_STAGE.fullmatch(stage):
        raise ValueError("UNSAFE_STAGE")
    if outcome not in ("ok", "error"):
        raise ValueError("UNSAFE_OUTCOME")
    return {
        "event": "ai_stage",
        "service": SERVICE_NAME,
        "request_id": request_id,
        "stage": stage,
        "outcome": outcome,
        "duration_ms": round(max(0.0, float(duration_ms)), 2),
        "code": _safe_label(code) if code else None,
        "model": _safe_label(model) if model else None,
        "provider": _safe_label(provider) if provider else None,
        "b14_request_id": _safe_label(b14_request_id) if b14_request_id else None,
    }


def emit_stage_event(*, stage: str, outcome: str, duration_ms: float,
                     code: str | None = None, model: str | None = None,
                     provider: str | None = None,
                     b14_request_id: str | None = None) -> None:
    """Emit when inside a traced HTTP request; never fail model execution."""
    # Reuse the existing completed/stream B14 boundary timers. First-delta
    # latency is a subset and must not be added a second time.
    if stage in {'b14.complete', 'b14.stream'}:
        record_duration('b14', duration_ms)
    request_id = current_request_id()
    if request_id is None:
        return
    try:
        event = build_stage_event(
            request_id=request_id, stage=stage, outcome=outcome,
            duration_ms=duration_ms, code=code, model=model,
            provider=provider, b14_request_id=b14_request_id,
        )
        pending = _CURRENT_STAGE_EVENTS.get()
        if pending is not None and len(pending) < 10:
            pending.append(event)
        # Before external ingestion is configured, retain ONLY failing stage
        # evidence on the existing log channel to minimize Cloudflare events.
        if outcome == "error":
            default_emitter(event)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="request_telemetry",
            stage="emit_stage_event", exc=exc)
        pass


def stage_events() -> list[dict[str, object]]:
    """The bounded stage events already recorded for this request."""
    return list(_CURRENT_STAGE_EVENTS.get() or [])


TURN_STAGE = "turn.summary"
_TURN_INT_METRICS = frozenset({
    "evidence_count", "evidence_chars", "input_chars", "history_turns",
    "b14_attempts", "first_byte_ms",
})
_TURN_TEXT_METRICS = frozenset({"tier", "conversation", "result", "pc_first_decision", "ended_by", "extra_round"})


def _bounded_metric(name: str, value: object) -> object:
    """Closed projection: ints stay non-negative, labels keep their shape."""
    if name == "web_search":
        return value if isinstance(value, bool) else None
    if name in _TURN_INT_METRICS:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        number = int(value)
        return min(max(number, 0), 10 ** 9) if number == number else None
    if name in _TURN_TEXT_METRICS:
        return value if isinstance(value, str) and _SAFE_VALUE.fullmatch(value) else None
    return None


def emit_turn_summary(*, duration_ms: float, metrics: dict[str, object],
                      code: str | None = None) -> None:
    """One aggregated line per answered turn: the numbers, never the text.

    The event keeps the existing ``ai_stage`` contract; the turn's own counts
    ride in one bounded ``metrics`` object. No prompt, answer, path or account
    value can enter it: every key is allowlisted and every value is bounded.
    """
    request_id = current_request_id()
    if request_id is None:
        return
    try:
        event = build_stage_event(
            request_id=request_id, stage=TURN_STAGE,
            outcome="error" if code else "ok", duration_ms=duration_ms, code=code,
        )
        # Allowlist only: a key the contract does not name never rides along.
        event["metrics"] = {
            name: _bounded_metric(name, value)
            for name, value in metrics.items()
            if name in _TURN_INT_METRICS or name in _TURN_TEXT_METRICS
            or name == "web_search"
        }
        default_emitter(event)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="request_telemetry",
            stage="emit_turn_summary", exc=exc)
        pass


class RequestTelemetryMiddleware:
    """Emit one bounded structured event per HTTP request.

    Implemented as raw ASGI (not ``BaseHTTPMiddleware``) so streaming responses
    are untouched and the added latency is a single timer.
    """

    def __init__(
        self,
        app: Any,
        *,
        service: str = SERVICE_NAME,
        emitter: LoggerEmitter | None = None,
        exporter: Callable[[list[dict[str, object]]], Awaitable[None]] | None = None,
    ) -> None:
        self.app = app
        self.service = service
        self.emitter = emitter or default_emitter
        self.exporter = exporter

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        raw_headers = scope.get("headers") or ()
        incoming = _header_value(raw_headers, b"x-request-id")
        if is_safe_request_id(incoming):
            request_id = incoming
            request_id_source = "client"
        else:
            request_id = new_request_id()
            request_id_source = "generated"

        scope["request_id"] = request_id
        app_context_token = _CURRENT_APP.set(scope.get("app"))
        trace_context_token = _CURRENT_REQUEST_ID.set(request_id)
        stage_context_token = _CURRENT_STAGE_EVENTS.set([])
        request_values_token = _CURRENT_REQUEST_VALUES.set({})
        product_context_token = set_current_product(
            classify_product(resolve_route_template(scope.get("app"), scope))
        )
        request_timing, timing_token = start_timing()

        status_holder: dict[str, int] = {}
        # #5015: a refusal body is read once, capped, and discarded. The bytes
        # are passed through untouched; nothing here changes the response.
        refusal_body: list[bytes] = []
        refusal_bytes = 0
        refusal_overflow = False

        async def send_with_request_id(message: dict[str, Any]) -> None:
            nonlocal refusal_bytes, refusal_overflow
            if message.get("type") == "http.response.start":
                status = message.get("status")
                if isinstance(status, int):
                    status_holder["status"] = status
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
            elif message.get("type") == "http.response.body":
                chunk = message.get("body")
                current = status_holder.get("status", 0)
                if (
                    isinstance(current, int) and (current == 200 or current >= 400)
                    and isinstance(chunk, (bytes, bytearray))
                    and refusal_bytes < _REFUSAL_BODY_MAX_BYTES
                ):
                    remaining = _REFUSAL_BODY_MAX_BYTES - refusal_bytes
                    if len(chunk) > remaining:
                        refusal_overflow = True
                    piece = bytes(chunk[:remaining])
                    if piece:
                        refusal_body.append(piece)
                        refusal_bytes += len(piece)
                elif isinstance(chunk, (bytes, bytearray)) and chunk:
                    refusal_overflow = True
            await send(message)

        started = time.perf_counter()
        try:
            with identity_request(scope):
                await self.app(scope, receive, send_with_request_id)
        finally:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
            # No response start means the request failed before any status was
            # written; treat it as a server error rather than dropping the event.
            status = status_holder.get("status", 500)
            try:
                # GRAFANA_NONBLOCKING_EVENT_EXPORT_261016:
                # export only bounded HTTP/stage data on AI routes, never static
                # traffic, queries, headers, request body or raw exceptions.
                response_body = b"".join(refusal_body) if refusal_body and not refusal_overflow else b""
                error_code = refusal_code_from_body(response_body) if response_body else None
                application_server_error = (
                    status == 200
                    and error_code == "engine_execution_failed"
                    and _retryable_application_error(response_body)
                )
                http_event = build_request_event(
                    request_id=request_id,
                    request_id_source=request_id_source,
                    service=self.service,
                    method=str(scope.get("method") or ""),
                    route=resolve_route_template(scope.get("app"), scope),
                    status=status,
                    duration_ms=elapsed_ms,
                    timings_ms=request_timing.snapshot(),
                    error_code=error_code,
                    application_server_error=application_server_error,
                )
                self.emitter(http_event)
                if self.exporter is not None and (
                    http_event["route"].startswith(("/api/chat", "/api/claw", "/api/b66"))
                    or status >= 500
                ):
                    try:
                        stage_events = list(_CURRENT_STAGE_EVENTS.get() or [])
                        scheduler = _CURRENT_EXPORT_SCHEDULER.get()
                        if scheduler is not None:
                            # No remote I/O in the response's critical path.
                            # ctx.waitUntil owns this bounded background task.
                            async def _export() -> None:
                                try:
                                    await asyncio.wait_for(
                                        self.exporter([http_event] + stage_events),
                                        timeout=1.0,
                                    )
                                except Exception as exc:
                                    log_swallowed_failure(
                                        _LOG, event="request_telemetry",
                                        stage="http_export", exc=exc)

                            background = _export()
                            try:
                                scheduler(background)
                            except Exception:
                                background.close()
                    except Exception as exc:
                        # Remote telemetry failure MUST NOT change the response.
                        log_swallowed_failure(
                            _LOG, event="request_telemetry",
                            stage="http_export_schedule", exc=exc)
            except Exception as exc:
                # Telemetry must never turn a healthy request into a failure.
                log_swallowed_failure(
                    _LOG, event="request_telemetry",
                    stage="http_event_build", exc=exc)
            finally:
                reset_timing(timing_token)
                _CURRENT_REQUEST_VALUES.reset(request_values_token)
                _CURRENT_STAGE_EVENTS.reset(stage_context_token)
                _CURRENT_REQUEST_ID.reset(trace_context_token)
                _CURRENT_APP.reset(app_context_token)
                reset_current_product(product_context_token)


def _header_value(raw_headers: Any, name: bytes) -> str | None:
    try:
        for key, value in raw_headers:
            if key.lower() == name:
                return value.decode("latin-1")
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="request_telemetry",
            stage="_header_value", exc=exc)
        return None
    return None


__all__ = [
    "EVENT_NAME",
    "OUTCOME_CLIENT_ERROR",
    "OUTCOME_OK",
    "OUTCOME_SERVER_ERROR",
    "REQUEST_ID_HEADER",
    "UNMATCHED_ROUTE",
    "RequestTelemetryMiddleware",
    "build_request_event",
    "classify_outcome",
    "default_emitter",
    "current_app",
    "current_product",
    "current_request_id",
    "current_request_values",
    "reset_current_product",
    "set_current_product",
    "install_export_scheduler",
    "reset_export_scheduler",
    "background_scheduler",
    "build_stage_event",
    "emit_stage_event",
    "is_safe_request_id",
    "new_request_id",
    "resolve_route_template",
]
