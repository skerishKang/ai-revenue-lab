"""Generic platform-owned Provider call adapter for Business 14.

OpenAI-compatible chat completions for registered platform Providers. Providers
may use a server-owned secret or an explicitly keyless fixed route. The adapter
reads only the Provider spec passed to it and never accepts a caller-supplied
upstream origin or platform credential.

Security boundary
------------------
- platform secrets are read only from the Provider spec's own binding;
- keyless routes send no Authorization header and cannot borrow another key;
- fixed upstream origin from the spec (no arbitrary caller URL);
- redirects disabled; bounded per-phase timeouts; bounded response bytes;
- missing required secret fails closed with zero upstream calls;
- secret values are never logged, returned, or stored.

The request-carried credential lane (#5824 PR-3a) lives here too, beside the
transport guards it reuses. It accepts no platform credential and no
caller-chosen host: the key comes from the request body, the address comes from
``app.pilot.user_credential``'s fixed table, and the same byte/timeout/error
contract applies to both.
"""

from __future__ import annotations

from .conversation_policy import ConversationInputTooLong, WireDepth

from contextlib import aclosing
from dataclasses import replace

import json
import os
import logging
import re
import time
import uuid
from typing import Any, AsyncGenerator

import httpx

from .provider_http import finish_sse, lost_post_reply, provider_client

from app.pilot.malformed_diagnostics import malformed

from app.pilot.errors import (
    KiloFreeRateLimited,
    MalformedUpstreamResponse,
    PilotError,
    PilotNotConfigured,
    UpstreamAuthFailed,
    UpstreamBusyRateLimited,
    UpstreamClientError,
    UpstreamRateLimited,
    UpstreamResponseTooLarge,
    UpstreamServerError,
    UpstreamTimeout,
)
from app.pilot.sensenova_provider import is_transient_busy_429
from app.pilot.provider_timeout_diagnostics import log_provider_timeout, timeout_phase_of
from app.pilot.b14_timeout_policy import (
    ProviderAttemptTimeout,
    build_provider_http_timeout,
    iter_provider_response_bytes,
    send_provider_request,
)
from app.pilot.agnes_429_diagnostics import log_agnes_429
from app.pilot.exlab_429_diagnostics import log_exlab_429
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.owner_model_exclusions import (
    excluded_from_owner_customer_selection,
    free_candidate_excluded_from_execution,
)
from app.pilot.stream_types import (
    StreamEvent, StreamUsage, _pop_sse_frames, _parse_sse_frame, _usage_from_payload,
)
from app.pilot.platform_secrets import (
    CredentialSource,
    PlatformProviderSpec,
    get_platform_provider,
    register_platform_provider,
    resolve_secret,
)
from padiem_ai_core.conversation_bounds import (
    bound_conversation_history,
    estimate_input_tokens,
)
from padiem_ai_core.evidence_blocks import trim_evidence_text

from app.pilot.redaction import redact_sensitive
from app.pilot.stream_usage_option import (
    rejects_stream_usage_option,
    stream_options_payload,
    stream_usage_option_enabled,
)
from app.pilot.upstream_answer_contract import UpstreamEmptyAnswer, require_completed_text_answer
from app.pilot.user_credential import UserCredential

logger = logging.getLogger("korean-ai-platform.pilot.platform")

# Resource guards, never provider/model generation-token limits.
# Error bodies and individual SSE frames are bounded at 10MiB: what one frame may
# carry, not what a model may generate (#5734 stage 2).
MAX_RESPONSE_BYTES = 10 * 1024 * 1024
# A completed JSON response must be materialized as one dict for existing
# callers. 32MiB is the buffering window for a response body this platform holds
# whole in memory (1/4 of the Workers 128MiB isolate), not an output cutoff.
# Parsed JSON / response serialization can amplify memory; prefer SSE for
# genuinely unbounded free-form model text.
MAX_COMPLETED_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_ERROR_BODY_CHARS = 500


def _completed_response_cap() -> int | None:
    # The isolate budget does not apply to the loopback COM2 host. An operator
    # may set a positive byte limit; error bodies and SSE frames stay bounded.
    if os.environ.get("B14_HOST") not in ("127.0.0.1", "::1"):
        return MAX_COMPLETED_RESPONSE_BYTES
    name = "B14_COMPLETED_RESPONSE_MAX_BYTES"
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    if not raw.isascii() or not raw.isdecimal() or int(raw) < 1:
        raise ValueError(name + " must be a positive integer")
    return int(raw)

# All Providers share one phase policy. A Pyodide/Fetch ConnectTimeout
# label alone does not prove a native TCP handshake delay.

def _mock_response(model_id: str, upstream_model: str, provider: str) -> dict[str, Any]:
    """Clearly-labeled mock response (no upstream call)."""
    return {
        "id": f"b14mock_{uuid.uuid4().hex[:12]}",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": (
                        "이것은 Mock 응답입니다. 실제 Provider 호출 없음. "
                        f"요청하신 모델: {model_id} (upstream: {upstream_model})"
                    ),
                },
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        },
        "_mock": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


def _require_spec(platform_provider_id: str) -> PlatformProviderSpec:
    spec = get_platform_provider(platform_provider_id)
    if spec is None:
        raise PilotNotConfigured(
            f"platform provider '{platform_provider_id}' is not registered"
        )
    return spec


def _provider_mode() -> str:
    """Resolve the platform adapter provider mode.

    An explicitly-set ``B14_PROVIDER_MODE`` environment variable wins (tests and
    deployment scripts override it at runtime); otherwise the shared
    ``runtime_config`` singleton is authoritative so mock/live switches made
    through the config object also apply to platform-owned routes.
    """
    import os

    raw = os.environ.get("B14_PROVIDER_MODE", "").strip().lower()
    if raw in ("mock", "live"):
        return raw
    return runtime_config.provider_mode


def _request_headers(
    spec: PlatformProviderSpec,
    *,
    model_id: str = "",
) -> dict[str, str]:
    """Build the fixed Provider auth boundary without credential widening.

    Kilo's historical free lanes keep the shared keyless Provider spec. No
    model-scoped auth special-case exists: the retired Space Bunny lane
    supports no runtime execution and no runtime auth handling (owner final
    retirement decision, 2026-10-07). Callers cannot supply or override any
    credential mode.

    A Provider row's static ``extra_headers`` are applied here, which is what
    makes a new OpenAI-compatible Provider a registry entry instead of a Python
    module. The registry refuses any name that would replace the fixed
    Content-Type or Authorization header, so this merge cannot widen auth.
    """
    headers = {"Content-Type": "application/json"}
    for name, value in spec.extra_headers:
        headers[name] = value

    if spec.credential_source == CredentialSource.NONE:
        return headers
    if spec.credential_source == CredentialSource.PLATFORM_SECRET:
        secret = resolve_secret(spec)
        if not secret:
            if spec.provider_id == "kilo":
                return headers
            # Client-facing errors must not disclose provider identities or
            # internal credential binding names. The error code stays stable.
            raise PilotNotConfigured("Requested model credential is not configured.")
        headers["Authorization"] = f"Bearer {secret}"
        return headers
    raise PilotNotConfigured("Requested model credential configuration is unsupported.")


def _tokenharbor_safe_error_family(
    response: httpx.Response, error_body: bytes
) -> str:
    """Only classify allowlisted enum codes. Never log vendor-supplied strings."""
    if "application/json" not in response.headers.get("content-type", "").casefold():
        return "not_json"
    if len(error_body) > 4096:
        return "unclassified"
    try:
        payload = json.loads(error_body)
    except (ValueError, UnicodeError):
        return "unclassified"
    if not isinstance(payload, dict):
        return "unclassified"
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else payload.get("code")
    if not isinstance(code, str):
        return "unclassified"
    return {
        "invalid_api_key": "invalid_key",
        "invalid_key": "invalid_key",
        "permission_denied": "access_denied",
        "forbidden": "access_denied",
        "access_denied": "access_denied",
        "rate_limit_exceeded": "rate_limited",
        "too_many_failed_authentication_attempts": "rate_limited",
    }.get(code.casefold(), "unclassified")


def _log_tokenharbor_rejection(
    response: httpx.Response, request_headers: dict[str, str], error_body: bytes
) -> None:
    """Safe diagnostic for BOTH completed and streaming TokenHarbor requests."""
    if not (
        300 <= response.status_code < 400
        or response.status_code in (401, 403, 429)
    ):
        return
    # Shape is not proof that the secret equals the locally verified credential.
    credential_shape = (
        "expected"
        if re.fullmatch(
            r"Bearer thk_[A-Za-z0-9_-]{20,160}",
            request_headers.get("Authorization", ""),
        )
        else "unexpected"
    )
    media_type = response.headers.get("content-type", "").casefold()
    response_format = (
        "html" if "text/html" in media_type else
        "json" if "application/json" in media_type else "other"
    )
    # An HTML 403 without a challenge header can be a WAF block;
    # a JSON 403 also does not establish who originated the response.
    logger.warning(
        "tokenharbor_auth_diagnostic upstream_http_status=%d "
        "credential_shape=%s response_format=%s cf_challenge=%s "
        "error_family=%s",
        response.status_code,
        credential_shape,
        response_format,
        response.headers.get("cf-mitigated", "").casefold() == "challenge",
        _tokenharbor_safe_error_family(response, error_body),
    )


def _rejects_response_format(error_body: bytes | str | None) -> bool:
    """One retry signal: a rejection that names the response_format field.

    Only the field name is inspected, exactly like the stream_options and
    reasoning_effort safety paths below: the endpoint did not understand
    the request shape, so the same attempt is retried once without it.
    """
    if isinstance(error_body, bytes):
        text = error_body.decode("utf-8", "replace")
    elif isinstance(error_body, str):
        text = error_body
    else:
        return False
    return "response_format" in text.lower()


def _carry_retry_after(exc: PilotError, headers: Any) -> PilotError:
    """Attach the failed response's headers to the error (#9865).

    Only the names iteration happens here — the retry policy parses the
    value. The log-only diagnostic attribute matches the existing
    ``timeout_phase``/``_go_vendor_diagnostic`` pattern: it never reaches a
    response body.
    """
    exc.retry_after_headers = headers
    return exc


# #10054: machine error codes an upstream uses to say the account cannot pay
# now. Only these bounded code fields are read, never the free-form message.
_INSUFFICIENT_QUOTA_CODES = frozenset({
    "insufficient_quota",
    "insufficient_balance",
    "insufficient_credits",
    "quota_exceeded",
})


def _error_payload(body: str | bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (ValueError, TypeError, RecursionError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _declares_insufficient_quota(payload: dict[str, Any]) -> bool:
    """Whether an upstream error body declares the account cannot serve now.

    Match a string ``error`` against the known codes, or check ``type`` and
    ``code`` on the error envelope and at the top level. Never scan messages.
    """
    error = payload.get("error")
    candidates: list[Any] = []
    if isinstance(error, str):
        candidates.append(error)
    elif isinstance(error, dict):
        candidates.extend((error.get("type"), error.get("code")))
    candidates.extend((payload.get("type"), payload.get("code")))
    return any(
        isinstance(value, str) and value.strip().casefold() in _INSUFFICIENT_QUOTA_CODES
        for value in candidates
    )


def _client_rejection(status: int, body: str | bytes) -> UpstreamClientError:
    """Never infer replay permission from the HTTP status alone."""
    payload = _error_payload(body)
    if _declares_insufficient_quota(payload):
        return UpstreamClientError(status, reason="upstream_insufficient_quota")
    error = payload.get("error", payload)
    if isinstance(error, dict):
        readable = any(isinstance(error.get(key), str) and error[key].strip()
                       for key in ("type", "code", "message"))
    else:
        readable = isinstance(error, str) and bool(error.strip())
    return UpstreamClientError(status, request_rejected=status in (400, 413) and readable)


def _raise_upstream_error(
    status: int, provider_id: str = "", body_text: str = "", *, model_id: str = "unknown",
    headers: Any = None,
) -> None:
    if status in (401, 403):
        if provider_id == "tokenharbor":
            # #6828: this message is returned to the caller as error.message,
            # so it names no Provider. The Provider id stays in the log line
            # that records the upstream status.
            raise _carry_retry_after(UpstreamAuthFailed(
                "상위 인증이 거부되었습니다. "
                "B14 서버 측 공급업체 인증 및 접근 정책을 확인하십시오."
            ), headers)
        raise _carry_retry_after(UpstreamAuthFailed(), headers)
    if status == 429:
        if provider_id == "kilo":
            raise _carry_retry_after(KiloFreeRateLimited(), headers)
        # #2003 SenseNova normalization: the gateway answers capacity
        # pressure with 429 rate_limit_error "Server is busy" (measured
        # 2026-09-06). Unlike an hourly quota this is transient, so it maps
        # to the retryable busy class (UpstreamTimeout-equivalent:
        # retryable=True, 429) and #1988's same-route retry absorbs it.
        # The engine keeps seeing a retryable upstream_* code (#1947 path).
        if provider_id == "sensenova" and is_transient_busy_429(body_text):
            raise _carry_retry_after(UpstreamBusyRateLimited(), headers)
        raise _carry_retry_after(UpstreamRateLimited(), headers)
    # #10054: HTTP 402, and any other 4xx whose body declares insufficient
    # quota, means this provider cannot serve the request right now (its
    # account balance/quota is exhausted), not that the request is invalid.
    # It travels as an UpstreamClientError reason the fallback policy allows,
    # the same way 429 already advances, while the public code and status stay
    # the existing 502 upstream_client_error mapping.
    if 400 <= status < 500:
        raise _carry_retry_after(_client_rejection(status, body_text), headers)
    if 500 <= status < 600:
        raise _carry_retry_after(UpstreamServerError(), headers)
    if 300 <= status < 500:
        raise _carry_retry_after(UpstreamClientError(status), headers)
    raise _carry_retry_after(malformed("unexpected_http_status", provider=provider_id, model=model_id, path="http_status"), headers)


def _require_owner_allowed_live_model(
    model_id: str, upstream_model: str, platform_provider_id: str
) -> None:
    """Last pre-network gate, even for callers that bypass Router Core.

    Both the public exact ID and fixed upstream/provider tuple are checked.
    A benign-looking model ID must not disguise an excluded upstream route.
    Historical direct Poolside (distinct from Kilo Laguna) is not inferred
    excluded or approved by this function.
    """
    # TokenHarbor's credential can access paid routes too. The owner approved
    # only the DeepSeek free upstream ID, so guard the final pre-network adapter
    # boundary even when a caller bypasses catalog/router validation.
    if platform_provider_id == "tokenharbor":
        allowed_pairs = {
            "tokenharbor/deepseek-v4.1-flash:free": "deepseek-v4.1-flash:free",
        }
        if allowed_pairs.get(model_id) != upstream_model:
            raise PilotNotConfigured("TokenHarbor route is not an owner-approved free model.")

    upstream = upstream_model.strip().casefold()
    owner_excluded_upstream = (
        "nemotron" in upstream
        or ("poolside" in upstream and "laguna" in upstream
            and platform_provider_id == "kilo")
        or ("qwen" in upstream and platform_provider_id == "b-ai")
        or "motif-3" in upstream
        or "gpt-5.6-luna" in upstream
        or excluded_from_owner_customer_selection(upstream_model)
    )
    if excluded_from_owner_customer_selection(model_id) or owner_excluded_upstream:
        raise PilotNotConfigured(
            "OWNER가 제외한 모델은 이 실행 경로에서 사용할 수 없습니다."
        )


def _require_free_candidate_excluded(
    model_id: str, upstream_model: str, platform_provider_id: str
) -> None:
    """#2505: an excluded free candidate never reaches a provider network call.

    The check runs before every provider branch, including the provider that
    returns before the owner-exclusion gate below. A directly supplied model
    id and a bypassed resolver answer are refused the same way, and another
    provider's free model keeps its own owner-approved status.
    """
    if free_candidate_excluded_from_execution(
        model_id,
        upstream_model=upstream_model,
        platform_provider_id=platform_provider_id,
    ):
        raise PilotNotConfigured(
            "제외된 무료 모델은 이 실행 경로에서 사용할 수 없습니다."
        )


async def _read_bounded_body(
    response: httpx.Response,
    *,
    cap: int | None = MAX_RESPONSE_BYTES,
    started_at: float | None = None,
) -> bytes:
    """Collect a completed response body with a pre-decode byte cap (#4379).

    Byte resource guard, not a model output ceiling: healthy answers under the
    cap decode exactly as before. A declared Content-Length over the cap is
    rejected before any body byte is pulled; otherwise each chunk is checked
    BEFORE appending, so an oversized chunk is not copied into this helper's
    accumulator. Upstream decoding and total Worker memory are outside this
    bound. Raises UpstreamResponseTooLarge (callers must not retry it).
    """
    declared = response.headers.get("content-length")
    if declared is not None:
        try:
            if cap is not None and int(declared.strip()) > cap:
                raise UpstreamResponseTooLarge(cap)
        except ValueError:
            pass  # untrusted header; enforce on actual bytes instead
    buf = bytearray()
    async for chunk in iter_provider_response_bytes(
        response, started_at=started_at if started_at is not None else time.monotonic(),
    ):
        if cap is not None and len(chunk) > cap - len(buf):
            raise UpstreamResponseTooLarge(cap)
        buf += chunk
    return bytes(buf)


async def _read_error_body(response: httpx.Response, *, started_at: float) -> bytes:
    """Classify before an option or wire fallback can consume a refusal."""
    if response.status_code not in (400, 413):
        return await _read_bounded_body(response, started_at=started_at)
    try:
        raw = await _read_bounded_body(response, started_at=started_at)
    except (httpx.RequestError, httpx.StreamError):
        # A partial error is neither a fresh connection failure nor a request
        # rejection. Keep the status mapping without retrying this candidate.
        raise _carry_retry_after(UpstreamClientError(response.status_code), response.headers) from None
    error = _client_rejection(response.status_code, raw)
    if not error.request_rejected:
        raise _carry_retry_after(error, response.headers)
    return raw


async def _read_rejected_body(response: httpx.Response, *, started_at: float) -> bytes:
    async with aclosing(response):
        return await _read_error_body(response, started_at=started_at)


_SENSITIVE_ERROR_FIELDS = (
    "key", "token", "secret", "password", "credential", "authorization",
    "auth", "cookie", "session",
)
_SENSITIVE_ERROR_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_ -]?key|access[_ -]?token|refresh[_ -]?token|"
    r"authorization|password|secret|credential|token)\b[\"']?(\s*[:=]\s*)"
    r"(?:\"[^\"\\]*\"|'[^'\\]*'|[^\s,;}]+)"
)
_JWT_VALUE = re.compile(
    r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)
_OPAQUE_LONG_VALUE = re.compile(r"\b[A-Za-z0-9_-]{32,}\b")


def _safe_provider_error_summary(
    body: bytes, *, provider_id: str, status: int,
) -> str:
    """Return a bounded provider error excerpt with common credentials masked."""
    if status in (400, 413) or provider_id == "tokenharbor" or (
        status == 429 and provider_id in {"agnes-ai", "experiential"}
    ):
        # These routes have established body-blind diagnostics; their safe
        # metadata classifiers already emit the allowed error summary.
        return "[omitted by diagnostic policy]"
    raw = body.decode("utf-8", "replace")

    def scrub_text(value: str) -> str:
        value = redact_sensitive(value)
        value = _SENSITIVE_ERROR_ASSIGNMENT.sub(r"\1\2[REDACTED]", value)
        value = _JWT_VALUE.sub("[REDACTED]", value)
        return _OPAQUE_LONG_VALUE.sub("[REDACTED]", value)

    def scrub(value: Any, key: str = "") -> Any:
        normalized_key = key.casefold()
        if any(part in normalized_key for part in _SENSITIVE_ERROR_FIELDS):
            return "[REDACTED]"
        if isinstance(value, dict):
            return {str(name): scrub(item, str(name)) for name, item in value.items()}
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, str):
            return scrub_text(value)
        return value

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        summary = scrub_text(raw)
    else:
        summary = json.dumps(scrub(parsed), ensure_ascii=False, separators=(",", ":"))
    return summary[:200]


def _signature_as_extra_content(entry: dict[str, Any]) -> dict[str, Any]:
    """Move B14's canonical ``signature`` onto Google's compatible field.

    The same opaque token travels at ``extra_content.google.thought_signature``
    whether it belongs to a tool call or to the assistant turn's own answer
    text. The caller's object is never mutated.
    """

    clean = {key: value for key, value in entry.items() if key != "signature"}
    extra = clean.get("extra_content")
    extra = dict(extra) if isinstance(extra, dict) else {}
    google = extra.get("google")
    google = dict(google) if isinstance(google, dict) else {}
    google["thought_signature"] = entry["signature"]
    extra["google"] = google
    clean["extra_content"] = extra
    return clean


def _openai_compatible_messages(
    messages: list[dict[str, Any]], platform_provider_id: str,
) -> list[dict[str, Any]]:
    """Project B14's opaque signature onto an OpenAI-compatible wire.

    B14's canonical field is ``signature`` (#4727), carried on a tool call and
    on the assistant turn that answered with text. Google's compatible endpoint
    expects the same value at ``extra_content.google.thought_signature``; every
    other provider never saw this field and receives the exact message it
    received before it existed. A call or turn without a signature keeps its
    shape, and an unsigned message is passed through as the same object.
    """

    def project(entry: dict[str, Any]) -> dict[str, Any]:
        if platform_provider_id == "google":
            return _signature_as_extra_content(entry)
        return {key: value for key, value in entry.items() if key != "signature"}

    projected: list[dict[str, Any]] = []
    for message in messages:
        if not isinstance(message, dict):
            projected.append(message)
            continue
        if message.get("role") == "tool" and "execution" in message:
            # A compatible tool message has no outcome field, so the executor's
            # status stays inside B14 and the provider receives the text its own
            # schema allows. The native wire is the lane that carries it.
            message = {
                key: value for key, value in message.items() if key != "execution"
            }
        calls = message.get("tool_calls")
        if isinstance(calls, list) and any(
            isinstance(call, dict) and "signature" in call for call in calls
        ):
            message = {
                **message,
                "tool_calls": [
                    project(call) if isinstance(call, dict) else call
                    for call in calls
                ],
            }
        if "signature" in message:
            message = project(message)
        projected.append(message)
    return projected


class _CompatibleToolCollector:
    """Assemble bounded function-call fragments on the compatible fallback."""

    def __init__(self, tools, choice, model_id, provider="google"):
        self.model_id = model_id
        self.provider = provider
        self.names = {tool["function"]["name"] for tool in tools}
        if choice == "none":
            self.names = set()
        elif isinstance(choice, dict):
            self.names = {choice["function"]["name"]}
        self.parts = {}
        self.finished = False

    def consume(self, frame, event):
        from .stream_types import StreamEvent, StreamToolCall
        from .tool_channel import (
            MAX_TOOL_ARGUMENT_CHARS, MAX_TOOL_CALLS, InvalidToolDeclaration,
            validate_tool_calls,
        )

        def fail(reason):
            return malformed(reason, provider=self.provider, model=self.model_id, path="stream")

        data = "\n".join(
            line[5:].lstrip(" ") for line in frame.decode("utf-8").splitlines()
            if line.startswith("data:")
        ).strip()
        if data and data != "[DONE]":
            payload = json.loads(data)
            choices = payload.get("choices", [])
            delta = choices[0].get("delta", {}) if choices else {}
            chunks = delta.get("tool_calls", []) if isinstance(delta, dict) else []
            if not isinstance(chunks, list) or (self.finished and chunks):
                raise fail("invalid_tool_fragments")
            for chunk in chunks:
                if not isinstance(chunk, dict):
                    raise fail("invalid_tool_fragment")
                index = chunk.get("index")
                if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < MAX_TOOL_CALLS:
                    raise fail("invalid_tool_index")
                part = self.parts.setdefault(index, {"id": None, "name": "", "arguments": "", "signature": None})
                call_id = chunk.get("id")
                if call_id is not None:
                    if not isinstance(call_id, str) or (part["id"] is not None and part["id"] != call_id):
                        raise fail("invalid_tool_id")
                    part["id"] = call_id
                if chunk.get("type", "function") != "function":
                    raise fail("invalid_tool_type")
                function = chunk.get("function") or {}
                if not isinstance(function, dict):
                    raise fail("invalid_tool_function")
                for name in ("name", "arguments"):
                    value = function.get(name)
                    if value is not None:
                        if not isinstance(value, str):
                            raise fail("invalid_tool_fragment")
                        part[name] += value
                if len(part["name"]) > 128 or len(part["arguments"]) > MAX_TOOL_ARGUMENT_CHARS:
                    raise fail("tool_fragment_too_large")
                extra = chunk.get("extra_content")
                if isinstance(extra, dict) and isinstance(extra.get("google"), dict):
                    signature = extra["google"].get("thought_signature")
                    if signature is not None:
                        part["signature"] = signature

        if event is None or (not event.done and event.finish_reason != "tool_calls"):
            return []
        if self.finished:
            return []
        self.finished = True
        if event.finish_reason == "tool_calls" and not self.parts:
            raise fail("missing_tool_calls")
        if self.parts and (event.done or event.finish_reason != "tool_calls"):
            raise fail("incomplete_tool_calls")
        if list(sorted(self.parts)) != list(range(len(self.parts))):
            raise fail("invalid_tool_indexes")
        result, ids = [], set()
        for index, part in sorted(self.parts.items()):
            try:
                calls = validate_tool_calls([{"id": part["id"], "type": "function",
                    "function": {"name": part["name"], "arguments": part["arguments"]},
                    **({"signature": part["signature"]} if part["signature"] is not None else {})}], 0)
                call = calls[0]
                if call["function"]["name"] not in self.names or call["id"] in ids:
                    raise ValueError("undeclared or duplicate tool call")
                ids.add(call["id"])
                result.append(StreamEvent(tool_call=StreamToolCall(
                    call["id"], call["function"]["name"], call["function"]["arguments"],
                    index, signature=call.get("signature"),
                )))
            except (InvalidToolDeclaration, ValueError, TypeError):
                raise fail("invalid_tool_call") from None
        return result


def _canonicalize_google_compat_signatures(response_data: dict[str, Any], *, model_id="unknown") -> None:
    """Move a Google compatible response's signature onto B14's own field."""

    from app.pilot.tool_channel import MAX_TOOL_SIGNATURE_CHARS

    def canonical(entry: Any) -> None:
        """One message or one tool call: provider field in, canonical field out."""

        if not isinstance(entry, dict):
            return
        extra = entry.get("extra_content")
        google = extra.get("google") if isinstance(extra, dict) else None
        if not isinstance(google, dict) or "thought_signature" not in google:
            return
        signature = google.pop("thought_signature")
        if (
            not isinstance(signature, str)
            or not signature.strip()
            or len(signature) > MAX_TOOL_SIGNATURE_CHARS
        ):
            raise malformed("invalid_signature", response_data, provider="google", model=model_id, path="completed")
        entry["signature"] = signature
        if not google:
            extra.pop("google", None)
        if not extra:
            entry.pop("extra_content", None)

    choices = response_data.get("choices")
    if not isinstance(choices, list):
        return
    for choice in choices:
        message = choice.get("message") if isinstance(choice, dict) else None
        if not isinstance(message, dict):
            continue
        # The turn's own answer text can carry the token, not only its calls.
        canonical(message)
        calls = message.get("tool_calls")
        if not isinstance(calls, list):
            continue
        for call in calls:
            canonical(call)


def _model_context_window(model_id: str) -> int | None:
    """The context window the registry declares for this model, or None.

    The registry writes 0 for "not published". #4379 says an unknown model limit
    must never be replaced by a PADIEM one, so 0 stays unknown here as well.
    """
    try:
        from .catalog import CATALOG_BY_ID
    except Exception:  # pragma: no cover - the catalog is installed at boot
        return None
    model = CATALOG_BY_ID.get(model_id) if isinstance(model_id, str) else None
    window = getattr(model, "context_window", None)
    if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
        return None
    return window


def _messages_for_model(
    messages: list[dict[str, Any]], model_id: str, *, preserve_input: bool = False,
) -> list[dict[str, Any]]:
    """Trim one attempt's input to the model's registered context window.

    #4379/#6842: B14 adds no turn, character or evidence total of its own. The
    registry is read here, so this is the place that knows the window of the
    model a physical attempt reaches, a fallback candidate included. Only the
    oldest turns go; the system instruction and the newest exchange survive. An
    undeclared window keeps the request exactly as it arrived, and a request
    that still cannot fit drops the lowest-ranked evidence blocks rather than an
    instruction.
    """
    window = _model_context_window(model_id)
    if window is None:
        return messages
    bounded = bound_conversation_history(messages, model_context_window=window)
    trimmed = list(bounded.messages)
    if bounded.note:
        trimmed = [{"role": "system", "content": bounded.note}, *trimmed]
    budget = bounded.input_budget_tokens
    if budget is None:
        return trimmed
    over = estimate_input_tokens(trimmed) - budget
    if over <= 0:
        return trimmed
    if preserve_input:
        raise ConversationInputTooLong()
    for index, message in enumerate(trimmed):
        content = message.get("content")
        if message.get("role") != "system" or not isinstance(content, str):
            continue
        cut, dropped = trim_evidence_text(
            content, max_chars=max(0, len(content) - over * 4)
        )
        if dropped:
            trimmed[index] = {**message, "content": cut}
            break
    return trimmed


async def call_platform_chat_completions(
    *,
    model_id: str,
    upstream_model: str,
    provider: str,
    platform_provider_id: str,
    messages: list[dict[str, str]],
    temperature: float | None = None,
    max_tokens: int | None = None,
    model_parameters: dict[str, Any] | None = None,
    conversation_depth: WireDepth | None = None,
    conversation_turn: bool = False,
    # #5536: the model-native tool channel. The declaration travels with the
    # request, and the tool choice selects how the model may use it.
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Completed-JSON call to a fixed platform Provider.

    Mock mode (``B14_PROVIDER_MODE=mock``) returns a canned response with zero
    upstream calls. Live mode applies the Provider spec's credential contract:
    server-owned secret or explicitly keyless.
    """
    messages = _messages_for_model(messages, model_id, preserve_input=conversation_turn)
    spec = _require_spec(platform_provider_id)
    # #6838: the platform path decides reasoning from the registry alone; a
    # caller's value never reaches this lane. BYOK passes it through instead.
    from .reasoning_policy import (
        REASONING_FIELD, note_sent_reasoning, reasoning_effort_for_model,
        rejects_reasoning_effort, strip_reasoning,
    )

    model_parameters = strip_reasoning(model_parameters)
    reasoning_effort = reasoning_effort_for_model(model_id) if conversation_depth is None else None

    provider_mode = _provider_mode()

    if provider_mode == "mock":
        logger.info(
            "platform_mock_call provider=%s model=%s (no real API call)",
            redact_sensitive(provider),
            redact_sensitive(model_id),
        )
        return _mock_response(model_id, upstream_model, provider)

    # #2505: the excluded free family is refused before any provider branch,
    # so no supplier network call can follow it.
    _require_free_candidate_excluded(
        model_id, upstream_model, platform_provider_id
    )
    if platform_provider_id == "opencode-go":
        from .opencode_go_wire import call_go_model
        if model_parameters:
            from .errors import InvalidRequest
            raise InvalidRequest("Unverified model-native parameters for OpenCode Go.")
        # #4727: the Go adapter owns its own tool wire. It refuses a tool
        # declaration the routed model cannot serve, so nothing is dropped here.
        return await call_go_model(
            model_id=model_id, upstream_model=upstream_model, messages=messages,
            session_id=session_id, max_tokens=max_tokens, temperature=temperature,
            tools=tools, tool_choice=tool_choice, transport=transport,
        )
    _require_owner_allowed_live_model(
        model_id, upstream_model, platform_provider_id
    )
    from .worker_env import load_request_secret
    await load_request_secret(spec.credential_binding_name)
    headers = _request_headers(spec, model_id=model_id)
    chat_url = f"{spec.base_origin.rstrip('/')}/chat/completions"
    body: dict[str, Any] = {
        "model": upstream_model,
        "messages": _openai_compatible_messages(messages, platform_provider_id),
    }
    if temperature is not None:
        body["temperature"] = float(temperature)
    # Do not invent a generation budget here. Product/runtime policy owns any
    # explicit limit; None intentionally delegates to the provider/model default.
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)
    # #5536: the tool declaration and the tool choice travel with the
    # request. They are present only when the caller declared a tool.
    if tools:
        body["tools"] = list(tools)
    if tool_choice is not None:
        body["tool_choice"] = tool_choice
    # Re-validate direct adapter calls too. A caller must not bypass the
    # exact-model vendor API allow-list by skipping the gateway.
    if model_parameters:
        from .model_native_parameters import (
            UnsupportedModelParameter, validate_native_parameters,
        )
        from .errors import InvalidRequest
        try:
            body.update(validate_native_parameters(model_id, model_parameters))
        except UnsupportedModelParameter as exc:
            raise InvalidRequest(str(exc)) from exc

    if conversation_depth is not None:
        body.update(conversation_depth.compatible())
        effort = conversation_depth.effort or (conversation_depth.level or "").lower()
        note_sent_reasoning(model_id, effort if effort and effort != "none" else None)
    elif reasoning_effort is not None:
        body[REASONING_FIELD] = reasoning_effort
        note_sent_reasoning(model_id, reasoning_effort)

    client_kwargs: dict[str, Any] = {
        "timeout": build_provider_http_timeout(model_id),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    start = time.monotonic()
    try:
        async with provider_client(platform_provider_id, chat_url, **client_kwargs) as client:
            response, request_started = await send_provider_request(
                client, "POST", chat_url, headers=headers, json=body,
            )
            # #6838: an endpoint that rejects the reasoning option is answered
            # once more without it. Only a 4xx that names the field retries; an
            # error is never re-sent for any other reason.
            rejected_body: bytes | None = None
            if reasoning_effort is not None and 400 <= response.status_code < 500:
                rejected_body = await _read_rejected_body(
                    response, started_at=request_started,
                )
                if rejects_reasoning_effort(rejected_body):
                    logger.warning("reasoning_effort_rejected")
                    body.pop(REASONING_FIELD, None)
                    reasoning_effort = None
                    note_sent_reasoning(model_id, None)
                    rejected_body = None
                    response, request_started = await send_provider_request(
                        client, "POST", chat_url, headers=headers, json=body,
                    )
            async with aclosing(response):
                if response.status_code < 200 or response.status_code >= 300:
                    error_bytes = (
                        rejected_body if rejected_body is not None
                        else await _read_error_body(
                            response, started_at=request_started,
                        )
                    )
                    if platform_provider_id == "tokenharbor":
                        _log_tokenharbor_rejection(response, headers, error_bytes)
                    error_body = error_bytes.decode("utf-8", "replace")
                    if platform_provider_id == "agnes-ai" and response.status_code == 429:
                        log_agnes_429(
                            logger, platform_provider_id, response.status_code,
                            response.headers, error_body,
                        )
                    if platform_provider_id == "experiential" and response.status_code == 429:
                        log_exlab_429(
                            logger, platform_provider_id, response.status_code,
                            response.headers, error_body,
                        )
                    _raise_upstream_error(
                        response.status_code, platform_provider_id, error_body, model_id=model_id,
                        headers=response.headers,
                    )
                body_bytes = await _read_bounded_body(
                    response, cap=_completed_response_cap(), started_at=request_started,
                )
    except ProviderAttemptTimeout as exc:
        logger.warning(
            "b14_provider_attempt_timeout provider=%s reason=%s mode=completed",
            platform_provider_id, exc.reason,
        )
        raise UpstreamTimeout(
            timeout_reason=exc.reason,
            timeout_phase=getattr(exc, "timeout_phase", None),
        ) from exc
    except httpx.TimeoutException as exc:
        log_provider_timeout(logger, platform_provider_id, exc, "completed")
        raise UpstreamTimeout(
            timeout_reason="first_byte",
            timeout_phase=timeout_phase_of(exc),
        ) from exc
    except httpx.RequestError as e:
        logger.error(
            "platform_request_error provider=%s error=%s",
            redact_sensitive(provider),
            redact_sensitive(str(e)),
        )
        raise UpstreamServerError() from e

    try:
        response_data = json.loads(body_bytes)
    except (json.JSONDecodeError, ValueError):
        raise malformed("json_decode", provider=platform_provider_id, model=model_id, path="completed") from None

    if not isinstance(response_data, dict):
        raise malformed("payload_not_object", response_data, provider=platform_provider_id, model=model_id, path="completed")
    if "choices" not in response_data:
        raise malformed("choices_missing", response_data, provider=platform_provider_id, model=model_id, path="completed")

    # HTTP 200 with choices but no user-visible text is NOT a valid completion.
    # A small output budget may exhaust on reasoning alone; never call it success.
    # #5536: a declared tool makes a tool call a valid answer of its own.
    try:
        require_completed_text_answer(response_data, allow_tool_calls=bool(tools))
        _usage_from_payload(response_data.get("usage"), provider=platform_provider_id,
                            model=model_id, path="completed", payload=response_data)
    except UpstreamEmptyAnswer as exc:
        # #7071: a small output budget can be spent on reasoning before any
        # visible text, leaving an empty answer with a length/budget finish.
        # Retry once on the same route without reasoning so the answer has room.
        # Only this bounded case retries; no fallback, no arbitrary retry, and no
        # change when reasoning was not requested.
        if (
            reasoning_effort is not None
            and not tools
            and exc.finish_category == "length"
        ):
            logger.warning("reasoning_budget_empty_retry")
            body.pop(REASONING_FIELD, None)
            reasoning_effort = None
            note_sent_reasoning(model_id, None)
            try:
                async with provider_client(platform_provider_id, chat_url, **client_kwargs) as retry_client:
                    response, request_started = await send_provider_request(
                        retry_client, "POST", chat_url, headers=headers, json=body,
                    )
                    async with aclosing(response):
                        if response.status_code < 200 or response.status_code >= 300:
                            error_bytes = await _read_error_body(
                                response, started_at=request_started,
                            )
                            _raise_upstream_error(
                                response.status_code, platform_provider_id,
                                error_bytes.decode("utf-8", "replace"), model_id=model_id,
                                headers=response.headers,
                            )
                        body_bytes = await _read_bounded_body(
                            response, cap=_completed_response_cap(), started_at=request_started,
                        )
            except ProviderAttemptTimeout as retry_exc:
                raise UpstreamTimeout(timeout_reason=retry_exc.reason) from retry_exc
            except httpx.TimeoutException as retry_exc:
                raise UpstreamTimeout(
                    timeout_reason="first_byte",
                    timeout_phase=timeout_phase_of(retry_exc),
                ) from retry_exc
            except httpx.RequestError as retry_exc:
                raise UpstreamServerError() from retry_exc
            try:
                response_data = json.loads(body_bytes)
            except (json.JSONDecodeError, ValueError):
                raise malformed("json_decode", provider=platform_provider_id, model=model_id, path="completed") from None
            if not isinstance(response_data, dict) or "choices" not in response_data:
                raise malformed("payload_not_object" if not isinstance(response_data, dict) else "choices_missing", response_data, provider=platform_provider_id, model=model_id, path="completed")
            require_completed_text_answer(response_data, allow_tool_calls=bool(tools))
            _usage_from_payload(response_data.get("usage"), provider=platform_provider_id,
                                model=model_id, path="completed", payload=response_data)
        else:
            raise
    except MalformedUpstreamResponse as exc:
        # Usage validation already emitted its one structural warning.
        if not exc.reason.startswith("usage_"):
            raise malformed(exc.reason, response_data, provider=platform_provider_id,
                            model=model_id, path="completed") from None
        raise
    # #4727: a Google compatible call's thought signature is relayed under
    # B14's canonical contract field so a consumer can return it unchanged.
    if platform_provider_id == "google":
        _canonicalize_google_compat_signatures(response_data, model_id=model_id)
    choices = response_data["choices"]

    usage = response_data.get("usage")
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None

    actual = response_data.get("model")
    actual_response_model = actual if isinstance(actual, str) and actual else None
    latency_ms = int((time.monotonic() - start) * 1000)

    return {
        "id": response_data.get("id", f"b14live_{uuid.uuid4().hex[:12]}"),
        "object": "chat.completion",
        "model": actual_response_model or upstream_model,
        "choices": choices,
        "usage": (
            {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }
            if usage
            else None
        ),
        "_live": True,
        "_upstream_latency_ms": latency_ms,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": actual_response_model,
        "_response_bytes": len(body_bytes),
    }


async def stream_platform_chat_completions(
    *,
    model_id: str,
    upstream_model: str,
    provider: str,
    platform_provider_id: str,
    messages: list[dict[str, str]],
    temperature: float | None = None,
    max_tokens: int | None = None,
    response_format: dict[str, Any] | None = None,
    model_parameters: dict[str, Any] | None = None,
    conversation_depth: WireDepth | None = None,
    conversation_turn: bool = False,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    transport: httpx.AsyncBaseTransport | None = None,
    session_id: str | None = None,
    native_plain_first: bool = False,
) -> AsyncGenerator[StreamEvent, None]:
    """Streaming call to a fixed platform Provider (OpenAI-compatible SSE).

    Yields :class:`StreamEvent` for compatibility with the Router
    streaming executor. Same secret/keyless boundary as completed JSON.
    """
    import os

    messages = _messages_for_model(messages, model_id, preserve_input=conversation_turn)
    spec = _require_spec(platform_provider_id)
    # #6838: the platform path decides reasoning from the registry alone; a
    # caller's value never reaches this lane. BYOK passes it through instead.
    from .reasoning_policy import (
        REASONING_FIELD, note_sent_reasoning, reasoning_effort_for_model,
        rejects_reasoning_effort, strip_reasoning,
        thought_summary_enabled_for_model,
    )

    model_parameters = strip_reasoning(model_parameters)
    reasoning_effort = reasoning_effort_for_model(model_id) if conversation_depth is None else None
    # thought-summary stream: the Owner's per-model switch decides whether the
    # stream is asked to include thinking summaries at all. An unsupported
    # model keeps today's exact wire.
    thought_summary_enabled = thought_summary_enabled_for_model(model_id) and (
        conversation_depth is None or (
            conversation_depth.effort not in (None, "none")
            or conversation_depth.level is not None
            or bool(conversation_depth.budget)
        )
    )

    if tools:
        from .tool_channel import require_stream_tool_wire
        require_stream_tool_wire(model_id, platform_provider_id)

    provider_mode = _provider_mode()

    if provider_mode == "mock":
        for event in (
            StreamEvent(
                response_id="b14mock_stream",
                model=upstream_model,
                delta_content="이것은 Mock 스트리밍 응답입니다. 실제 Provider 호출 없음.",
            ),
            StreamEvent(
                response_id="b14mock_stream",
                model=upstream_model,
                finish_reason="stop",
                usage=StreamUsage(0, 0, 0),
            ),
            StreamEvent(done=True, finish_reason="stop" if tools else None),
        ):
            yield event
        return

    # #2505: the excluded free family is refused before any provider branch,
    # so no supplier network call can follow it.
    _require_free_candidate_excluded(
        model_id, upstream_model, platform_provider_id
    )
    if platform_provider_id == "opencode-go":
        from .opencode_go_wire import stream_go_model
        if model_parameters:
            from .errors import InvalidRequest
            raise InvalidRequest("Unverified model-native parameters for OpenCode Go.")
        # #4727: the same adapter owns both the completed and the streaming Go
        # tool wire, including the capability refusal for a model that cannot
        # serve a call.
        async with aclosing(stream_go_model(
            model_id=model_id, upstream_model=upstream_model, messages=messages,
            session_id=session_id, max_tokens=max_tokens, temperature=temperature,
            tools=tools, tool_choice=tool_choice, transport=transport,
        )) as events:
            async for event in events:
                yield event
        return
    _require_owner_allowed_live_model(
        model_id, upstream_model, platform_provider_id
    )
    native_thought_fallback = False
    # #7430: on the owner-tier plain surface the native adapter answers first.
    # The compatible endpoint behind the plain wire was the lane that degraded
    # (503/500/timeout/malformed) while the native streamGenerateContent
    # adapter kept answering, so the product chat surface waited out three
    # failing candidates for an outage it could ride through.
    # The native wire follows the registered model's platform, not the
    # caller's provider label: a fixture spec may ride the Google wire under
    # its own provider id (#9656 regression: label-keyed entry sent native
    # frames down the compatible parser).
    from .catalog import get_catalog_by_id as _catalog_by_id
    _registered_model = _catalog_by_id(model_id)
    _native_wire = _registered_model is not None and _registered_model.platform_provider_id == "google"
    if (_native_wire and (tools or thought_summary_enabled)) or native_plain_first:
        from .google_provider import NativeThoughtRejected, stream_google_tool_calls
        # The tool wire receives the same decision as the plain wire.
        tool_model_parameters = dict(model_parameters or {})
        request_thoughts = platform_provider_id == "google" and thought_summary_enabled
        if reasoning_effort is not None:
            if not request_thoughts:
                tool_model_parameters[REASONING_FIELD] = reasoning_effort
            note_sent_reasoning(model_id, reasoning_effort)
        tool_stream = stream_google_tool_calls(
            model_id=model_id, upstream_model=upstream_model, spec=spec,
            messages=messages, tools=tools, tool_choice=tool_choice,
            temperature=temperature, max_tokens=max_tokens,
            model_parameters=tool_model_parameters or None, transport=transport,
            include_thoughts=request_thoughts,
            policy_effort=reasoning_effort if request_thoughts else None,
            **({"depth_config": conversation_depth.native()} if conversation_depth is not None else {}),
        )
        saw_first_byte = False
        try:
            async for event in tool_stream:
                # After the first byte the no-fallback contract stands: a later
                # failure must not silently rewrite the wire mid-answer.
                saw_first_byte = True
                yield event
        except NativeThoughtRejected as exc:
            logger.warning("native_thought_rejected status=%d fallback=compatible", exc.status_code)
            native_thought_fallback = True
        except PilotError as exc:
            exc.wire_protocol = "native"
            # #7430: a pre-byte native failure (5xx, timeout, connect error) on
            # the owner-tier plain surface earns exactly one compatible retry on
            # the SAME candidate; the caller's candidate loop then walks the
            # next candidate as before. Never repeat a POST whose reply was
            # lost after the write, even if no answer byte was visible.
            if (getattr(exc, "upstream_status", None) in (400, 413)
                    and not (isinstance(exc, UpstreamClientError) and exc.request_rejected)):
                raise
            if native_plain_first and not saw_first_byte and not lost_post_reply(exc):
                logger.warning(
                    "native_plain_prebyte_failed code=%s fallback=compatible",
                    getattr(exc, "code", "") or "unknown",
                )
            else:
                raise
        else:
            return
        finally:
            await tool_stream.aclose()
    from .worker_env import load_request_secret
    await load_request_secret(spec.credential_binding_name)
    headers = _request_headers(spec, model_id=model_id)
    chat_url = f"{spec.base_origin.rstrip('/')}/chat/completions"
    body: dict[str, Any] = {
        "model": upstream_model,
        "messages": _openai_compatible_messages(messages, platform_provider_id),
        "stream": True,
    }
    if tools:
        from .tool_channel import validate_tool_choice, validate_tools
        body["tools"] = validate_tools(tools)
        choice = validate_tool_choice(tool_choice, body["tools"])
        if choice is not None:
            body["tool_choice"] = choice
    tool_collector = (
        _CompatibleToolCollector(
            body["tools"], body.get("tool_choice"), model_id,
            provider=platform_provider_id,
        )
        if tools and (native_thought_fallback or platform_provider_id != "google")
        else None
    )
    # #6812 stage 2: ask this stream for its usage report. Without it a streamed
    # attempt stored an empty prompt_tokens in the ledger even though the call
    # consumed input. A deployment may exclude a route, and a request-level
    # rejection of the field is retried once without it, so no lane loses its
    # answer to a stricter endpoint.
    usage_option_sent = stream_usage_option_enabled(platform_provider_id)
    if usage_option_sent:
        body["stream_options"] = stream_options_payload()
    if temperature is not None:
        body["temperature"] = float(temperature)
    # Do not invent a generation budget here. Product/runtime policy owns any
    # explicit limit; None intentionally delegates to the provider/model default.
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)
    # Scout JSON mode (#9586): only the exact json_object shape is sent,
    # and only on this compatible wire — the native branches above return
    # before this body exists, so the field never reaches those wires.
    # Callers decide per provider (documented support only); this lane
    # stays prompt-only whenever the field is absent.
    response_format_sent = False
    if response_format is not None:
        if response_format != {"type": "json_object"}:
            from .errors import InvalidRequest

            raise InvalidRequest("response_format must be exactly json_object on this lane.")
        body["response_format"] = {"type": "json_object"}
        response_format_sent = True
    # Re-validate direct adapter calls too. A caller must not bypass the
    # exact-model vendor API allow-list by skipping the gateway.
    if model_parameters:
        from .model_native_parameters import (
            UnsupportedModelParameter, validate_native_parameters,
        )
        from .errors import InvalidRequest
        try:
            body.update(validate_native_parameters(model_id, model_parameters))
        except UnsupportedModelParameter as exc:
            raise InvalidRequest(str(exc)) from exc

    depth_effort_sent = False
    if conversation_depth is not None:
        body.update(conversation_depth.compatible())
        depth_effort_sent = conversation_depth.effort is not None
        effort = conversation_depth.effort or (conversation_depth.level or "").lower()
        note_sent_reasoning(model_id, effort if effort and effort != "none" else None)
    elif reasoning_effort is not None:
        body[REASONING_FIELD] = reasoning_effort
        note_sent_reasoning(model_id, reasoning_effort)

    client_kwargs: dict[str, Any] = {
        "timeout": build_provider_http_timeout(model_id),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    saw_done = False
    saw_text = False
    last_finish_reason: str | None = None
    buffer = b""
    try:
        async with provider_client(platform_provider_id, chat_url, **client_kwargs) as client:
            response, request_started = await send_provider_request(
                client, "POST", chat_url, headers=headers, json=body,
            )
            # Safety path for the usage option: an endpoint that rejects the
            # unknown request field is answered once more without it. Only a
            # request-level rejection that names the field triggers the retry;
            # an error is never re-sent for any other reason.
            rejected_body: bytes | None = None
            if not native_thought_fallback and usage_option_sent and 400 <= response.status_code < 500:
                if rejected_body is None:
                    rejected_body = await _read_rejected_body(
                        response, started_at=request_started,
                    )
                if rejects_stream_usage_option(rejected_body):
                    logger.warning("stream_usage_option_rejected")
                    body.pop("stream_options", None)
                    usage_option_sent = False
                    rejected_body = None
                    response, request_started = await send_provider_request(
                        client, "POST", chat_url, headers=headers, json=body,
                    )
            # #6838: the same one-shot retry for the reasoning option, after the
            # usage option had its own chance on this attempt. An effort sent
            # through the depth wire (for example depth off) takes the same
            # retry: the field is dropped once, nothing else is re-sent.
            # #9586 second correction: several endpoints answer 400 for the
            # effort value without naming the field. When the field was sent,
            # a 400 therefore also retries once without it; an unnamed 429 or
            # auth refusal still does not. The dropped flags below make a
            # second reasoning retry on this call impossible.
            if not native_thought_fallback and (reasoning_effort is not None or depth_effort_sent) and 400 <= response.status_code < 500:
                if rejected_body is None:
                    rejected_body = await _read_rejected_body(
                        response, started_at=request_started,
                    )
                if response.status_code == 400 or rejects_reasoning_effort(rejected_body):
                    logger.warning("reasoning_effort_rejected")
                    body.pop(REASONING_FIELD, None)
                    reasoning_effort = None
                    depth_effort_sent = False
                    note_sent_reasoning(model_id, None)
                    rejected_body = None
                    response, request_started = await send_provider_request(
                        client, "POST", chat_url, headers=headers, json=body,
                    )
            # #9586: the same one-shot retry for the JSON-mode field — an
            # endpoint that rejects response_format by name is retried once
            # without it, so the attempt keeps the prompt-only JSON request
            # instead of losing the rank to a stricter endpoint.
            if not native_thought_fallback and response_format_sent and 400 <= response.status_code < 500:
                if rejected_body is None:
                    rejected_body = await _read_rejected_body(
                        response, started_at=request_started,
                    )
                if _rejects_response_format(rejected_body):
                    logger.warning("response_format_rejected")
                    body.pop("response_format", None)
                    response_format_sent = False
                    rejected_body = None
                    response, request_started = await send_provider_request(
                        client, "POST", chat_url, headers=headers, json=body,
                    )
            async with aclosing(response):
                if response.status_code < 200 or response.status_code >= 300:
                    # Bound error-body bytes before inspecting provider-specific
                    # 429 diagnostics; untrusted upstream errors can be huge.
                    error_bytes = (
                        rejected_body if rejected_body is not None
                        else await _read_error_body(
                            response, started_at=request_started,
                        )
                    )
                    if platform_provider_id == "tokenharbor":
                        _log_tokenharbor_rejection(response, headers, error_bytes)
                    error_body = error_bytes.decode("utf-8", "replace")
                    if platform_provider_id == "agnes-ai" and response.status_code == 429:
                        log_agnes_429(
                            logger, platform_provider_id, response.status_code,
                            response.headers, error_body,
                        )
                    if platform_provider_id == "experiential" and response.status_code == 429:
                        log_exlab_429(
                            logger, platform_provider_id, response.status_code,
                            response.headers, error_body,
                        )
                    try:
                        _raise_upstream_error(
                            response.status_code, platform_provider_id, error_body,
                            model_id=model_id, headers=response.headers,
                        )
                    except PilotError as exc:
                        exc.upstream_status = response.status_code
                        if native_thought_fallback:
                            exc.wire_protocol = "chat/completions"
                        logger.warning(
                            "upstream_http_error status=%d code=%s body_summary=%s",
                            response.status_code,
                            exc.code,
                            _safe_provider_error_summary(
                                error_bytes,
                                provider_id=platform_provider_id,
                                status=response.status_code,
                            ),
                        )
                        raise

                # Bound our accumulator per frame without delaying first-token
                # delivery by reading ahead to fill a fixed-size HTTP chunk.
                async for chunk in _iter_sse_bounded_slices(
                    response, started_at=request_started,
                ):
                    buffer += chunk
                    frames, buffer = _pop_sse_frames(buffer)
                    # Bound a single unfinished event for Worker memory safety,
                    # not a provider's total multi-event generation length.
                    if len(buffer) > MAX_RESPONSE_BYTES:
                        raise UpstreamResponseTooLarge(MAX_RESPONSE_BYTES)
                    for frame in frames:
                        if len(frame) > MAX_RESPONSE_BYTES:
                            raise UpstreamResponseTooLarge(MAX_RESPONSE_BYTES)
                        event = _parse_sse_frame(frame, provider=platform_provider_id, model_id=model_id)
                        if event is not None and native_thought_fallback:
                            event = replace(event, wire_protocol="chat/completions")
                        if tool_collector is not None:
                            for tool_event in tool_collector.consume(frame, event):
                                saw_text = True
                                yield replace(tool_event, wire_protocol="chat/completions")
                        if event is None:
                            continue
                        if event.delta_content and event.delta_content.strip():
                            saw_text = True
                        if event.finish_reason is not None:
                            last_finish_reason = event.finish_reason
                        if event.done:
                            if not saw_text:
                                raise UpstreamEmptyAnswer(last_finish_reason, streamed=True)
                            saw_done = True
                            await finish_sse(response)
                        yield event
                        if event.done:
                            return

                if buffer.strip():
                    event = _parse_sse_frame(buffer, provider=platform_provider_id, model_id=model_id)
                    if event is not None and native_thought_fallback:
                        event = replace(event, wire_protocol="chat/completions")
                    if tool_collector is not None:
                        for tool_event in tool_collector.consume(buffer, event):
                            saw_text = True
                            yield replace(tool_event, wire_protocol="chat/completions")
                    if event is not None:
                        if event.delta_content and event.delta_content.strip():
                            saw_text = True
                        if event.finish_reason is not None:
                            last_finish_reason = event.finish_reason
                        if event.done:
                            if not saw_text:
                                raise UpstreamEmptyAnswer(last_finish_reason, streamed=True)
                            saw_done = True
                        yield event
    except ProviderAttemptTimeout as exc:
        logger.warning(
            "b14_provider_attempt_timeout provider=%s reason=%s mode=stream",
            platform_provider_id, exc.reason,
        )
        raise UpstreamTimeout(
            timeout_reason=exc.reason,
            timeout_phase=getattr(exc, "timeout_phase", None),
        ) from exc
    except httpx.TimeoutException as exc:
        log_provider_timeout(logger, platform_provider_id, exc, "stream")
        raise UpstreamTimeout(
            timeout_reason="first_byte",
            timeout_phase=timeout_phase_of(exc),
        ) from exc
    except httpx.RequestError as exc:
        logger.error(
            "platform_stream_error provider=%s error=%s",
            redact_sensitive(provider),
            redact_sensitive(str(exc)),
        )
        raise UpstreamServerError() from exc

    if not saw_done and spec.stream_done_on_finish and last_finish_reason == "stop":
        # This upstream closes the stream after the finish chunk and never
        # sends the sentinel; the Provider row opted into accepting that end.
        # The empty-answer rule stays exactly as for a "[DONE]"-terminated
        # stream: finishing without answer text is not a success.
        if not saw_text:
            raise UpstreamEmptyAnswer(last_finish_reason, streamed=True)
        yield StreamEvent(done=True, finish_reason=last_finish_reason)
        return

    if not saw_done:
        raise malformed("missing_done", provider=platform_provider_id, model=model_id, path="stream")



async def _iter_sse_bounded_slices(
    response: httpx.Response, *, started_at: float | None = None,
):
    """Yield pieces of each received HTTP block immediately, without read-ahead.

    aiter_bytes(chunk_size=N) waits to fill N bytes, delaying first tokens
    and hiding a yielded token when the upstream fails after its first chunk.
    Instead, use the upstream natural stream boundaries, slicing within
    each received block to keep our incomplete-frame accumulator bounded.
    This cannot constrain allocations inside HTTPX network decoder itself.
    """
    async for block in iter_provider_response_bytes(
        response, started_at=started_at if started_at is not None else time.monotonic(),
    ):
        for offset in range(0, len(block), 64 * 1024):
            yield block[offset:offset + 64 * 1024]


def _user_credential_headers(credential: UserCredential) -> dict[str, str]:
    """The one place a caller-supplied key becomes an outbound header.

    The platform plane's own secret resolution is not consulted: this header
    carries the key that arrived with this request and nothing else. It is built
    per call, held for the call, and never stored on the spec, the request or an
    exception.
    """
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {credential.key}",
    }


def _reasoning_field() -> str:
    # Local import, matching this file's lazy reasoning_policy style.
    from .reasoning_policy import REASONING_FIELD
    return REASONING_FIELD

def _user_credential_request_shape(
    credential: UserCredential,
    messages: list[dict[str, Any]],
    temperature: float | None,
    max_tokens: int | None,
    *,
    streaming: bool,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": credential.upstream_model,
        "messages": _openai_compatible_messages(messages, credential.provider_id),
    }
    if streaming:
        body["stream"] = True
    if temperature is not None:
        body["temperature"] = float(temperature)
    # Same rule as the platform adapter: no invented generation budget. None
    # delegates to the provider/model default.
    if max_tokens is not None:
        body["max_tokens"] = int(max_tokens)
    # #6838: the BYOK user's reasoning effort travels unchanged. The
    # provider's own refusal is surfaced as-is (no silent retry without
    # it) and the gateway names the reasoning rejection in its response.
    if reasoning_effort is not None:
        body[_reasoning_field()] = reasoning_effort
    return body


async def call_user_credential_chat_completions(
    *,
    credential: UserCredential,
    messages: list[dict[str, Any]],
    temperature: float | None = None,
    max_tokens: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    reasoning_effort: str | None = None,
) -> dict[str, Any]:
    """One completed call with the caller's own key: no pool, no roster, no retry.

    This is the #5824 PR-3a request-carried credential lane. It deliberately
    mirrors the platform adapter's transport contract (fixed origin, redirects
    off, phase timeouts, bounded bytes, the same error mapping and answer
    contract) while resolving no server-owned credential at all. A failure here
    ends the request with the provider's own code; there is no second candidate
    to try, because a substitution would either spend a platform key the caller
    did not ask for or answer with a model the caller did not choose.
    """
    model_id = f"{credential.provider_id}/{credential.upstream_model}"

    if _provider_mode() == "mock":
        # Mock performs no provider call, so a caller key never leaves the
        # process. The answer stays clearly labelled as simulated.
        logger.info(
            "user_credential_mock_call provider=%s model=%s (no real API call)",
            redact_sensitive(credential.provider_id),
            redact_sensitive(credential.upstream_model),
        )
        return _mock_response(model_id, credential.upstream_model, credential.provider_id)

    client_kwargs: dict[str, Any] = {
        "timeout": build_provider_http_timeout(model_id),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    from .reasoning_policy import REASONING_FIELD, rejects_reasoning_effort
    start = time.monotonic()
    try:
        async with provider_client(None, credential.chat_completions_url, **client_kwargs) as client:
            response, request_started = await send_provider_request(
                client,
                "POST",
                credential.chat_completions_url,
                headers=_user_credential_headers(credential),
                json=_user_credential_request_shape(
                    credential, messages, temperature, max_tokens, streaming=False,
                    reasoning_effort=reasoning_effort,
                ),
            )
            async with aclosing(response):
                if response.status_code < 200 or response.status_code >= 300:
                    error_bytes = await _read_error_body(
                        response, started_at=request_started,
                    )
                    # #6838: the caller's key, the caller's reasoning
                    # choice. A rejection is answered with one actionable
                    # error and never retried without the choice.
                    if response.status_code == 400 and rejects_reasoning_effort(error_bytes):
                        from .errors import PilotError
                        raise PilotError(
                            "custom_provider_reasoning_rejected",
                            "선택한 모델이 이 추론 강도를 받지 않았습니다. 추론 강도를 '기본'으로 바꾸거나 다른 모델을 선택해 주세요.",
                            status_code=400,
                        )
                    # Owner decision 2026-12-22: a 400 travels as an
                    # UpstreamClientError reason the walk advances on, so the
                    # user-credential lane keeps the same 502 status here.
                    _raise_upstream_error(
                        response.status_code, credential.provider_id,
                        error_bytes.decode("utf-8", "replace"), model_id=model_id,
                        headers=response.headers,
                    )
                body_bytes = await _read_bounded_body(
                    response, cap=_completed_response_cap(), started_at=request_started,
                )
    except ProviderAttemptTimeout as exc:
        logger.warning(
            "b14_provider_attempt_timeout provider=%s reason=%s mode=completed",
            credential.provider_id, exc.reason,
        )
        raise UpstreamTimeout(
            timeout_reason=exc.reason,
            timeout_phase=getattr(exc, "timeout_phase", None),
        ) from exc
    except httpx.TimeoutException as exc:
        log_provider_timeout(logger, credential.provider_id, exc, "completed")
        raise UpstreamTimeout(
            timeout_reason="first_byte",
            timeout_phase=timeout_phase_of(exc),
        ) from exc
    except httpx.RequestError as exc:
        logger.error(
            "user_credential_request_error provider=%s error=%s",
            redact_sensitive(credential.provider_id),
            redact_sensitive(str(exc)),
        )
        raise UpstreamServerError() from exc

    try:
        response_data = json.loads(body_bytes)
    except (json.JSONDecodeError, ValueError):
        raise malformed(
            "json_decode", provider=credential.provider_id, model=model_id,
            path="completed",
        ) from None
    if not isinstance(response_data, dict):
        raise malformed(
            "payload_not_object", response_data, provider=credential.provider_id,
            model=model_id, path="completed",
        )
    if "choices" not in response_data:
        raise malformed(
            "choices_missing", response_data, provider=credential.provider_id,
            model=model_id, path="completed",
        )

    try:
        require_completed_text_answer(response_data)
        _usage_from_payload(
            response_data.get("usage"), provider=credential.provider_id,
            model=model_id, path="completed", payload=response_data,
        )
    except MalformedUpstreamResponse as exc:
        if not exc.reason.startswith("usage_"):
            raise malformed(
                exc.reason, response_data, provider=credential.provider_id,
                model=model_id, path="completed",
            ) from None
        raise

    if credential.provider_id == "google":
        _canonicalize_google_compat_signatures(response_data, model_id=model_id)

    usage = response_data.get("usage")
    prompt_tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
    completion_tokens = usage.get("completion_tokens") if isinstance(usage, dict) else None
    total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    actual = response_data.get("model")
    actual_response_model = actual if isinstance(actual, str) and actual else None

    return {
        "id": response_data.get("id", f"b14byok_{uuid.uuid4().hex[:12]}"),
        "object": "chat.completion",
        "model": actual_response_model or credential.upstream_model,
        "choices": response_data["choices"],
        "usage": (
            {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }
            if usage
            else None
        ),
        "_live": True,
        "_upstream_latency_ms": int((time.monotonic() - start) * 1000),
        "_requested_upstream_model": credential.upstream_model,
        "_actual_response_model": actual_response_model,
        "_response_bytes": len(body_bytes),
    }


async def stream_user_credential_chat_completions(
    *,
    credential: UserCredential,
    messages: list[dict[str, Any]],
    temperature: float | None = None,
    max_tokens: int | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncGenerator[StreamEvent, None]:
    """Streaming twin of :func:`call_user_credential_chat_completions`.

    Same single-attempt contract: after a visible token a failure is terminal,
    and no candidate list exists to advance to.
    """
    model_id = f"{credential.provider_id}/{credential.upstream_model}"

    if _provider_mode() == "mock":
        for event in (
            StreamEvent(
                response_id="b14byok_mock_stream",
                model=credential.upstream_model,
                delta_content="이것은 Mock 스트리밍 응답입니다. 실제 Provider 호출 없음.",
            ),
            StreamEvent(
                response_id="b14byok_mock_stream",
                model=credential.upstream_model,
                finish_reason="stop",
                usage=StreamUsage(0, 0, 0),
            ),
            StreamEvent(done=True, finish_reason="stop"),
        ):
            yield event
        return

    client_kwargs: dict[str, Any] = {
        "timeout": build_provider_http_timeout(model_id),
    }
    if transport is not None:
        client_kwargs["transport"] = transport

    saw_done = False
    saw_text = False
    last_finish_reason: str | None = None
    buffer = b""
    try:
        async with provider_client(None, credential.chat_completions_url, **client_kwargs) as client:
            response, request_started = await send_provider_request(
                client,
                "POST",
                credential.chat_completions_url,
                headers=_user_credential_headers(credential),
                json=_user_credential_request_shape(
                    credential, messages, temperature, max_tokens, streaming=True
                ),
            )
            async with aclosing(response):
                if response.status_code < 200 or response.status_code >= 300:
                    error_bytes = await _read_error_body(
                        response, started_at=request_started,
                    )
                    _raise_upstream_error(
                        response.status_code, credential.provider_id,
                        error_bytes.decode("utf-8", "replace"), model_id=model_id,
                        headers=response.headers,
                    )
                async for chunk in _iter_sse_bounded_slices(
                    response, started_at=request_started,
                ):
                    buffer += chunk
                    frames, buffer = _pop_sse_frames(buffer)
                    if len(buffer) > MAX_RESPONSE_BYTES:
                        raise UpstreamResponseTooLarge(MAX_RESPONSE_BYTES)
                    for frame in frames:
                        if len(frame) > MAX_RESPONSE_BYTES:
                            raise UpstreamResponseTooLarge(MAX_RESPONSE_BYTES)
                        event = _parse_sse_frame(
                            frame, provider=credential.provider_id, model_id=model_id,
                        )
                        if event is None:
                            continue
                        if event.delta_content and event.delta_content.strip():
                            saw_text = True
                        if event.finish_reason is not None:
                            last_finish_reason = event.finish_reason
                        if event.done:
                            if not saw_text:
                                raise UpstreamEmptyAnswer(last_finish_reason, streamed=True)
                            saw_done = True
                        yield event
                        if event.done:
                            return

                if buffer.strip():
                    event = _parse_sse_frame(
                        buffer, provider=credential.provider_id, model_id=model_id,
                    )
                    if event is not None:
                        if event.delta_content and event.delta_content.strip():
                            saw_text = True
                        if event.finish_reason is not None:
                            last_finish_reason = event.finish_reason
                        if event.done:
                            if not saw_text:
                                raise UpstreamEmptyAnswer(last_finish_reason, streamed=True)
                            saw_done = True
                        yield event
    except ProviderAttemptTimeout as exc:
        logger.warning(
            "b14_provider_attempt_timeout provider=%s reason=%s mode=stream",
            credential.provider_id, exc.reason,
        )
        raise UpstreamTimeout(
            timeout_reason=exc.reason,
            timeout_phase=getattr(exc, "timeout_phase", None),
        ) from exc
    except httpx.TimeoutException as exc:
        log_provider_timeout(logger, credential.provider_id, exc, "stream")
        raise UpstreamTimeout(
            timeout_reason="first_byte",
            timeout_phase=timeout_phase_of(exc),
        ) from exc
    except httpx.RequestError as exc:
        logger.error(
            "user_credential_stream_error provider=%s error=%s",
            redact_sensitive(credential.provider_id),
            redact_sensitive(str(exc)),
        )
        raise UpstreamServerError() from exc

    if not saw_done:
        raise malformed(
            "missing_done", provider=credential.provider_id, model=model_id,
            path="stream",
        )
