from __future__ import annotations

from .conversation_bounds import ConversationTurnOptions

from dataclasses import dataclass, field
import json
import math
import re
from types import MappingProxyType
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit, urlunsplit

import httpx

from .contracts import UsageMetadata
from .tool_channel import (
    TOOL_COMPLETED_STATUS,
    ToolCall,
    ToolChannelError,
    ToolDefinition,
    normalize_execution_event,
    normalize_tool_choice,
    normalize_tool_definitions,
    normalize_turn_signature,
    parse_tool_calls,
)

B14_CHAT_COMPLETIONS_PATH = "/api/pilot/v1/chat/completions"

# The old global 4096 max_tokens limit was a B14 pilot compatibility setting,
# not any provider's capability. It must not constrain all AI products (#4379).
# Keep this exported symbol for old callers; None means no global product cap.
# A feature may opt into its own explicit budget.
PRODUCT_EXPLICIT_OUTPUT_TOKEN_CEILING: int | None = None

# Owner rules 2026-10-26: completed JSON is materialized in Worker memory.
# Define its 32MiB ceiling before the 10MiB default (never default > ceiling).
MAX_CONFIGURED_B14_RESPONSE_BYTES = 32 * 1_048_576
MAX_B14_RESPONSE_BYTES = 10 * 1_048_576
# Provider-native inference messages have no legacy pilot count/character ceiling.
# API gateway/provider capabilities and HTTP transport memory guards remain separate.
# Retain legacy symbols for import compatibility; None is no product-native cap.
MAX_B14_MESSAGES: int | None = None
MAX_B14_MESSAGE_CHARS: int | None = None
MAX_B14_MODEL_CHARS = 200

_MESSAGE_ROLES = frozenset({"system", "user", "assistant", "tool"})

# #5536: an absent assistant content key and an explicit null are different
# states, so the absent key is marked instead of defaulted.
_MISSING_CONTENT = object()
# B14's own enumerated rate-limit classes (apps/korean-ai-platform app/pilot/errors.py).
# The 429 body is provider-controlled text, so only these exact values may reach the
# diagnostic channel; anything else degrades to None instead of carrying a payload string.
_B14_RATE_LIMIT_DIAGNOSTIC_CODES = frozenset({
    "upstream_rate_limited",
    "upstream_rate_limited_busy",
    "kilo_free_rate_limited",
})


def _normalize_base_url(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("base_url must be a string")
    raw = value.strip()
    if not raw or any(ord(char) < 32 for char in raw):
        raise ValueError("base_url must be a non-empty URL")
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("base_url is invalid") from exc
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise ValueError("base_url must use http or https")
    if not parsed.hostname:
        raise ValueError("base_url must include a host")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("base_url must not include credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("base_url must not include query or fragment")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("base_url port is invalid")
    path = parsed.path.rstrip("/")
    return urlunsplit((scheme, parsed.netloc, path, "", ""))


def _normalize_string_tuple(
    name: str,
    value: Sequence[str] | None,
    *,
    max_items: int = 32,
) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        raise ValueError(f"{name} must be a sequence of strings")
    items = tuple(value)
    if len(items) > max_items:
        raise ValueError(f"{name} must contain at most {max_items} items")
    normalized: list[str] = []
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{name} must contain non-empty strings")
        text = item.strip()
        if len(text) > 200:
            raise ValueError(f"{name} values must not exceed 200 characters")
        normalized.append(text)
    if len(set(normalized)) != len(normalized):
        raise ValueError(f"{name} must not contain duplicates")
    return tuple(normalized)


def _normalize_messages(
    messages: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], ...]:
    if isinstance(messages, (str, bytes)):
        raise ValueError("messages must be a sequence of message objects")
    items = tuple(messages)
    if not items:
        raise ValueError("messages must contain at least one item")

    out: list[Mapping[str, Any]] = []
    for index, message in enumerate(items):
        if not isinstance(message, Mapping):
            raise ValueError(f"messages[{index}] must be a mapping")
        role = message.get("role")
        if role not in _MESSAGE_ROLES:
            raise ValueError(f"messages[{index}].role is invalid")
        fields = set(message)

        if role in ("system", "user"):
            # A plain conversation turn carries no tool fields at all.
            if fields != {"role", "content"}:
                raise ValueError(
                    f"messages[{index}] must contain only role and content"
                )
            content = message.get("content")
            if not isinstance(content, str) or not content.strip():
                raise ValueError(f"messages[{index}].content must be a non-empty string")
            out.append(MappingProxyType({"role": role, "content": content.strip()}))
            continue

        if role == "assistant":
            # #5536: an assistant turn may carry the tool calls the model
            # requested. Content stays optional there, because a tool call is a
            # complete answer of its own.
            extra = fields - {"role", "content", "tool_calls", "signature"}
            if extra:
                raise ValueError(
                    f"messages[{index}] has unexpected fields: {', '.join(sorted(extra))}"
                )
            content = message.get("content")
            if content is not None and (
                not isinstance(content, str) or not content.strip()
            ):
                raise ValueError(f"messages[{index}].content must be a non-empty string")
            signature = message.get("signature")
            if signature is not None:
                # #4727: the token belongs to the answer text of this turn, so a
                # turn with no answer text cannot carry one.
                if content is None:
                    raise ValueError(
                        f"messages[{index}] signature needs the answer text it belongs to"
                    )
                try:
                    signature = normalize_turn_signature(signature)
                except ToolChannelError as exc:
                    raise ValueError(f"messages[{index}]: {exc}") from exc
            normalized: dict[str, Any] = {"role": "assistant"}
            if content is not None:
                normalized["content"] = content.strip()
            if signature is not None:
                normalized["signature"] = signature
            if "tool_calls" in message:
                calls = parse_tool_calls(message.get("tool_calls"))
                if not calls:
                    raise ValueError(
                        f"messages[{index}].tool_calls must not be empty"
                    )
                normalized["tool_calls"] = [
                    call.to_provider_payload() for call in calls
                ]
            elif content is None:
                raise ValueError(
                    f"messages[{index}] must carry content or tool calls"
                )
            out.append(MappingProxyType(normalized))
            continue

        # role == "tool": the result of one earlier tool call.
        extra = fields - {"role", "content", "tool_call_id", "name", "execution"}
        if extra:
            raise ValueError(
                f"messages[{index}] has unexpected fields: {', '.join(sorted(extra))}"
            )
        call_id = message.get("tool_call_id")
        if not isinstance(call_id, str) or not call_id.strip():
            raise ValueError(
                f"messages[{index}].tool_call_id must be a non-empty string"
            )
        # #4727: the executor's own outcome travels with its result, so a
        # refusal, a failure and a cancellation are not replayed as a completion.
        execution = message.get("execution")
        if execution is not None:
            try:
                execution = dict(normalize_execution_event(execution))
            except ToolChannelError as exc:
                raise ValueError(f"messages[{index}]: {exc}") from exc
        content = message.get("content")
        if not isinstance(content, str):
            raise ValueError(f"messages[{index}].content must be a string")
        if not content.strip() and (
            execution is None or execution["status"] == TOOL_COMPLETED_STATUS
        ):
            raise ValueError(f"messages[{index}].content must be a non-empty string")
        tool_message: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": call_id.strip(),
            "content": content.strip(),
        }
        name = message.get("name")
        if isinstance(name, str) and name.strip():
            tool_message["name"] = name.strip()
        if execution is not None:
            tool_message["execution"] = execution
        out.append(MappingProxyType(tool_message))
    return tuple(out)


def _safe_string(value: Any, *, limit: int = 300) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    return text[:limit]


def _safe_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _safe_non_negative_int(value: Any, *, maximum: int = 1_000_000_000) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > maximum:
        return None
    return value


def _safe_non_negative_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _safe_reason_codes(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    result: list[str] = []
    for item in value[:50]:
        text = _safe_string(item, limit=120)
        if text is not None and text not in result:
            result.append(text)
    return tuple(result)


def _b14_error_code(raw: bytes) -> Any:
    try:
        data = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    error = data.get("error") if isinstance(data, Mapping) else None
    return error.get("code") if isinstance(error, Mapping) else None


def _b14_reasoning_rejection_code(raw: bytes) -> str | None:
    # A BYOK reasoning choice the model refused is answered with one
    # enumerated code, so the engine can relay an actionable error instead
    # of a generic 400 (#6838).
    code = _b14_error_code(raw)
    return code if code == "custom_provider_reasoning_rejected" else None

def _b14_rate_limit_diagnostic(raw: bytes) -> str | None:
    # The status alone cannot tell a provider free-tier exhaustion from a transient
    # capacity 429, and B14 already answers with one of its enumerated codes.
    try:
        data = json.loads(bytes(raw).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, Mapping):
        return None
    error = data.get("error")
    if not isinstance(error, Mapping):
        return None
    code = error.get("code")
    return code if isinstance(code, str) and code in _B14_RATE_LIMIT_DIAGNOSTIC_CODES else None


# Attribution vocabulary shared with B14's ledger reader
# (``origin_from_headers``): a product outside this set would be recorded as
# "unknown" there, so Core refuses it at construction instead of letting the
# caller's attribution silently vanish. "unknown" itself is never sent.
_B14_ATTRIBUTION_PRODUCTS = frozenset({"chat", "claw", "b66", "engine", "api"})
_B14_CLIENT_APP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


@dataclass(frozen=True, slots=True)
class B14ExecutionConfig:
    base_url: str
    # RUNTIME_HARD_SAFETY_CEILING: duration guard, independent of max_tokens (#3553).
    timeout_seconds: float = 600.0  # model-response idle budget; no 45s global cap
    # RUNTIME_HARD_SAFETY_CEILING: response byte guard, independent of max_tokens.
    max_response_bytes: int = MAX_B14_RESPONSE_BYTES
    # Fixed-string caller attribution for B14's call ledger. Both are
    # optional: unset means no attribution headers, the exact pre-existing
    # wire shape. They never carry user identity or request content.
    client_app: str | None = None
    product: str | None = None

    def __post_init__(self) -> None:
        if self.client_app is not None and (
            not isinstance(self.client_app, str)
            or not _B14_CLIENT_APP_RE.fullmatch(self.client_app)
        ):
            raise ValueError("client_app must be a bounded attribution token")
        if self.product is not None and self.product not in _B14_ATTRIBUTION_PRODUCTS:
            raise ValueError("product must be one of chat, claw, b66, engine or api")
        object.__setattr__(self, "base_url", _normalize_base_url(self.base_url))
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not math.isfinite(float(self.timeout_seconds))
            or not 1 <= float(self.timeout_seconds) <= 3600
        ):
            raise ValueError("timeout_seconds must be between 1 and 3600")
        object.__setattr__(self, "timeout_seconds", float(self.timeout_seconds))
        if (
            isinstance(self.max_response_bytes, bool)
            or not isinstance(self.max_response_bytes, int)
            or not 1 <= self.max_response_bytes <= MAX_CONFIGURED_B14_RESPONSE_BYTES
        ):
            raise ValueError(
                f"max_response_bytes must be between 1 and {MAX_CONFIGURED_B14_RESPONSE_BYTES}"
            )

    @property
    def chat_completions_url(self) -> str:
        return self.base_url + B14_CHAT_COMPLETIONS_PATH

    def attribution_headers(self) -> dict[str, str]:
        """The fixed-string ledger attribution headers, or {} when unset."""
        headers: dict[str, str] = {}
        if self.client_app is not None:
            headers["x-padiem-client-app"] = self.client_app
        if self.product is not None:
            headers["x-padiem-product"] = self.product
        return headers

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "base_url": self.base_url,
            "timeout_seconds": self.timeout_seconds,
            "max_response_bytes": self.max_response_bytes,
        }


# #9591: the B14 gateway's per-attempt answer-tail bound. The gateway
# rejects a longer tail; this client-side contract mirrors that bound so an
# over-long tail fails here instead of at the gateway.
MAX_CONTINUATION_CHARS = 4096  # tier-limit-keep: 3 받는 쪽 한계 — 게이트웨이가 받는 이어 쓰기 꼬리 상한(회원 등급 한도 아님)


@dataclass(frozen=True, slots=True)
class B14RoutingOptions:
    required_capabilities: tuple[str, ...] | None = None
    # There is no upstream call budget here. The number of candidates one
    # dispatch may try is the number of candidates the declared product grade
    # allows, and B14 owns that list: it advances to the next candidate only
    # on a recoverable provider error, visits each candidate once, and stops
    # when the list is exhausted. A number declared here could only narrow
    # that list, so the field is gone (#4317).

    # B14 same-route retry ceiling for one dispatch. The gateway accepts
    # business14.max_retries in [0, 2] and defaults to 2 when the field is
    # omitted, so None keeps the historical behavior while an explicit 0
    # pins a single provider call per dispatch (#3382 one-shot contract).
    max_retries: int | None = None
    product_tier: str | None = None  # server-selected PADIEM grade, never model alias
    conversation_options: ConversationTurnOptions | None = None
    # #9591: tail of an interrupted answer to continue. The gateway appends
    # it as the assistant prefill and trims any echoed overlap from its
    # reply, so the caller appends the reply text to the saved answer.
    continuation: str | None = None

    def __post_init__(self) -> None:
        if self.conversation_options is not None and not isinstance(self.conversation_options, ConversationTurnOptions):
            raise ValueError("conversation_options must be validated turn options")
        # ``admin`` is the verified administrator grade the product resolves
        # server-side; the B14 gateway accepts it only from a proven caller.
        if self.product_tier is not None and self.product_tier not in (
            "free", "plus", "pro", "max", "admin"
        ):
            raise ValueError("product_tier must be free, plus, pro, max or admin")

        object.__setattr__(
            self,
            "required_capabilities",
            _normalize_string_tuple("required_capabilities", self.required_capabilities),
        )

        if self.max_retries is not None and (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or not 0 <= self.max_retries <= 2
        ):
            raise ValueError("max_retries must be between 0 and 2")

        if self.continuation is not None and (
            not isinstance(self.continuation, str)
            or not self.continuation.strip()
            or len(self.continuation) > MAX_CONTINUATION_CHARS
        ):
            raise ValueError(
                f"continuation must be nonblank text of at most {MAX_CONTINUATION_CHARS} characters"
            )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.required_capabilities is not None:
            out["required_capabilities"] = list(self.required_capabilities)
        if self.max_retries is not None:
            out["max_retries"] = self.max_retries
        if self.product_tier is not None:
            out["product_tier"] = self.product_tier
        if self.conversation_options is not None:
            out["conversation_options"] = self.conversation_options.to_dict()
        if self.continuation is not None:
            out["continuation"] = self.continuation
        return out


# ── Provider-native optional request parameters (#3977) ──────────────────────
# The shared Core owns the WIRE NAME and the accepted SPELLING of these
# documented fields. It deliberately owns neither which served model accepts
# which value, nor any default for a field the caller left out: that is B14
# capability authority (apps/korean-ai-platform/app/pilot/model_native_parameters.py),
# re-checked on the request body at the gateway. An unlisted field or a value
# outside the closed vocabulary fails closed here instead of reaching a paid
# provider, and nothing is ever silently dropped, downgraded or invented.
REASONING_EFFORT_VALUES = frozenset({"minimal", "low", "medium", "high"})

_NATIVE_PARAMETER_RULES: dict[str, frozenset[str] | str] = {
    "reasoning_effort": REASONING_EFFORT_VALUES,
    # Provider-specific acceptance is checked AGAIN by the B14 gateway for the
    # exact registered model. These wire-level shapes are never defaults.
    "top_p": "unit_interval",
    "top_k": "positive_integer",
    "min_p": "unit_interval",
    "presence_penalty": "signed_two",
    "repetition_penalty": "positive_number",
}
NATIVE_MODEL_PARAMETER_FIELDS = frozenset(_NATIVE_PARAMETER_RULES)


def _normalize_model_parameters(
    raw: object,
) -> Mapping[str, Any]:
    """Validate explicit provider-native overrides; empty stays empty."""
    if raw is None:
        return MappingProxyType({})
    if not isinstance(raw, Mapping):
        raise ValueError("model_parameters must be a mapping")
    unknown = {key for key in raw if key not in NATIVE_MODEL_PARAMETER_FIELDS}
    if unknown:
        # Never forward a field this contract does not name: an invented key
        # would either be dropped unnoticed or accepted by a different vendor.
        raise ValueError(
            "unsupported model_parameters fields: " + ", ".join(sorted(map(str, unknown)))
        )
    validated: dict[str, Any] = {}
    for name, rule in _NATIVE_PARAMETER_RULES.items():
        if name not in raw or raw[name] is None:
            continue
        value = raw[name]
        if isinstance(rule, frozenset):
            if not isinstance(value, str) or value not in rule:
                raise ValueError(
                    f"{name} must be one of " + ", ".join(sorted(rule))
                )
        elif rule == "positive_integer":
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{name} must be numeric")
            if not math.isfinite(float(value)):
                raise ValueError(f"{name} must be finite")
            if rule == "unit_interval" and not 0 <= float(value) <= 1:
                raise ValueError(f"{name} must be between 0 and 1")
            if rule == "signed_two" and not -2 <= float(value) <= 2:
                raise ValueError(f"{name} must be between -2 and 2")
            if rule == "positive_number" and value <= 0:
                raise ValueError(f"{name} must be positive")
        validated[name] = value
    return MappingProxyType(validated)


@dataclass(frozen=True, slots=True)
class B14ChatRequest:
    messages: tuple[Mapping[str, Any], ...]
    # #2101: an explicit model is required unless the trusted product tier is
    # declared, in which case B14 resolves the grade's current primary from its
    # own registry and walks that grade's owner-pinned roster. An omitted model
    # never widens into any automatic route: the tier is always explicit.
    model: str | None
    # Unspecified sampling must reach the exact provider as omission.
    temperature: float | None = None
    max_tokens: int | None = None
    routing: B14RoutingOptions = field(default_factory=B14RoutingOptions)
    # Validated provider-native overrides. They are transmitted as TOP-LEVEL
    # request fields, never as a nested ``model_parameters`` object, because
    # that is the shape the B14 gateway and the vendor APIs document (#3977).
    # An empty mapping contributes nothing, so an unspecified request keeps its
    # exact pre-#3977 layout.
    model_parameters: Mapping[str, Any] = field(default_factory=dict)
    # #5536: the model-native tool channel. An empty declaration contributes
    # nothing to the payload, so a caller that does not use the channel keeps
    # the exact pre-#5536 request layout.
    tools: tuple[ToolDefinition, ...] = ()
    tool_choice: Mapping[str, Any] | str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "messages", _normalize_messages(self.messages))
        if not isinstance(self.routing, B14RoutingOptions):
            raise ValueError("routing must be B14RoutingOptions")
        if self.model is None or (
            isinstance(self.model, str) and not self.model.strip()
        ):
            # An omitted model is valid only as "follow the explicit product
            # tier's registry order"; without a tier it still fails closed.
            if self.routing.product_tier is None:
                raise ValueError("model must be a non-empty string")
            object.__setattr__(self, "model", None)
        elif not isinstance(self.model, str):
            raise ValueError("model must be a non-empty string")
        else:
            model = self.model.strip()
            if len(model) > MAX_B14_MODEL_CHARS:
                raise ValueError(f"model must not exceed {MAX_B14_MODEL_CHARS} characters")
            object.__setattr__(self, "model", model)

        if self.temperature is not None and (
            isinstance(self.temperature, bool)
            or not isinstance(self.temperature, (int, float))
            or not math.isfinite(float(self.temperature))
            or not 0 <= float(self.temperature) <= 2
        ):
            raise ValueError("temperature must be between 0 and 2")
        if self.temperature is not None:
            object.__setattr__(self, "temperature", float(self.temperature))

        # Exact positive requested budget passes through. Only the upstream
        # provider/model can decide its maximum; per-feature budgets remain
        # separate opt-in product policy. Omitted None stays omitted.
        if self.max_tokens is not None and (
            isinstance(self.max_tokens, bool)
            or not isinstance(self.max_tokens, int)
            or self.max_tokens < 1
        ):
            raise ValueError("max_tokens must be a positive integer or None")

        object.__setattr__(
            self, "model_parameters", _normalize_model_parameters(self.model_parameters)
        )

        # #5536: the tool declaration and the tool choice are normalized here,
        # before anything is written to the wire. A declared tool must be a
        # usable function schema, and a named tool choice must name a tool
        # that was actually declared.
        tools = normalize_tool_definitions(self.tools)
        object.__setattr__(self, "tools", tools)
        if self.tool_choice is not None and not tools:
            raise ValueError("tool_choice requires a declared tool")
        object.__setattr__(
            self,
            "tool_choice",
            normalize_tool_choice(self.tool_choice, declared=tools),
        )

    def to_payload(self) -> dict[str, Any]:
        messages = [dict(message) for message in self.messages]
        if self.model is None:
            payload: dict[str, Any] = {"messages": messages}
        else:
            payload = {"model": self.model, "messages": messages}
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        # Documented native fields go at the TOP LEVEL of the request body.
        for name in sorted(self.model_parameters):
            payload[name] = self.model_parameters[name]
        # #5536: the tool channel travels as the documented top-level
        # ``tools``/``tool_choice`` pair. It is present only when the caller
        # declared a tool, so an unchanged request keeps its exact layout.
        if self.tools:
            payload["tools"] = [tool.to_provider_schema() for tool in self.tools]
            if self.tool_choice is not None:
                payload["tool_choice"] = self.tool_choice
        routing = self.routing.to_dict()
        if routing:
            payload["business14"] = routing
        return payload


@dataclass(frozen=True, slots=True)
class B14RouteMetadata:
    request_id: str | None = None
    route_mode: str | None = None
    selected_provider: str | None = None
    selected_model: str | None = None
    selected_upstream_model: str | None = None
    selected_route_id: str | None = None
    actual_response_model: str | None = None
    reason_codes: tuple[str, ...] = ()
    fallback_used: bool | None = None
    attempt_count: int | None = None
    route_evidence_status: str | None = None
    estimated_krw: float | None = None

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "route_mode": self.route_mode,
            "selected_provider": self.selected_provider,
            "selected_model": self.selected_model,
            "selected_upstream_model": self.selected_upstream_model,
            "selected_route_id": self.selected_route_id,
            "actual_response_model": self.actual_response_model,
            "reason_codes": list(self.reason_codes),
            "fallback_used": self.fallback_used,
            "attempt_count": self.attempt_count,
            "route_evidence_status": self.route_evidence_status,
            "estimated_krw": self.estimated_krw,
        }


@dataclass(frozen=True, slots=True)
class B14ExecutionResult:
    answer: str
    route: B14RouteMetadata = field(default_factory=B14RouteMetadata)
    usage: UsageMetadata = field(default_factory=UsageMetadata)
    # #5536: the tool calls the model requested. When this is non-empty the
    # model answered with a call rather than with prose, so ``answer`` may be
    # empty. The empty tuple is the unchanged pre-#5536 result.
    tool_calls: tuple[ToolCall, ...] = ()

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "route": self.route.to_public_dict(),
            "usage": self.usage.to_public_dict(),
            "tool_calls": [call.to_public_dict() for call in self.tool_calls],
        }


class B14ExecutionError(RuntimeError):
    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        upstream_status_code: int | None = None,
        retryable: bool = False,
        diagnostic_class: str | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.upstream_status_code = upstream_status_code
        self.retryable = retryable
        self.diagnostic_class = diagnostic_class

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.safe_message,
            "upstream_status_code": self.upstream_status_code,
            "retryable": self.retryable,
        }


def _parse_route_metadata(data: Mapping[str, Any]) -> B14RouteMetadata:
    raw = data.get("business14")
    if not isinstance(raw, Mapping):
        return B14RouteMetadata()
    return B14RouteMetadata(
        request_id=_safe_string(raw.get("request_id"), limit=200),
        route_mode=_safe_string(raw.get("route_mode"), limit=80),
        selected_provider=_safe_string(raw.get("selected_provider"), limit=200),
        selected_model=_safe_string(raw.get("selected_model"), limit=300),
        selected_upstream_model=_safe_string(raw.get("selected_upstream_model"), limit=300),
        selected_route_id=_safe_string(raw.get("selected_route_id"), limit=300),
        actual_response_model=_safe_string(raw.get("actual_response_model"), limit=300),
        reason_codes=_safe_reason_codes(raw.get("reason_codes")),
        fallback_used=_safe_bool(raw.get("fallback_used")),
        attempt_count=_safe_non_negative_int(raw.get("attempt_count"), maximum=100),
        route_evidence_status=_safe_string(raw.get("route_evidence_status"), limit=120),
        estimated_krw=_safe_non_negative_number(raw.get("estimated_krw")),
    )


def _parse_usage(data: Mapping[str, Any]) -> UsageMetadata:
    raw = data.get("usage")
    if not isinstance(raw, Mapping):
        return UsageMetadata()
    return UsageMetadata(
        input_tokens=_safe_non_negative_int(raw.get("prompt_tokens")),
        output_tokens=_safe_non_negative_int(raw.get("completion_tokens")),
        total_tokens=_safe_non_negative_int(raw.get("total_tokens")),
    )


class B14ExecutionClient:
    def __init__(
        self,
        config: B14ExecutionConfig,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not isinstance(config, B14ExecutionConfig):
            raise ValueError("config must be B14ExecutionConfig")
        self._config = config
        self._transport = transport
        # #6615: one pooled client instead of one per call. A completion is
        # fully read below, so the connection can be reused; only the handshake
        # per call disappears. Streaming (SSE) keeps its own per-call client —
        # see b14_streaming — because there the connection *is* the stream.
        self._client: httpx.AsyncClient | None = None

    def _timeout(self) -> httpx.Timeout:
        return httpx.Timeout(
            connect=self._config.timeout_seconds,
            read=self._config.timeout_seconds,
            write=min(self._config.timeout_seconds, 20.0),
            pool=min(self._config.timeout_seconds, 10.0),
        )

    def _shared_client(self) -> httpx.AsyncClient:
        client = self._client
        if client is None:
            client = httpx.AsyncClient(
                transport=self._transport,
                timeout=self._timeout(),
                follow_redirects=False,
            )
            self._client = client
        return client

    async def aclose(self) -> None:
        """Release the pooled client (host shutdown)."""
        client, self._client = self._client, None
        if client is not None:
            await client.aclose()

    @property
    def config(self) -> B14ExecutionConfig:
        return self._config

    async def execute(self, request: B14ChatRequest) -> B14ExecutionResult:
        if not isinstance(request, B14ChatRequest):
            raise ValueError("request must be B14ChatRequest")

        try:
            async with self._shared_client().stream(
                "POST",
                self._config.chat_completions_url,
                json=request.to_payload(),
                headers=self._config.attribution_headers() or None,
            ) as response:
                status_code = response.status_code
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw) + len(chunk) > self._config.max_response_bytes:
                        raise B14ExecutionError(
                            "upstream_response_too_large",
                            "Business 14 response exceeded the configured safety limit.",
                            upstream_status_code=status_code,
                        )
                    raw.extend(chunk)
        except B14ExecutionError:
            raise
        except httpx.TimeoutException as exc:
            raise B14ExecutionError(
                "upstream_timeout",
                "Business 14 did not respond before the configured timeout.",
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            raise B14ExecutionError(
                "upstream_unavailable",
                "Business 14 transport is unavailable.",
                retryable=True,
            ) from exc

        if status_code in {401, 403}:
            raise B14ExecutionError(
                "upstream_auth_error",
                "Business 14 rejected the service request authorization.",
                upstream_status_code=status_code,
            )
        if status_code == 429:
            raise B14ExecutionError(
                "upstream_rate_limited",
                "Business 14 is rate limiting requests.",
                upstream_status_code=status_code,
                retryable=True,
                diagnostic_class=_b14_rate_limit_diagnostic(raw),
            )
        if 400 <= status_code < 500:
            if status_code == 422 and _b14_error_code(raw) == "input_too_long":
                raise B14ExecutionError("input_too_long", "Conversation input is too long.",
                                        upstream_status_code=status_code)
            reasoning_rejection = _b14_reasoning_rejection_code(raw)
            if reasoning_rejection is not None:
                raise B14ExecutionError(
                    reasoning_rejection,
                    "Business 14 rejected the reasoning choice.",
                    upstream_status_code=status_code,
                )
            raise B14ExecutionError(
                "upstream_request_error",
                "Business 14 rejected the request.",
                upstream_status_code=status_code,
            )
        if status_code >= 500:
            raise B14ExecutionError(
                "upstream_server_error",
                "Business 14 returned a server error.",
                upstream_status_code=status_code,
                retryable=True,
            )
        if status_code < 200 or status_code >= 300:
            raise B14ExecutionError(
                "upstream_request_error",
                "Business 14 returned an unsupported HTTP status.",
                upstream_status_code=status_code,
            )

        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 returned malformed JSON.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_malformed_json",
            ) from exc
        if not isinstance(data, Mapping):
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 returned an unexpected response shape.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_unexpected_shape",
            )

        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 response did not contain assistant content.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_missing_content",
            ) from exc
        if not isinstance(message, Mapping):
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 response did not contain assistant content.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_missing_content",
            )

        # #5536: a tool call is a complete answer of its own, so the assistant
        # content may be absent or empty when the model answered with a call.
        try:
            tool_calls = parse_tool_calls(message.get("tool_calls"))
        except ToolChannelError as exc:
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 returned an invalid tool call.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_invalid_tool_call",
            ) from exc

        content = message.get("content", _MISSING_CONTENT)
        if content is _MISSING_CONTENT:
            if not tool_calls:
                raise B14ExecutionError(
                    "malformed_upstream",
                    "Business 14 response did not contain assistant content.",
                    upstream_status_code=status_code,
                    diagnostic_class="upstream_missing_content",
                )
            normalized_answer = ""
        elif content is None and tool_calls:
            normalized_answer = ""
        elif not isinstance(content, str):
            raise B14ExecutionError(
                "malformed_upstream",
                "Business 14 assistant content was not text.",
                upstream_status_code=status_code,
                diagnostic_class="upstream_non_text_content",
            )
        else:
            normalized_answer = content.strip()
            if not normalized_answer and not tool_calls:
                raise B14ExecutionError(
                    "empty_upstream_answer",
                    "Business 14 returned an empty assistant answer.",
                    upstream_status_code=status_code,
                    diagnostic_class="upstream_empty_answer",
                )

        return B14ExecutionResult(
            answer=normalized_answer,
            route=_parse_route_metadata(data),
            usage=_parse_usage(data),
            tool_calls=tool_calls,
        )
