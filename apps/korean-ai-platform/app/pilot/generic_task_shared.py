"""#9938 shared helpers for the generic task window and existing pilot lanes.

The generic task window must not depend on the retiring product windows. These
helpers are the values and functions those windows shared, kept here so every
caller uses the same objects and the retiring modules can be removed later
without touching the generic path.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

FIRST_BYTE_SECONDS = 10.0  # tier-limit-keep: 3 per-rank first-token bound before advancing
ATTEMPT_SECONDS = 25.0  # tier-limit-keep: 3 per-rank total bound before advancing

# Providers whose chat-completions gateway is documented to accept
# response_format {"type": "json_object"} for the routed models: the
# gateway docs describe the field and each provider's model catalog lists
# response_format among the routed model's supported parameters. Every
# other provider keeps the prompt-only JSON instruction, so the field
# never reaches a wire that has not accepted it.
JSON_MODE_PROVIDER_IDS = frozenset({"tokenrouter", "openrouter", "kilo"})
RESPONSE_FORMAT_JSON_OBJECT = {"type": "json_object"}

_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}$")

_PRIVATE_KEY_PARTS = frozenset({
    "email", "e_mail", "phone", "address", "birth", "birthdate", "password",
    "secret", "credential", "contact", "profile", "recipient", "other_person",
    "other_user", "friend", "friends", "family", "owner_name", "real_name",
})


@dataclass(frozen=True, slots=True)
class WireDepth:
    effort: str | None = None
    level: str | None = None
    budget: int | None = None

    def compatible(self) -> dict:
        if self.effort is not None:
            return {"reasoning_effort": self.effort}
        config = {}
        if self.level is not None:
            config = {"thinking_level": self.level.lower()}
        elif self.budget is not None:
            config = {"thinking_budget": self.budget}
        return {"extra_body": {"google": {"thinking_config": config}}} if config else {}

    def native(self) -> dict:
        if self.level is not None:
            return {"thinkingLevel": self.level}
        if self.budget is not None:
            return {"thinkingBudget": self.budget}
        return {}


def _key_part(value: Any) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_") if isinstance(value, str) else ""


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


def _response_format(platform_provider_id: Any) -> dict[str, str] | None:
    """The json_object field for documented providers, else prompt-only."""
    if isinstance(platform_provider_id, str) and \
            platform_provider_id.strip().lower() in JSON_MODE_PROVIDER_IDS:
        return dict(RESPONSE_FORMAT_JSON_OBJECT)
    return None


def free_rank_stream_kwargs(*, model_id: str, upstream_model: str, provider: str,
                            platform_provider_id: str, messages: list[dict[str, Any]],
                            max_tokens: int, transport: Any = None,
                            conversation_depth: WireDepth | None = None,
                            tools: Any = None) -> dict[str, Any]:
    """Streaming-call arguments shared by the free-rank JSON lanes.

    Callers ask for a short bounded JSON reply and never ask for deep
    reasoning on this path. The effort value "none" was rejected with
    HTTP 400 by several free ranks in production (#9586 second
    correction), and no smaller effort value is verified for those
    endpoints, so no reasoning field is sent at all: an empty depth
    suppresses the registry default on the platform lane while putting
    nothing on the wire. A fieldless reply may still reason by the
    provider default; the caller's raised output bound keeps its JSON
    intact. Documented JSON-mode providers also get response_format;
    every other provider keeps the prompt-only JSON instruction.

    A caller may pass an explicit ``conversation_depth`` instead (the
    shallow effort for #9935); it then travels unchanged, and a
    rejecting endpoint still gets the platform lane's one retry without
    the field. A caller that passes none keeps the empty depth above. A
    caller may likewise pass ``tools`` (declared proposals).
    """
    kwargs: dict[str, Any] = {
        "model_id": model_id,
        "upstream_model": upstream_model,
        "provider": provider,
        "platform_provider_id": platform_provider_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "conversation_depth": conversation_depth if conversation_depth is not None else WireDepth(),
    }
    response_format = _response_format(platform_provider_id)
    if response_format is not None:
        kwargs["response_format"] = response_format
    if tools:
        kwargs["tools"] = tools
    if transport is not None:
        kwargs["transport"] = transport
    return kwargs


def extract_first_json_object(text: Any) -> str | None:
    """First complete JSON object in a reply, unwrapping code fences.

    Providers may wrap the draft in explanatory prose or a fenced code
    block. The first balanced ``{...}`` span is returned verbatim so the
    schema validator decides; prose without an object yields None.
    """
    if not isinstance(text, str):
        return None
    depth = 0
    start = -1
    in_string = False
    escaped = False
    for idx, ch in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            if depth == 0:
                start = idx
            depth += 1
        elif ch == "}":
            if depth == 0:
                continue
            depth -= 1
            if depth == 0 and start >= 0:
                return text[start:idx] + "}"
    return None
