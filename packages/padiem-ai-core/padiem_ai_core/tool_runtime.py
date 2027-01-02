from __future__ import annotations

import asyncio
from dataclasses import dataclass
import inspect
import json
import math
import re
import time
from types import MappingProxyType
from typing import Any, Awaitable, Callable, Mapping, Protocol

from ._pc_core_invoke import pc_core_log, pc_core_stage, pc_refusal_log
from .contracts import (
    AgentProfile,
    ApprovalPolicy,
    ErrorClass,
    RunStatus,
    ToolEvent,
    ToolSpec,
)
from .dispatch_evidence import mark_execution_dispatch_started

# #4379: a Tool argument or result carries no PADIEM aggregate byte ceiling.
# The JSON shape, the identifier grammar and the object rule still apply, and
# the settled result is owned by the durable tool result ledger, so a large
# result is no longer refused after the tool already ran.
# These symbols are retained for import compatibility.
MAX_TOOL_ARGUMENT_BYTES = 65_536
MAX_TOOL_OUTPUT_BYTES = 262_144
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_SCHEMA_META_KEYS = frozenset({"description", "title", "default", "examples"})
_SCHEMA_VALUE_KEYS = frozenset(
    {
        "type",
        "properties",
        "required",
        "additionalProperties",
        "minimum",
        "maximum",
        "minLength",
        "maxLength",
        "pattern",
        "enum",
        "items",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)
_SCHEMA_TYPES = frozenset({"object", "string", "integer", "number", "boolean", "array", "null"})


class _SchemaDefinitionError(ValueError):
    pass


class _SchemaValidationError(ValueError):
    pass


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


def _compile_bounded_schema(schema: Any, *, path: str = "$") -> dict[str, Any]:
    if not isinstance(schema, dict):
        raise _SchemaDefinitionError(f"{path} schema must be an object")
    unsupported = set(schema) - _SCHEMA_VALUE_KEYS - _SCHEMA_META_KEYS
    if unsupported:
        raise _SchemaDefinitionError(f"{path} contains unsupported schema keywords")

    compiled = dict(schema)
    schema_type = compiled.get("type")
    if schema_type is not None:
        if not isinstance(schema_type, str) or schema_type not in _SCHEMA_TYPES:
            raise _SchemaDefinitionError(f"{path}.type is unsupported")

    properties = compiled.get("properties", {})
    if not isinstance(properties, dict):
        raise _SchemaDefinitionError(f"{path}.properties must be an object")
    compiled_properties: dict[str, dict[str, Any]] = {}
    for key, child in properties.items():
        if not isinstance(key, str) or not key:
            raise _SchemaDefinitionError(f"{path}.properties keys must be non-empty strings")
        compiled_properties[key] = _compile_bounded_schema(child, path=f"{path}.{key}")
    compiled["properties"] = compiled_properties

    required = compiled.get("required", [])
    if not isinstance(required, list) or any(
        not isinstance(item, str) or not item for item in required
    ):
        raise _SchemaDefinitionError(f"{path}.required must be a string list")
    if len(required) != len(set(required)):
        raise _SchemaDefinitionError(f"{path}.required must not contain duplicates")
    if any(item not in compiled_properties for item in required):
        raise _SchemaDefinitionError(f"{path}.required must reference declared properties")
    compiled["required"] = tuple(required)

    additional = compiled.get("additionalProperties", True)
    if not isinstance(additional, bool):
        raise _SchemaDefinitionError(f"{path}.additionalProperties must be boolean")
    compiled["additionalProperties"] = additional

    for key in ("minimum", "maximum"):
        if key in compiled:
            value = compiled[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise _SchemaDefinitionError(f"{path}.{key} must be numeric")
    if "minimum" in compiled and "maximum" in compiled and compiled["minimum"] > compiled["maximum"]:
        raise _SchemaDefinitionError(f"{path} has inverted numeric bounds")

    for key in ("minLength", "maxLength", "minItems", "maxItems"):
        if key in compiled:
            value = compiled[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise _SchemaDefinitionError(f"{path}.{key} must be a non-negative integer")
    for lo, hi in (("minLength", "maxLength"), ("minItems", "maxItems")):
        if lo in compiled and hi in compiled and compiled[lo] > compiled[hi]:
            raise _SchemaDefinitionError(f"{path} has inverted bounds")

    if "pattern" in compiled:
        pattern = compiled["pattern"]
        if not isinstance(pattern, str):
            raise _SchemaDefinitionError(f"{path}.pattern must be a string")
        try:
            compiled["pattern"] = re.compile(pattern)
        except re.error as exc:
            raise _SchemaDefinitionError(f"{path}.pattern is invalid") from exc

    if "enum" in compiled:
        enum = compiled["enum"]
        if not isinstance(enum, list) or not enum:
            raise _SchemaDefinitionError(f"{path}.enum must be a non-empty list")
        compiled["enum"] = tuple(enum)

    if "items" in compiled:
        compiled["items"] = _compile_bounded_schema(compiled["items"], path=f"{path}[]")

    if "uniqueItems" in compiled and not isinstance(compiled["uniqueItems"], bool):
        raise _SchemaDefinitionError(f"{path}.uniqueItems must be boolean")

    return compiled


def _validate_bounded_value(schema: Mapping[str, Any], value: Any, *, path: str = "$") -> None:
    expected = schema.get("type")
    if expected is not None and not _schema_type_matches(str(expected), value):
        raise _SchemaValidationError(f"{path} has the wrong type")

    if "enum" in schema and value not in schema["enum"]:
        raise _SchemaValidationError(f"{path} is outside the allowed values")

    if isinstance(value, dict):
        properties = schema.get("properties", {})
        required = schema.get("required", ())
        for key in required:
            if key not in value:
                raise _SchemaValidationError(f"{path} is missing a required property")
        if schema.get("additionalProperties", True) is False:
            unexpected = set(value) - set(properties)
            if unexpected:
                raise _SchemaValidationError(f"{path} contains an unsupported property")
        for key, child in properties.items():
            if key in value:
                _validate_bounded_value(child, value[key], path=f"{path}.{key}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise _SchemaValidationError(f"{path} is shorter than allowed")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise _SchemaValidationError(f"{path} is longer than allowed")
        pattern = schema.get("pattern")
        if pattern is not None and pattern.search(value) is None:
            raise _SchemaValidationError(f"{path} does not match the required pattern")

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            raise _SchemaValidationError(f"{path} is below the minimum")
        if "maximum" in schema and value > schema["maximum"]:
            raise _SchemaValidationError(f"{path} is above the maximum")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise _SchemaValidationError(f"{path} has too few items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise _SchemaValidationError(f"{path} has too many items")
        if schema.get("uniqueItems") is True:
            encoded = [json.dumps(item, sort_keys=True, separators=(",", ":")) for item in value]
            if len(encoded) != len(set(encoded)):
                raise _SchemaValidationError(f"{path} contains duplicate items")
        item_schema = schema.get("items")
        if item_schema is not None:
            for index, item in enumerate(value):
                _validate_bounded_value(item_schema, item, path=f"{path}[{index}]")


@dataclass(frozen=True, slots=True)
class _BoundedSchemaValidator:
    schema: Mapping[str, Any]

    @classmethod
    def compile(cls, schema: Any) -> "_BoundedSchemaValidator":
        return cls(_compile_bounded_schema(schema))

    def validate(self, value: Any) -> None:
        _validate_bounded_value(self.schema, value)


def _identifier(name: str, value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise ValueError(f"{name} must be a non-empty safe identifier")
    return value


def _identifier_tuple(name: str, values: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be a sequence of safe identifiers")
    normalized = tuple(_identifier(name, value) for value in tuple(values))
    if len(set(normalized)) != len(normalized):
        raise ValueError(f"{name} must not contain duplicates")
    return normalized


def _normalize_json(value: Any, *, path: str = "value") -> Any:
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{path} must not contain NaN or Infinity")
        return value
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError(f"{path} object keys must be strings")
            result[key] = _normalize_json(item, path=f"{path}.{key}")
        return result
    if isinstance(value, list):
        return [_normalize_json(item, path=f"{path}[]") for item in value]
    raise ValueError(f"{path} must contain JSON-compatible values only")


def _json_size(value: Any) -> int:
    try:
        encoded = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("value must be JSON-compatible") from exc
    return len(encoded)


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _bounded_json(
    value: Any, *, name: str, max_bytes: int | None = None,
    require_object: bool,
) -> Any:
    """Normalize one JSON value.

    #4379: ``max_bytes=None`` means no PADIEM byte ceiling. The value is still
    normalized and frozen, so the shape contract is unchanged.
    """
    normalized = _normalize_json(value, path=name)
    if require_object and not isinstance(normalized, dict):
        raise ValueError(f"{name} must be a JSON object")
    if max_bytes is not None and _json_size(normalized) > max_bytes:
        raise ValueError(f"{name} exceeds the configured size limit")
    return _freeze_json(normalized)


@dataclass(frozen=True, slots=True)
class ToolAuthorizationContext:
    app_id: str
    agent_id: str
    granted_auth_scopes: tuple[str, ...] = ()
    user_confirmed_tools: tuple[str, ...] = ()
    externally_authorized_tools: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "app_id", _identifier("app_id", self.app_id))
        object.__setattr__(self, "agent_id", _identifier("agent_id", self.agent_id))
        object.__setattr__(
            self,
            "granted_auth_scopes",
            _identifier_tuple("granted_auth_scopes", self.granted_auth_scopes),
        )
        object.__setattr__(
            self,
            "user_confirmed_tools",
            _identifier_tuple("user_confirmed_tools", self.user_confirmed_tools),
        )
        object.__setattr__(
            self,
            "externally_authorized_tools",
            _identifier_tuple("externally_authorized_tools", self.externally_authorized_tools),
        )


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    tool_id: str
    arguments: Mapping[str, Any]

    def __post_init__(self) -> None:
        object.__setattr__(self, "tool_id", _identifier("tool_id", self.tool_id))
        frozen = _bounded_json(
            self.arguments,
            name="arguments",
            require_object=True,
        )
        object.__setattr__(self, "arguments", frozen)

    def arguments_copy(self) -> dict[str, Any]:
        return _thaw_json(self.arguments)


class ToolHandler(Protocol):
    async def __call__(self, arguments: dict[str, Any]) -> Any: ...


@dataclass(frozen=True, slots=True)
class ToolExecutionResult:
    tool_id: str
    output: Any
    event: ToolEvent

    def __post_init__(self) -> None:
        object.__setattr__(self, "tool_id", _identifier("tool_id", self.tool_id))
        frozen = _bounded_json(
            self.output,
            name="output",
            require_object=False,
        )
        object.__setattr__(self, "output", frozen)
        if not isinstance(self.event, ToolEvent):
            raise ValueError("event must be ToolEvent")
        if self.event.tool_id != self.tool_id:
            raise ValueError("event.tool_id must match tool_id")

    def output_copy(self) -> Any:
        return _thaw_json(self.output)

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "tool_id": self.tool_id,
            "output": self.output_copy(),
            "event": self.event.to_public_dict(),
        }


class ToolHandlerError(RuntimeError):
    """Bounded trusted-adapter failure safe to preserve through ToolRuntime.

    Handler adapters may use this only for reviewed non-secret stage codes and
    messages. Raw provider bodies, credentials and user data must never enter
    either field.
    """

    def __init__(self, code: str, safe_message: str) -> None:
        super().__init__(safe_message)
        self.code = _identifier("tool handler error code", code)
        if not isinstance(safe_message, str) or not safe_message.strip():
            raise ValueError("tool handler safe_message must be non-empty")
        self.safe_message = safe_message.strip()


class ToolRuntimeError(RuntimeError):
    def __init__(
        self,
        code: str,
        safe_message: str,
        *,
        event: ToolEvent | None = None,
    ) -> None:
        super().__init__(safe_message)
        self.code = code
        self.safe_message = safe_message
        self.event = event

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.safe_message,
            "event": self.event.to_public_dict() if self.event is not None else None,
        }


@dataclass(frozen=True, slots=True)
class _RegisteredTool:
    spec: ToolSpec
    handler: Callable[[dict[str, Any]], Awaitable[Any]]
    validator: _BoundedSchemaValidator


class ToolRuntime:
    def __init__(self) -> None:
        self._registry: dict[str, _RegisteredTool] = {}

    @property
    def registered_tool_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._registry))

    def registered_approval_scopes(self, tool_id: str) -> tuple[str, ...]:
        """The immutable REGISTERED tool's declared scopes, not model arguments.

        Used exclusively after this runtime returned an explicit confirmation
        error. The caller must never interpret a scope as a new grant: runtime
        still checks the previously granted auth scopes before pausing.
        """
        registered = self._registry.get(tool_id)
        if registered is None:
            return ()
        return registered.spec.auth_scope

    def register(self, spec: ToolSpec, handler: ToolHandler) -> None:
        if not isinstance(spec, ToolSpec):
            raise ValueError("spec must be ToolSpec")
        if spec.id in self._registry:
            raise ToolRuntimeError(
                "duplicate_tool_registration",
                "A tool with this identifier is already registered.",
            )
        if not callable(handler):
            raise ValueError("handler must be an async callable")
        call_target = handler if inspect.iscoroutinefunction(handler) else getattr(handler, "__call__", None)
        if call_target is None or not inspect.iscoroutinefunction(call_target):
            raise ValueError("handler must be an async callable")

        schema = _thaw_json(spec.input_schema)
        try:
            validator = _BoundedSchemaValidator.compile(schema)
        except _SchemaDefinitionError as exc:
            raise ToolRuntimeError(
                "invalid_tool_schema",
                "The registered tool input schema is invalid.",
            ) from exc

        self._registry[spec.id] = _RegisteredTool(
            spec=spec,
            handler=handler,
            validator=validator,
        )

    def _error(
        self,
        tool_id: str,
        code: str,
        message: str,
        *,
        status: RunStatus,
        error_class: ErrorClass,
        duration_ms: int | None = None,
    ) -> ToolRuntimeError:
        if tool_id.startswith("claw.pc.") and status in (RunStatus.POLICY_BLOCKED, RunStatus.REJECTED):
            pc_refusal_log(tool_id, code)
        return ToolRuntimeError(
            code,
            message,
            event=ToolEvent(
                tool_id=tool_id,
                status=status,
                duration_ms=duration_ms,
                error_class=error_class,
                error_code=code,
            ),
        )

    async def execute(
        self,
        invocation: ToolInvocation,
        agent_profile: AgentProfile,
        authorization: ToolAuthorizationContext,
    ) -> ToolExecutionResult:
        if not isinstance(invocation, ToolInvocation):
            raise ValueError("invocation must be ToolInvocation")
        if not isinstance(agent_profile, AgentProfile):
            raise ValueError("agent_profile must be AgentProfile")
        if not isinstance(authorization, ToolAuthorizationContext):
            raise ValueError("authorization must be ToolAuthorizationContext")

        pc_core_log("runtime_checks", invocation.tool_id, "enter")
        registered = self._registry.get(invocation.tool_id)
        if registered is None:
            raise self._error(
                invocation.tool_id,
                "tool_not_registered",
                "The requested tool is not registered.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        if authorization.agent_id != agent_profile.id:
            raise self._error(
                invocation.tool_id,
                "tool_agent_mismatch",
                "The authorization context does not match the active agent.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        if invocation.tool_id not in agent_profile.allowed_tools:
            raise self._error(
                invocation.tool_id,
                "tool_not_allowed",
                "The active agent is not allowed to use this tool.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        spec = registered.spec
        if spec.owner != "core" and spec.owner != authorization.app_id:
            raise self._error(
                invocation.tool_id,
                "tool_owner_mismatch",
                "The tool is not owned by this application boundary.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        granted = frozenset(authorization.granted_auth_scopes)
        if any(scope not in granted for scope in spec.auth_scope):
            raise self._error(
                invocation.tool_id,
                "tool_auth_scope_missing",
                "The required authorization scope is not granted.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        if (
            spec.approval_policy is ApprovalPolicy.USER_CONFIRMATION
            and invocation.tool_id not in authorization.user_confirmed_tools
        ):
            raise self._error(
                invocation.tool_id,
                "tool_user_confirmation_required",
                "This tool requires explicit user confirmation.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        if (
            spec.approval_policy is ApprovalPolicy.EXTERNAL_AUTHORIZATION
            and invocation.tool_id not in authorization.externally_authorized_tools
        ):
            raise self._error(
                invocation.tool_id,
                "tool_external_authorization_required",
                "This tool requires external authorization.",
                status=RunStatus.POLICY_BLOCKED,
                error_class=ErrorClass.POLICY_BLOCKED,
            )

        pc_core_log("permissions_passed", invocation.tool_id, "done")
        arguments = invocation.arguments_copy()
        try:
            registered.validator.validate(arguments)
        except _SchemaValidationError as exc:
            raise self._error(
                invocation.tool_id,
                "invalid_tool_arguments",
                "Tool arguments did not match the registered input schema.",
                status=RunStatus.REJECTED,
                error_class=ErrorClass.TOOL_VALIDATION_ERROR,
            ) from exc

        pc_core_log("schema_passed", invocation.tool_id, "done")
        pc_core_log("runtime_checks", invocation.tool_id, "done")
        started = time.monotonic()
        try:
            mark_execution_dispatch_started()
            with pc_core_stage("handler_wait_for", invocation.tool_id, timeout=spec.timeout_seconds):
                raw_output = await asyncio.wait_for(
                    registered.handler(arguments),
                    # #4379: a Tool call has no PADIEM deadline. None waits for the
                    # call to finish.
                    timeout=spec.timeout_seconds,
                )
        except asyncio.TimeoutError as exc:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
            raise self._error(
                invocation.tool_id,
                "tool_timeout",
                "The tool did not finish before its configured timeout.",
                status=RunStatus.TIMEOUT,
                error_class=ErrorClass.TOOL_RUNTIME_ERROR,
                duration_ms=duration_ms,
            ) from exc
        except asyncio.CancelledError:
            raise
        except ToolHandlerError as exc:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
            raise self._error(
                invocation.tool_id,
                exc.code,
                exc.safe_message,
                status=RunStatus.FAILED,
                error_class=ErrorClass.TOOL_RUNTIME_ERROR,
                duration_ms=duration_ms,
            ) from exc
        except Exception as exc:
            duration_ms = max(0, int((time.monotonic() - started) * 1000))
            raise self._error(
                invocation.tool_id,
                "tool_execution_failed",
                "The tool execution failed.",
                status=RunStatus.FAILED,
                error_class=ErrorClass.TOOL_RUNTIME_ERROR,
                duration_ms=duration_ms,
            ) from exc

        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        try:
            result = ToolExecutionResult(
                tool_id=invocation.tool_id,
                output=raw_output,
                event=ToolEvent(
                    tool_id=invocation.tool_id,
                    status=RunStatus.COMPLETED,
                    duration_ms=duration_ms,
                ),
            )
        except (TypeError, ValueError) as exc:
            raise self._error(
                invocation.tool_id,
                "invalid_tool_output",
                "The tool returned an invalid or oversized output.",
                status=RunStatus.FAILED,
                error_class=ErrorClass.TOOL_RUNTIME_ERROR,
                duration_ms=duration_ms,
            ) from exc
        return result
