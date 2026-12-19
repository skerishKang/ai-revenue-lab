"""#9938: the generic task window contract and service.

B14 is the model router only: this window carries a caller-owned system
instruction, messages and an optional output schema to the registry's free
roster in order, validates the answer shape when a schema is present, and
records content-free operational metadata. Product instructions and
judgements and tool execution stay with the calling product.
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Protocol

from .generic_task_shared import (
    ATTEMPT_SECONDS, FIRST_BYTE_SECONDS, _PRIVATE_KEY_PARTS, _key_part,
)
from .reasoning_policy import REASONING_LEVELS
from .swallowed_failure_log import log_swallowed_failure
from .tool_channel import InvalidToolDeclaration, MAX_TOOL_ARGUMENT_CHARS, validate_tools
from .user_tier import USER_TIER_FIELD, USER_TIER_FREE, normalize_user_tier

GENERIC_FIRST_BYTE_SECONDS = FIRST_BYTE_SECONDS
GENERIC_ATTEMPT_SECONDS = ATTEMPT_SECONDS
GENERIC_BUDGET_SECONDS = 60.0  # tier-limit-keep: 3 agreed whole-call budget for one-shot generic calls
GENERIC_DAILY_LIMIT = 2000  # tier-limit-keep: 4 app+user physical daily safety bound, not a member grade
GENERIC_FIRST_CONTENT_MIN_MS = 1000  # tier-limit-keep: 3 server floor for a caller-set first-content wait
GENERIC_FIRST_CONTENT_MAX_MS = 30000  # tier-limit-keep: 3 server ceiling for a caller-set first-content wait
_MILLISECONDS_PER_SECOND = 1000  # tier-limit-keep: 3 elapsed-ms ledger unit
_MAX_DETAILS = 50  # tier-limit-keep: 3 bounded error-detail count
_USER_HASH = re.compile(r"^[A-Fa-f0-9]{32,128}$")
_MESSAGE_ROLES = frozenset({"system", "user", "assistant"})
_REQUEST_FIELDS = frozenset({"system", "messages", "user_hash"})
_REQUEST_OPTIONAL_FIELDS = frozenset({
    "response_schema", "reasoning_effort", USER_TIER_FIELD, "first_content_ms",
    "stream", "tools"})
_SCHEMA_VALUE_KEYS = frozenset({
    "type", "properties", "required", "additionalProperties", "minimum", "maximum",
    "minLength", "maxLength", "pattern", "enum", "items", "minItems", "maxItems",
    "uniqueItems",
})
_SCHEMA_META_KEYS = frozenset({"description", "title", "default", "examples"})
_SCHEMA_TYPES = frozenset({"object", "string", "integer", "number", "boolean", "array", "null"})
logger = logging.getLogger("korean-ai-platform.pilot.generic-task")


class GenericRequestError(ValueError):
    """A malformed request; submitted values are never echoed."""

    def __init__(self, message: str, *, details: list[tuple[str, str]] | None = None):
        super().__init__(message)
        self.details = list(details or [("body", "invalid")])
        self.field, self.reason = self.details[0]


class GenericModelUnavailable(RuntimeError):
    """No rank produced a usable answer."""


class GenericFormatFailure(RuntimeError):
    """Every completed rank answer failed the caller's output schema."""


class GenericLedger(Protocol):
    async def reserve(self, *, app_id: str, user_hash: str, day: str, limit: int) -> bool: ...

    async def record(self, *, app_id: str, status: str, rank: int | None,
                     elapsed_ms: int, tier: str, request_chars: int,
                     response_chars: int) -> int | None: ...


class InMemoryGenericLedger:
    def __init__(self):
        self.rows: list[dict[str, Any]] = []
        self.usage: dict[tuple[str, str, str], int] = {}

    async def reserve(self, *, app_id: str, user_hash: str, day: str, limit: int) -> bool:
        key = (app_id, user_hash, day)
        used = self.usage.get(key, 0)
        if used >= limit:
            return False
        self.usage[key] = used + 1
        return True

    async def record(self, *, app_id: str, status: str, rank: int | None,
                     elapsed_ms: int, tier: str, request_chars: int,
                     response_chars: int) -> int | None:
        row = {
            "id": len(self.rows) + 1,
            "app_id": app_id,
            "status": status,
            "rank": rank,
            "elapsed_ms": elapsed_ms,
            "tier": tier,
            "request_chars": request_chars,
            "response_chars": response_chars,
        }
        self.rows.append(row)
        return row["id"]


def _private_field_details(value: Any) -> list[tuple[str, str]]:
    details: list[tuple[str, str]] = []
    pending: list[tuple[Any, str]] = [(value, "")]
    while pending:
        current, path = pending.pop()
        if isinstance(current, dict):
            for key, child in reversed(list(current.items())):
                part = _key_part(key)
                child_path = f"{path}.{key}" if path else str(key)
                if part in _PRIVATE_KEY_PARTS or any(
                        part.endswith(f"_{private_name}") for private_name in _PRIVATE_KEY_PARTS):
                    details.append((child_path, "private_field"))
                pending.append((child, child_path))
        elif isinstance(current, list):
            for index in range(len(current) - 1, -1, -1):
                pending.append((current[index], f"{path}[{index}]"))
    return details


def _schema_is_bounded(schema: Any, *, tool: bool = False) -> bool:
    """True when ``schema`` stays inside the bounded subset the checker honours."""
    stack: list[Any] = [schema]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            return False
        if set(node) - _SCHEMA_VALUE_KEYS - _SCHEMA_META_KEYS:
            return False
        schema_type = node.get("type")
        if schema_type is not None and schema_type not in _SCHEMA_TYPES:
            return False
        properties = node.get("properties", {})
        if not isinstance(properties, dict):
            return False
        stack.extend(properties.values())
        required = node.get("required", [])
        if not isinstance(required, list) or any(not isinstance(item, str) for item in required):
            return False
        if len(required) != len(set(required)) or any(item not in properties for item in required):
            return False
        if "additionalProperties" in node and not isinstance(node["additionalProperties"], bool):
            return False
        enum = node.get("enum")
        if enum is not None and (not isinstance(enum, list) or not enum):
            return False
        for key in ("minimum", "maximum"):
            if key in node and (isinstance(node[key], bool) or not isinstance(node[key], (int, float))):
                return False
        for key in ("minLength", "maxLength", "minItems", "maxItems"):
            if key in node and (
                    isinstance(node[key], bool) or not isinstance(node[key], int) or node[key] < 0):
                return False
        pattern = node.get("pattern")
        if pattern is not None:
            # Tool arguments are upstream-controlled; do not run caller regexes
            # against them on the event loop. Existing output schemas keep their contract.
            if tool or not isinstance(pattern, str):
                return False
            try:
                re.compile(pattern)
            except re.error:
                return False
        if "uniqueItems" in node and not isinstance(node["uniqueItems"], bool):
            return False
        if "items" in node:
            stack.append(node["items"])
    return True


def _schema_type_matches(expected: str, value: Any) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return False


def _json_value_key(value: Any) -> Any:
    """Hashable JSON equality: booleans are not numbers; 1 and 1.0 are equal."""
    if isinstance(value, dict):
        return (dict, frozenset((key, _json_value_key(item)) for key, item in value.items()))
    if isinstance(value, list):
        return (list, tuple(_json_value_key(item) for item in value))
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (float, value)
    return (type(value), value)


def _check_bounded_value(schema: Any, value: Any, *, tool: bool = False) -> None:
    """Raise ValueError unless ``value`` fits the bounded schema subset."""
    if not isinstance(schema, dict):
        raise ValueError("schema must be an object")
    if set(schema) - _SCHEMA_VALUE_KEYS - _SCHEMA_META_KEYS:
        raise ValueError("unsupported schema keyword")
    expected = schema.get("type")
    if expected is not None and not _schema_type_matches(str(expected), value):
        raise ValueError("wrong type")
    if "enum" in schema:
        enum = schema["enum"]
        if not isinstance(enum, list):
            raise ValueError("outside the allowed values")
        if tool:
            matches_enum = _json_value_key(value) in {_json_value_key(item) for item in enum}
        else:
            matches_enum = value in enum
        if not matches_enum:
            raise ValueError("outside the allowed values")
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError("properties must be an object")
        required = schema.get("required", [] if tool else ())
        if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
            raise ValueError("required must be names")
        for key in required:
            if key not in value:
                raise ValueError("missing a required property")
        if schema.get("additionalProperties", True) is False:
            if set(value) - set(properties):
                raise ValueError("contains an unsupported property")
        for key, child in properties.items():
            if key in value:
                _check_bounded_value(child, value[key], tool=tool)
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ValueError("too short")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ValueError("too long")
        pattern = schema.get("pattern")
        if pattern is not None and (
                not isinstance(pattern, str) or re.search(pattern, value) is None):
            raise ValueError("pattern mismatch")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError("below the minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError("above the maximum")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ValueError("too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ValueError("too many items")
        if schema.get("uniqueItems") is True:
            encoded = ([_json_value_key(item) for item in value] if tool else
                       [json.dumps(item, sort_keys=True) for item in value])
            if len(encoded) != len(set(encoded)):
                raise ValueError("duplicate items")
        item_schema = schema.get("items")
        if item_schema is not None:
            for item in value:
                _check_bounded_value(item_schema, item, tool=tool)


def _arguments_match_schema(schema: Any, arguments: Any) -> bool:
    try:
        _check_bounded_value(schema, arguments)
    except Exception as exc:
        log_swallowed_failure(
            logger, event="generic_task", stage="arguments_match_schema", exc=exc)
        return False
    return True


def _generic_tools(raw: Any) -> list[dict[str, Any]]:
    tools = validate_tools(raw)
    for original, normalized in zip(raw or (), tools, strict=True):
        source = original["function"].get("parameters") or {}
        function = normalized["function"]
        # The wire normalizer keeps only the core declaration keys. Retain
        # the caller's other supported constraints for output validation.
        schema = {**source, **function["parameters"]}
        if not _schema_is_bounded(schema, tool=True):
            raise InvalidToolDeclaration("unsupported tool parameter schema")
        function["parameters"] = schema
    return tools


def select_generic_tool(calls: list[Any], tools: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return a single schema-checked proposal, never a provider signature."""
    if len(calls) != 1:
        return None
    call, = calls
    if len(call.arguments) > MAX_TOOL_ARGUMENT_CHARS:
        return None
    for entry in tools:
        function = entry["function"]
        if function["name"] == call.name:
            try:
                arguments = json.loads(call.arguments)
                json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
                _check_bounded_value(function["parameters"], arguments, tool=True)
            except (ValueError, TypeError, RecursionError):
                return None
            return {"name": call.name, "arguments": arguments}
    return None


def validate_generic_input(value: Any) -> dict[str, Any]:
    """Validate a generic request; collect field problems without echoing values."""
    details: list[tuple[str, str]] = []
    if not isinstance(value, dict):
        raise GenericRequestError(
            "generic request fields are invalid",
            details=[("body", "invalid_type")],
        )
    # The tier value is only compared with a closed set and never stored, so it
    # is not scanned: a wrong tier must never turn into a 400.
    details.extend(_private_field_details(
        {key: child for key, child in value.items() if key != USER_TIER_FIELD}
    ))
    for key in sorted(value, key=lambda item: str(item)):
        if key not in _REQUEST_FIELDS and key not in _REQUEST_OPTIONAL_FIELDS:
            details.append((key if isinstance(key, str) else "field", "unknown_field"))
    for field in sorted(_REQUEST_FIELDS):
        if field not in value:
            details.append((field, "required"))

    system = value.get("system")
    if "system" in value and (not isinstance(system, str) or not system.strip()):
        details.append(("system", "invalid_value"))

    messages = value.get("messages")
    normalized_messages: list[dict[str, str]] = []
    if "messages" in value:
        if not isinstance(messages, list):
            details.append(("messages", "invalid_type"))
        elif not messages:
            details.append(("messages", "invalid_value"))
        else:
            for turn in messages:
                if (
                    not isinstance(turn, dict)
                    or set(turn) != {"role", "content"}
                    or turn.get("role") not in _MESSAGE_ROLES
                    or not isinstance(turn.get("content"), str)
                    or not turn["content"].strip()
                ):
                    details.append(("messages", "invalid_value"))
                    break
                normalized_messages.append(
                    {"role": turn["role"], "content": turn["content"]})

    user_hash = value.get("user_hash")
    if "user_hash" in value and (
            not isinstance(user_hash, str) or not _USER_HASH.fullmatch(user_hash)):
        details.append(("user_hash", "invalid_value"))

    schema = value.get("response_schema")
    if "response_schema" in value and schema is not None and not _schema_is_bounded(schema):
        details.append(("response_schema", "invalid_value"))

    reasoning_effort = value.get("reasoning_effort")
    if "reasoning_effort" in value and reasoning_effort not in REASONING_LEVELS:
        details.append(("reasoning_effort", "invalid_value"))

    first_content_ms = value.get("first_content_ms")
    if "first_content_ms" in value:
        if isinstance(first_content_ms, bool) or not isinstance(first_content_ms, int):
            details.append(("first_content_ms", "invalid_type"))
        elif not GENERIC_FIRST_CONTENT_MIN_MS <= first_content_ms <= GENERIC_FIRST_CONTENT_MAX_MS:
            details.append(("first_content_ms", "invalid_value"))
    stream = value.get("stream", False)
    if not isinstance(stream, bool):
        details.append(("stream", "invalid_type"))
    tools = []
    if "tools" in value:
        try:
            tools = _generic_tools(value["tools"])
        except (InvalidToolDeclaration, TypeError):
            details.append(("tools", "invalid_value"))

    if details:
        raise GenericRequestError(
            "generic request fields are invalid",
            details=details[:_MAX_DETAILS],
        )
    normalized: dict[str, Any] = {
        "system": system,
        "messages": normalized_messages,
        "user_hash": user_hash.lower(),
        USER_TIER_FIELD: normalize_user_tier(value.get(USER_TIER_FIELD)),
    }
    if schema is not None:
        normalized["response_schema"] = schema
    if reasoning_effort is not None:
        normalized["reasoning_effort"] = reasoning_effort
    if first_content_ms is not None:
        normalized["first_content_ms"] = first_content_ms
    if stream:
        normalized["stream"] = True
    if tools:
        normalized["tools"] = tools
    return normalized


class RankedGenericText(str):
    """Answer text carrying request-local rank evidence to the facade."""

    tool_call: dict[str, Any] | None
    tools_supported: bool

    def __new__(cls, value: str, *, rank: int, attempts: list[dict[str, Any]],
                tool_call: dict[str, Any] | None = None, tools_supported: bool = False):
        instance = super().__new__(cls, value)
        instance.rank = rank
        instance.attempts = [dict(row) for row in attempts]
        instance.tool_call = tool_call
        instance.tools_supported = tools_supported
        return instance


class GenericModel:
    def __init__(self, complete, *, rank_source: Any | None = None):
        self.complete = complete
        self.rank_source = rank_source
        self.last_rank: int | None = None
        self.last_attempts: list[dict[str, Any]] = []

    async def generate(self, request: dict[str, Any], *, publish=None) -> dict[str, Any]:
        text = None
        options = {}
        if request.get("tools"):
            options["tools"] = request["tools"]
        if publish is not None:
            options["publish"] = publish
        try:
            text = await self.complete(
                system=request["system"],
                messages=request["messages"],
                first_content_seconds=(
                    request["first_content_ms"] / _MILLISECONDS_PER_SECOND
                    if request.get("first_content_ms") is not None else None),
                reasoning_effort=request.get("reasoning_effort"),
                response_schema=request.get("response_schema"),
                **options,
            )
        finally:
            if hasattr(text, "attempts"):
                self.last_rank = getattr(text, "rank", None)
                self.last_attempts = [dict(row) for row in getattr(text, "attempts", [])]
            elif self.rank_source is not None:
                self.last_rank = getattr(self.rank_source, "last_rank", None)
                self.last_attempts = list(getattr(self.rank_source, "last_attempts", []))
        return {
            "status": "ok",
            "text": str(text),
            "_rank": self.last_rank,
            "_attempts": [dict(row) for row in self.last_attempts],
            "tool_call": getattr(text, "tool_call", None),
            "tools_supported": getattr(text, "tools_supported", False),
        }


def _utc_day() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class GenericService:
    def __init__(self, model: Any, ledger: GenericLedger, *,
                 daily_limit: int = GENERIC_DAILY_LIMIT,
                 clock=time.perf_counter, day_factory=_utc_day):
        if isinstance(daily_limit, bool) or not isinstance(daily_limit, int) or daily_limit < 1:
            raise ValueError("generic daily limit must be positive")
        self.model = model
        self.ledger = ledger
        self.daily_limit = daily_limit
        self.clock = clock
        self.day_factory = day_factory

    async def generate(self, incoming: Any, *, app_id: str, publish=None) -> dict[str, Any]:
        started = self.clock()
        request = validate_generic_input(incoming)
        status = "unavailable"
        rank: int | None = None
        text = ""
        metadata = {}
        request_chars = len(request["system"]) + sum(
            len(turn["content"]) for turn in request["messages"])
        try:
            allowed = await self.ledger.reserve(
                app_id=app_id, user_hash=request["user_hash"],
                day=self.day_factory(), limit=self.daily_limit)
        except Exception:
            # Quota storage failures must fail closed before provider spend.
            logger.warning("generic_usage_unavailable")
            allowed = None
        if allowed is False:
            status = "limited"
        elif allowed:
            try:
                options = {"publish": publish} if publish is not None else {}
                answer = await self.model.generate(request, **options)
            except GenericFormatFailure:
                status = "format_failure"
            except GenericModelUnavailable:
                status = "unavailable"
            except Exception as exc:
                logger.warning(
                    "generic_model_failed error_type=%s", type(exc).__name__)
                status = "unavailable"
            else:
                status = "ok"
                text = answer["text"]
                rank = answer.get("_rank")
                if request.get("stream") or request.get("tools"):
                    metadata = {"tool_call": answer.get("tool_call"),
                                "tools_supported": answer.get("tools_supported", False)}
        elapsed_ms = max(0, int((self.clock() - started) * _MILLISECONDS_PER_SECOND))  # tier-limit-keep: 3 nonnegative duration
        result: dict[str, Any] = {
            "status": status,
            "rank": rank,
            "elapsed_ms": elapsed_ms,
        }
        if status == "ok":
            result["text"] = text
            result.update(metadata)
        try:
            attempt_id = await self.ledger.record(
                app_id=app_id, status=status, rank=rank, elapsed_ms=elapsed_ms,
                tier=request[USER_TIER_FIELD], request_chars=request_chars,
                response_chars=len(text) if status == "ok" else 0)
        except Exception:
            # A completed answer must not turn into a broken 500 merely
            # because operational accounting is temporarily unavailable.
            logger.warning("generic_ledger_write_failed")
            attempt_id = None
        result["attempt_id"] = attempt_id
        return result


def validate_service_state(app_state: Any) -> GenericService:
    service = getattr(app_state, "generic_task_service", None)
    if not isinstance(service, GenericService):
        raise RuntimeError("generic task service is not configured")
    return service
