"""Trusted first-party Python client for Padiem AI Engine v1.

This module is Engine-owned transport code. Product/browser layers must not copy
its wire contract or mint approval authority. The caller identity/credential is
server-owned and every request is sent only through an injected internal
transport (normally a Cloudflare Service Binding adapter).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import ipaddress
import json
import re
from types import MappingProxyType
from typing import Any, AsyncIterator, Callable, Mapping, Protocol
from urllib.parse import urlsplit, urlunsplit

from .orchestration_stream import EngineNdjsonContractError, EngineStreamError, decode_orchestration_ndjson

ENGINE_INTERNAL_ORIGIN = "https://padiem-ai-engine.internal"
ENGINE_CONTRACT_MAJOR = 1
ENGINE_CONTRACT_VERSION = "1.0"
ENGINE_EXECUTE_PATH = "/internal/v1/execute"
ENGINE_STREAM_PATH = "/internal/v1/stream"
ENGINE_HEALTH_PATH = "/internal/v1/health"
ENGINE_ORCHESTRATE_PATH = "/internal/v1/orchestrate"
ENGINE_RESEARCH_PATH = "/internal/v1/research"
ENGINE_ORCHESTRATE_STREAM_PATH = "/internal/v1/orchestrate/stream"
ENGINE_ORCHESTRATE_RESUME_PATH = "/internal/v1/orchestrate/resume"
ENGINE_ORCHESTRATE_CANCEL_PATH = "/internal/v1/orchestrate/cancel"
ENGINE_MULTIMODAL_ATTACHMENTS_PATH = "/internal/v1/multimodal/attachments"
ENGINE_DOCUMENT_ADMISSION_PATH = "/internal/v1/documents"

_ENGINE_CALLER_HEADER = "X-Padiem-Engine-Caller"
_ENGINE_CREDENTIAL_HEADER = "X-Padiem-Engine-Credential"
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")
_CONTINUATION_RE = re.compile(r"^cont_[A-Za-z0-9_-]{8,123}$")
_ATTACHMENT_REF_RE = re.compile(r"^att_[A-Za-z0-9_-]{16,120}$")

# Canonical image attachment admission (#3210). Engine surfaces remain the
# single size/media/grammar authority; this client mirrors the same bounded
# contract so malformed requests fail before any network transport.
SUPPORTED_ATTACHMENT_MEDIA_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})
_ATTACHMENT_MAX_IMAGE_BYTES = 4 * 1024 * 1024  # == padiem_ai_core MAX_B14_IMAGE_BYTES
MAX_ATTACHMENT_IMAGE_BASE64_CHARS = ((_ATTACHMENT_MAX_IMAGE_BYTES + 2) // 3) * 4 + 4
_ATTACHMENT_ADMISSION_ALLOWED = frozenset(
    {"session_id", "media_type", "image_base64", "trace_id"}
)
_ATTACHMENT_ADMISSION_REQUIRED = frozenset({"session_id", "media_type", "image_base64"})
_ATTACHMENT_PROJECTION_FIELDS = ("attachment_ref", "media_type", "byte_size", "expires_at")

# COM2 document reference admission (#5881). The Engine route stays the single
# size/media/grammar authority; this client mirrors the bounded shape so a
# malformed reference fails before any transport, and it never rewrites the
# signed ticket values it carries for the product. Pinned against the Engine's
# own module by a drift test so the two copies cannot silently diverge.
FILE_TICKET_HEADER_NAMES = frozenset(
    {"X-Padiem-File-Ticket", "X-Padiem-File-Time", "X-Padiem-File-Proof"}
)
_DOCUMENT_FILE_ID_RE = re.compile(r"^file_[a-f0-9]{32}$")
_DOCUMENT_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_DOCUMENT_TICKET_VALUE_RE = re.compile(r"^[\x20-\x7e]+$")
_DOCUMENT_REF_RE = re.compile(r"^doc_[A-Za-z0-9_-]{16,120}$")
_DOCUMENT_ADMISSION_ALLOWED = frozenset(
    {"session_id", "file_id", "sha256", "file_ticket", "filename"}
)
_DOCUMENT_ADMISSION_REQUIRED = frozenset(
    {"session_id", "file_id", "sha256", "file_ticket"}
)
DOCUMENT_LANE_MEDIA_TYPE = "text/plain"
_DOCUMENT_PROJECTION_FIELDS = (
    "document_ref",
    "media_type",
    "byte_size",
    "expires_at",
    "total_chars",
    "next_offset",
    "window_eof",
)

_EXECUTION_ALLOWED = frozenset(
    {
        "agent",
        "messages",
        "session_id",
        "additional_system_context",
        "trace_id",
        "execution_context",
    }
)
# Execute-only parity with the JavaScript client; Engine owns permission validation.
_EXECUTION_CONTEXT_PERMISSION = frozenset({"context_permission", "context_permission_required"})
_ORCHESTRATION_ALLOWED = _EXECUTION_ALLOWED | frozenset(
    {
        "subject_id",
        "user_credential_ref",
        "declared_plan",
        "pc_tools",
        "pc_action_context",
        "pc_delegation",
        "pc_gateway",
        "pc_first_decision",
        "agent_plan",
        "tool_arguments",
        "recovery_policy",
        "max_retries",
        "require_evidence",
        "require_verification",
    }
)
_ORCHESTRATION_RESUME_ALLOWED = _EXECUTION_ALLOWED | frozenset(
    {
        "continuation_ref",
        "user_credential_ref",
        "decision",
        "subject_id",
        "agent_plan",
        "recovery_policy",
        "max_retries",
    }
)
_DEFERRED_AUTHORITY_FIELDS = frozenset(
    {
        "agent_definition",
        "compiled_agent_profile",
        "tool_authorization",
        "tool_runtime",
        "tool_arguments",
        "pause",
    }
)
_DECISION_FIELDS = frozenset(
    {"decision_id", "pause_id", "outcome", "authority_ref", "evidence_ref", "decided_at"}
)
_CANCEL_ALLOWED = frozenset({"continuation_ref", "reason"})

# #5015: the only authority-adjacent field this client may forward is the
# server-selected PC device hint on the two canonical PC plans. It is a closed
# shape, never a model-chosen device or a general tool argument surface.
_PC_PLAN_AGENT_IDS = frozenset({
    "agent:padiem:claw-pc-query@1",
    "agent:padiem:chat-pc-query@1",
})
_PC_PLAN_STEPS = MappingProxyType({
    "query_drives": (("query_drives", "claw.pc.query_drives"),),
    "files": (
        ("list_files", "claw.pc.list_files"),
        ("read_file", "claw.pc.read_file"),
    ),
    #: #5573: a listing-only request. The plan carries the list step alone, so
    #: the Engine is told not to read; the Engine still refuses ``read_file``
    #: for this hint. The table stays closed: any other shape is refused.
    "files_list": (("list_files", "claw.pc.list_files"),),
    #: #4434: the write lane. Its own shape, so a plan that may change a file is
    #: never also a plan that may read one.
    "files_write": (
        ("write_file", "claw.pc.write_file"),
        ("move_file", "claw.pc.move_file"),
        ("delete_file", "claw.pc.delete_file"),
    ),
    #: #7065: the one-step edit shape. It is deliberately NOT inside the write
    #: tuple: an edit plan may only carry the edit step, so the client refuses a
    #: plan that could write or delete while claiming to change a piece of text.
    "files_edit": (("edit_file", "claw.pc.edit_file"),),
    #: #7603: one folder, one step. The same write scope and approval; it is
    #: its own shape so a mkdir request never carries a file write step.
    "files_mkdir": (("mkdir", "claw.pc.mkdir"),),
    #: One read-only step each: a content search, one row about one path (the
    #: listing shape above), or one byte range of one file.
    "files_search_contents": (("search_contents", "claw.pc.search_contents"),),
    "files_search": (("search_files", "claw.pc.search_files"),),
    "files_chunk": (("read_chunk", "claw.pc.read_file_chunk"),),
    "browser": (
        ("browser_open", "claw.pc.browser_open"),
        ("browser_read", "claw.pc.browser_read"),
        ("browser_screenshot", "claw.pc.browser_screenshot"),
        ("browser_act", "claw.pc.browser_act"),
    ),
})
#: Canonical PC device identity grammar (#5172). This client package has no
#: runtime dependency, so the two patterns are copied verbatim from
#: ``padiem_ai_core.pc_device_identity`` and a parity test proves the copies
#: stay identical to that single authority.
PC_DEVICE_ID_PATTERN = r"^[A-Za-z0-9_.$:@+-]{1,128}$"
PC_MESH_NODE_ID_PATTERN = r"^node/[A-Za-z0-9._-]{0,64}/[A-Za-z0-9_.$:@+-]{1,128}$"
_PC_DEVICE_ID_RE = re.compile(PC_DEVICE_ID_PATTERN)
_PC_MESH_NODE_ID_RE = re.compile(PC_MESH_NODE_ID_PATTERN)


def _is_pc_device_id(value: Any) -> bool:
    """True for the canonical bare or composed Mesh device identity."""
    if not isinstance(value, str) or not value:
        return False
    return bool(
        _PC_DEVICE_ID_RE.fullmatch(value) or _PC_MESH_NODE_ID_RE.fullmatch(value)
    )


def _trusted_pc_tool_arguments(agent_plan: Any, tool_arguments: Any) -> bool:
    """True only for the closed trusted-PC device hint on a canonical plan."""
    if not isinstance(agent_plan, Mapping) or not isinstance(tool_arguments, Mapping):
        return False
    if agent_plan.get("agent_id") not in _PC_PLAN_AGENT_IDS:
        return False
    if len(tool_arguments) != 1 or next(iter(tool_arguments)) not in _PC_PLAN_STEPS:
        return False
    key = next(iter(tool_arguments))
    steps = agent_plan.get("steps")
    expected = _PC_PLAN_STEPS[key]
    if not isinstance(steps, list) or len(steps) != len(expected):
        return False
    for step, (step_id, tool_id) in zip(steps, expected):
        if (
            not isinstance(step, Mapping)
            or step.get("step_id") != step_id
            or step.get("tool_id") != tool_id
        ):
            return False
    entry = tool_arguments[key]
    if not isinstance(entry, Mapping) or set(entry) != {"device_id"}:
        return False
    device_id = entry.get("device_id")
    return _is_pc_device_id(device_id)

ORCHESTRATION_FIELD_PARITY = MappingProxyType(
    {
        "app_id": "CLIENT_OWNED_AND_INJECTED",
        "agent": "SUPPORTED_AND_MAPPED",
        "messages": "SUPPORTED_AND_MAPPED",
        "session_id": "SUPPORTED_AND_MAPPED",
        "additional_system_context": "SUPPORTED_AND_MAPPED",
        "trace_id": "SUPPORTED_AND_MAPPED",
        "execution_context": "SUPPORTED_AND_MAPPED",
        "subject_id": "SUPPORTED_AND_MAPPED",
        "agent_plan": "SUPPORTED_AND_MAPPED",
        "declared_plan": "PC_REQUEST_SCOPE_DECLARATION_ONLY",
        "pc_action_context": "PC_ROLE_EVIDENCE_ONLY",
        "pc_delegation": "PC_OWNER_SETTINGS_ONLY",
        "pc_gateway": "PC_SERVER_EXTERNAL_SOURCE_ONLY",
        "pc_first_decision": "PC_READ_STEP_PROPOSAL_ONLY",
        "recovery_policy": "SUPPORTED_AND_MAPPED",
        "max_retries": "SUPPORTED_AND_MAPPED",
        "require_evidence": "SUPPORTED_AND_MAPPED",
        "require_verification": "SUPPORTED_AND_MAPPED",
        "continuation_ref": "RESUME_ONLY_SUPPORTED_AND_MAPPED",
        "decision": "RESUME_ONLY_SUPPORTED_AND_MAPPED",
        "reason": "CANCEL_ONLY_SUPPORTED_AND_MAPPED",
        "agent_definition": "EXPLICITLY_DEFERRED_AND_REJECTED",
        "compiled_agent_profile": "EXPLICITLY_DEFERRED_AND_REJECTED",
        "tool_authorization": "EXPLICITLY_DEFERRED_AND_REJECTED",
        "tool_runtime": "EXPLICITLY_DEFERRED_AND_REJECTED",
        "tool_arguments": "TRUSTED_PC_PLAN_DEVICE_HINT_ONLY",
        "pause": "UNSUPPORTED_AND_NOT_EXPOSED",
    }
)


class PadiemAiEngineClientError(ValueError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = bool(retryable)
        self.metadata = dict(metadata) if isinstance(metadata, Mapping) else None


@dataclass(frozen=True, slots=True)
class EngineTransportResponse:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if isinstance(self.status, bool) or not isinstance(self.status, int) or not 100 <= self.status <= 599:
            raise ValueError("status must be an HTTP status integer")
        if not isinstance(self.body, bytes):
            raise ValueError("body must be bytes")
        if not isinstance(self.headers, Mapping):
            raise ValueError("headers must be a mapping")


@dataclass(frozen=True, slots=True)
class EngineStreamTransportResponse:
    status: int
    chunks: AsyncIterator[bytes]
    headers: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EngineRunStream:
    """A committed completed-answer stream (HTTP 200 already negotiated)."""

    status: int
    headers: Mapping[str, str]
    events: AsyncIterator[dict[str, Any]]


class EngineTransport(Protocol):
    async def request(
        self,
        *,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
    ) -> EngineTransportResponse: ...


def _safe_identifier(name: str, value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise PadiemAiEngineClientError(
            "invalid_client_configuration",
            f"{name} must be a bounded safe identifier",
        )
    return value


def _credential(value: Any) -> str:
    if not isinstance(value, str) or not 32 <= len(value.encode("utf-8")) <= 512:
        raise PadiemAiEngineClientError(
            "invalid_client_configuration",
            "credential must contain 32 to 512 bytes",
        )
    return value


def _transport(value: Any) -> EngineTransport:
    if value is None or not callable(getattr(value, "request", None)):
        raise PadiemAiEngineClientError(
            "invalid_engine_transport",
            "Engine transport must provide async request()",
        )
    return value


def _execution_context(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "execution_context must be an object"
        )
    data = dict(value)
    allowed = {"trace_id", "idempotency_key", "timeout_seconds"}
    if set(data) - allowed:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "execution_context contains unsupported fields"
        )
    if "trace_id" not in data:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "execution_context.trace_id is required"
        )
    normalized: dict[str, Any] = {
        "trace_id": _safe_identifier("execution_context.trace_id", data["trace_id"])
    }
    if "idempotency_key" in data:
        key = data["idempotency_key"]
        if not isinstance(key, str) or not _IDEMPOTENCY_RE.fullmatch(key):
            raise PadiemAiEngineClientError(
                "invalid_engine_request",
                "execution_context.idempotency_key must be a bounded safe identifier",
            )
        normalized["idempotency_key"] = key
    if "timeout_seconds" in data:
        timeout = data["timeout_seconds"]
        # #4379: an explicit null means the execution carries no PADIEM deadline.
        if timeout is not None and (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not 1 <= float(timeout) <= 3600
        ):
            raise PadiemAiEngineClientError(
                "invalid_engine_request",
                "execution_context.timeout_seconds must be a positive number or None",
            )
        normalized["timeout_seconds"] = timeout
    return normalized


def _decision(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise PadiemAiEngineClientError("invalid_engine_request", "decision must be an object")
    data = dict(value)
    if set(data) != _DECISION_FIELDS:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "decision must contain the exact trusted decision fields"
        )
    for name in ("decision_id", "pause_id", "authority_ref", "evidence_ref"):
        _safe_identifier(f"decision.{name}", data[name])
    if data["outcome"] not in {"approved", "denied"}:
        raise PadiemAiEngineClientError("invalid_engine_request", "decision.outcome is invalid")
    decided_at = data["decided_at"]
    if not isinstance(decided_at, str):
        raise PadiemAiEngineClientError("invalid_engine_request", "decision.decided_at is invalid")
    try:
        parsed = datetime.fromisoformat(decided_at)
    except ValueError:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "decision.decided_at is invalid"
        ) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "decision.decided_at must be timezone-aware"
        )
    return data



def _pc_tools_context(data, app_id):
    value = data["pc_tools"]
    if (
        app_id not in {"padiem-chat", "b54-padiem-claw"}
        or not data.get("subject_id") or not data.get("session_id")
        or data.get("agent_plan") is not None
        or "tool_arguments" in data or "declared_plan" in data
        or not isinstance(value, Mapping) or set(value) != {"device_id", "allowed_scopes"}
        or not _is_pc_device_id(value.get("device_id"))
    ):
        raise PadiemAiEngineClientError("invalid_engine_request", "PC tools context is invalid")
    scopes = value["allowed_scopes"]
    if (not isinstance(scopes, list) or not scopes or len(scopes) > len(_PC_PLAN_STEPS)
        or any(not isinstance(v, str) or v not in _PC_PLAN_STEPS for v in scopes)
        or len(set(scopes)) != len(scopes)):
        raise PadiemAiEngineClientError("invalid_engine_request", "PC tools scopes are invalid")
    return {"device_id": value["device_id"], "allowed_scopes": list(scopes)}


#: Parity copy of padiem_ai_core.pc_first_decision: this client carries no shared package.
_PC_FIRST_DECISION_ARGUMENTS = {
    "claw.pc.query_drives": frozenset(),
    "claw.pc.list_files": frozenset({"path"}),
    "claw.pc.search_files": frozenset({"path", "query"}),
    "claw.pc.read_file": frozenset({"path"}),
}


def _pc_first_decision(data: Mapping[str, Any], app_id: str) -> dict[str, Any]:
    """One read step the Chat server proposes for its own canonical PC plan."""
    value, plan = data["pc_first_decision"], data.get("agent_plan")
    arguments = value.get("arguments") if isinstance(value, Mapping) else None
    plain = value.get("plain") if isinstance(value, Mapping) else None
    if (app_id != "padiem-chat" or "pc_gateway" in data or "pc_tools" in data or "declared_plan" in data
            or not isinstance(plan, Mapping) or plan.get("agent_id") != "agent:padiem:chat-pc-query@1"
            or not isinstance(value, Mapping) or set(value) - {"plain"} != {"tool_id", "arguments"}
            or not isinstance(value["tool_id"], str) or value["tool_id"] not in _PC_FIRST_DECISION_ARGUMENTS
            or not isinstance(arguments, Mapping)
            or set(arguments) != _PC_FIRST_DECISION_ARGUMENTS[value["tool_id"]]
            or any(not isinstance(item, str) or not item.strip() or not item.isprintable()
                   for item in arguments.values())
            or ("plain" in value and (
                value["tool_id"] == "claw.pc.read_file" or not isinstance(plain, Mapping)
                or set(plain) != {"pc", "language"} or plain["language"] not in ("ko", "en")
                or not isinstance(plain["pc"], str) or not plain["pc"].strip() or not plain["pc"].isprintable()))):
        raise PadiemAiEngineClientError("invalid_engine_request", "PC first decision is invalid")
    return {"tool_id": value["tool_id"], "arguments": dict(arguments),
            **({"plain": dict(plain)} if "plain" in value else {})}


def _pc_action_context(value: Any) -> list[dict[str, Any]]:
    """Preserve product-supplied roles without importing the Engine runtime."""
    invalid = PadiemAiEngineClientError("invalid_engine_request", "PC action context is invalid")
    if not isinstance(value, (list, tuple)):
        raise invalid
    records = []
    for record in value:
        if (
            not isinstance(record, Mapping) or not {"role", "content"} <= set(record)
            or set(record) - {"role", "content", "source", "visible", "paths"}
            or not isinstance(record.get("role"), str)
            or record.get("role") not in {"user", "assistant", "tool_result"}
            or not isinstance(record.get("content"), str)
            or ("source" in record and (
                not isinstance(record["source"], str)
                or record["source"] not in {"list", "file", "web", "mail", "unknown"}
            ))
            or ("visible" in record and type(record["visible"]) is not bool)
        ):
            raise invalid
        if "paths" in record and (
            not isinstance(record["paths"], (list, tuple))
            or any(not isinstance(path, str) or not path.strip() for path in record["paths"])
        ):
            raise invalid
        copied = dict(record)
        if "paths" in copied:
            copied["paths"] = list(copied["paths"])
        records.append(copied)
    return records


# The client stays dependency-free. This closed schema mirrors
# padiem_ai_core.pc_delegation; parity tests cover normalization and rejection.
_PC_DELEGATION_ACTIONS = frozenset({"write", "move", "delete"})
_PC_DELEGATION_RULE_KEYS = {"id", "device_id", "folder", "actions", "mode", "enabled"}


def _pc_delegation_path(value: Any) -> str:
    """Normalize path spelling without resolving, widening or guessing a root."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("PC delegation folder is required")
    path = value.strip().replace("\\", "/")
    if any(ord(char) < 32 or ord(char) == 127 for char in path) or any(char in path for char in '*?"<>|'):
        raise ValueError("PC delegation folder is invalid")
    prefix = ""
    if re.match(r"^[A-Za-z]:", path):
        if len(path) > 2 and path[2] != "/":
            raise ValueError("Drive-relative delegation folders are ambiguous")
        prefix, path = path[0].upper() + ":/", path[2:].lstrip("/")
    elif path.startswith("//"):
        prefix, path = "//", path[2:]
    elif path.startswith("/"):
        prefix, path = "/", path[1:]
    if ":" in path:
        raise ValueError("PC delegation folder is invalid")
    parts = [part for part in path.split("/") if part not in {"", "."}]
    if ".." in parts:
        raise ValueError("PC delegation folder cannot traverse parents")
    if prefix == "//" and len(parts) < 2:
        raise ValueError("A network delegation folder needs a server and share")
    # Windows aliases with trailing spaces/dots would make lexical boundaries
    # disagree with the filesystem; ask for their unambiguous spelling instead.
    if any(part != part.rstrip(" .") for part in parts):
        raise ValueError("PC delegation folder spelling is ambiguous")
    return prefix + "/".join(parts) if prefix or parts else "."


def _pc_delegation_identifier(value: Any) -> str:
    if not isinstance(value, str) or not value or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError("PC delegation identity is invalid")
    return value


def _parse_pc_delegation(value: Any) -> dict[str, Any] | None:
    """Validate a snapshot; ``available`` is reserved for the server loader.

    A missing snapshot or a real empty configuration retains the existing
    behavior. A failed store read is explicitly ``available=False`` and must
    never be converted into an empty/default configuration by a caller.
    """
    if value is None:
        return None
    if (not isinstance(value, Mapping) or not {"version", "rules"} <= set(value)
            or set(value) - {"version", "rules", "available"}
            or type(value["version"]) is not int or value["version"] != 1
            or not isinstance(value["rules"], (list, tuple))):
        raise ValueError("PC delegation snapshot is invalid")
    result: dict[str, Any] = {"version": 1, "rules": []}
    if "available" in value:
        if type(value["available"]) is not bool:
            raise ValueError("PC delegation availability is invalid")
        result["available"] = value["available"]
    seen = set()
    for rule in value["rules"]:
        if not isinstance(rule, Mapping) or set(rule) != _PC_DELEGATION_RULE_KEYS:
            raise ValueError("PC delegation rule is invalid")
        identifier = _pc_delegation_identifier(rule["id"])
        if identifier in seen:
            raise ValueError("PC delegation rule identifiers must be unique")
        seen.add(identifier)
        actions = rule["actions"]
        if (not isinstance(actions, (list, tuple)) or not actions
                or any(not isinstance(action, str) or action not in _PC_DELEGATION_ACTIONS for action in actions)
                or len(set(actions)) != len(actions)):
            raise ValueError("Only PC file actions can be delegated")
        if not isinstance(rule["mode"], str) or rule["mode"] not in {"allow", "ask"} or type(rule["enabled"]) is not bool:
            raise ValueError("PC delegation rule mode is invalid")
        result["rules"].append({
            "id": identifier, "device_id": _pc_delegation_identifier(rule["device_id"]),
            "folder": _pc_delegation_path(rule["folder"]),
            "actions": list(actions), "mode": rule["mode"], "enabled": rule["enabled"],
        })
    return result


def _pc_delegation(value: Any) -> dict[str, Any]:
    try:
        if value is None:
            raise ValueError("An explicit policy must be an object")
        return _parse_pc_delegation(value)
    except (TypeError, ValueError):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "PC delegation policy is invalid",
        ) from None


# Dependency-free mirrors of Core's PC browser address rule and PC gateway provenance.
def _own_pc_browser_host(host: str | None) -> str | None:
    if host == "localhost":
        return host
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return None
    if address.version == 4:
        return str(address) if address.is_loopback else None
    return "[::1]" if address == ipaddress.IPv6Address("::1") else None


def _normalize_gateway_browser_url(value: str) -> str:
    """Mirror ``padiem_ai_core.pc_browser_url.normalize_pc_browser_url``.

    Core decides and the Engine checks again with it; a parity test holds this
    copy equal, so the client needs no runtime dependency. It performs no DNS
    lookup and does not claim DNS-rebinding protection.
    """

    if not isinstance(value, str):
        raise ValueError("URL must be a string")
    raw = value.strip()
    if not raw or len(raw) > 2048 or any(ord(ch) < 32 for ch in raw):
        raise ValueError("URL is empty, too long, or contains control characters")

    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL is malformed") from exc

    if "\\" in parsed.netloc:
        raise ValueError("URL host is invalid")
    if parsed.scheme.lower() not in {"http", "https"}:
        raise ValueError("only http/https URLs are allowed")
    if not parsed.hostname:
        raise ValueError("URL host is required")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("URL userinfo is not allowed")
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("URL port is invalid")

    own_pc = _own_pc_browser_host(parsed.hostname)
    if own_pc is not None:
        netloc = own_pc if port is None else f"{own_pc}:{port}"
        return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))

    host = parsed.hostname.rstrip(".").lower()
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("URL host is invalid") from exc

    if (
        ascii_host == "localhost"
        or ascii_host == "localhost.localdomain"
        or ascii_host == "metadata.google.internal"
        or any(ascii_host.endswith(suffix) for suffix in (".localhost", ".local", ".internal", ".lan", ".home"))
    ):
        raise ValueError("internal network hosts are not allowed")

    try:
        address = ipaddress.ip_address(ascii_host)
    except ValueError:
        if re.fullmatch(r"[0-9.]+", ascii_host):
            raise ValueError("ambiguous numeric host notation is not allowed")
    else:
        mapped = getattr(address, "ipv4_mapped", None)
        candidate = mapped or address
        if not candidate.is_global:
            raise ValueError("non-global IP addresses are not allowed")

    netloc = ascii_host
    if ":" in ascii_host:
        netloc = f"[{ascii_host}]"
    if port is not None:
        netloc = f"{netloc}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))


# Mirror padiem_ai_core.pc_document_selectors: this transport client must
# remain independently importable, with no additional runtime dependencies.
_PC_PDF_MAX_PAGES = 10
_PC_XLSX_MAX_CELLS = 2000
_PC_XLSX_RANGE_RE = re.compile(r"([A-Z]{1,3})([1-9][0-9]{0,6}):([A-Z]{1,3})([1-9][0-9]{0,6})\Z")


def _valid_pdf_selection(page, count):
    return (type(page) is int and type(count) is int
            and 1 <= page <= (1 << 40) and count >= 1)  # syntax only; Chat verifies caller grade


def _valid_xlsx_selection(sheet, cell_range):
    if (not isinstance(sheet, str) or not 0 < len(sheet) <= 128
            or any(ord(c) < 32 for c in sheet)
            or not isinstance(cell_range, str) or len(cell_range) > 32):
        return False
    match = _PC_XLSX_RANGE_RE.fullmatch(cell_range)
    if not match:
        return False
    a, start, b, end = match.groups()
    def number(text):
        value = 0
        for char in text:
            value = value * 26 + ord(char) - 64
        return value
    x, y = number(a), number(b)
    row_start, row_end = int(start), int(end)
    return (1 <= x <= y <= 16384 and 1 <= row_start <= row_end <= 1048576
            )  # syntax only; Chat verifies caller grade


_PC_GATEWAY_TOOLS = {
    "claw.pc.list_files": {"path", "depth", "offset", "cursor"},
    "claw.pc.read_file": {"path"},
    "claw.pc.write_file": {"path", "content", "mode"},
    # #7065: change part of an existing file; the same write authority.
    "claw.pc.edit_file": {"path", "old_text", "new_text", "replace_all"},
    "claw.pc.move_file": {"path", "destination"},
    "claw.pc.delete_file": {"path"},
    "claw.pc.mkdir": {"path"},
    # Read-only additions: the Engine's own recursive name search, content
    # search and range read.
    "claw.pc.search_files": {"path", "cursor", "page_size", "cancel"},
    "claw.pc.search_contents": {"path", "cursor", "page_size", "cancel"},
    "claw.pc.read_file_chunk": {"path", "offset", "length", "start_line", "line_count", "page", "page_count", "sheet", "range", "xlsx_list"},
    "claw.pc.browser_open": {"url"},
    "claw.pc.browser_read": set(),
    "claw.pc.browser_screenshot": set(),
    "claw.pc.browser_act": {"action", "text", "role", "name", "value"},
}
_PC_GATEWAY_BROWSER_TOOLS = frozenset(name for name in _PC_GATEWAY_TOOLS if name.startswith("claw.pc.browser_"))
#: 2026-11-04: the read-only file tools may answer after the first request, and
#: the same tool continues that dispatch by job id. This is the only other
#: argument shape those two tools accept, and the client keeps its own closed
#: check so a widened shape has to be named here too.
_PC_GATEWAY_RESUME_TOOLS = frozenset({
    "claw.pc.list_files", "claw.pc.read_file", "claw.pc.search_files",
    "claw.pc.search_contents",
})
_PC_GATEWAY_FILE_RECEIPT_TOOLS = _PC_GATEWAY_RESUME_TOOLS | {
    "claw.pc.read_file_chunk", "claw.pc.write_file", "claw.pc.edit_file",
}
#: The tools whose search text travels beside the tool id, never as an argument.
_PC_GATEWAY_SEARCH_TOOLS = frozenset({"claw.pc.list_files", "claw.pc.search_contents",
                                     "claw.pc.search_files"})
_PC_GATEWAY_PAGED_SEARCH_TOOLS = _PC_GATEWAY_SEARCH_TOOLS - {"claw.pc.list_files"}
_PC_GATEWAY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_PC_GATEWAY_JOB_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")
# Keep the standalone client dependency-free. Chat verifies caller grade.
_PC_GATEWAY_WALK_CURSOR = re.compile(r"walk_[0-9a-f]{32}\Z")
_PC_GATEWAY_SEARCH_CURSOR = re.compile(r"(?:walk_)?[0-9a-f]{32}\Z")


def _parse_pc_gateway(value):
    if value is None:
        return None
    required = {"version", "source", "token_id", "request_id", "tool_id", "arguments"}
    if (not isinstance(value, Mapping) or not required <= set(value)
            or set(value) - required - {"approval_id", "search_query", "browser_context", "confirm_writes",
                                        "unbounded_wait", "response_due_ms", "file_receipt", "file_retry_fingerprint"}
            or type(value["version"]) is not int or value["version"] != 1
            or value["source"] != "mcp"):
        raise ValueError("Invalid PC gateway provenance")
    if "confirm_writes" in value and type(value["confirm_writes"]) is not bool:
        raise ValueError("Invalid PC gateway write confirmation policy")
    if "unbounded_wait" in value and type(value["unbounded_wait"]) is not bool:
        raise ValueError("Invalid PC gateway wait policy")
    if "response_due_ms" in value and (
        value.get("unbounded_wait") is not True or type(value["response_due_ms"]) is not int
        or not 0 < value["response_due_ms"] < 2**53
    ):
        raise ValueError("Invalid PC gateway response deadline")
    for key in ("token_id", "request_id", "approval_id"):
        if key in value and (not isinstance(value[key], str) or not _PC_GATEWAY_ID.fullmatch(value[key])):
            raise ValueError("Invalid PC gateway reference")
    tool = value["tool_id"]
    args = value["arguments"]
    if (not isinstance(tool, str) or tool not in _PC_GATEWAY_TOOLS
            or not isinstance(args, Mapping)
            or any(not isinstance(item, str)
                   and not (tool == "claw.pc.edit_file" and key == "replace_all"
                            and isinstance(item, bool))
                   and not (tool == "claw.pc.read_file_chunk" and key in {"offset", "length", "start_line", "line_count", "page", "page_count"}
                            and type(item) is int)
                   and not (tool == "claw.pc.read_file_chunk" and key == "xlsx_list" and item is True)
                   and not (tool == "claw.pc.list_files" and key in {"depth", "offset"}
                            and type(item) is int)
                   and not (tool in _PC_GATEWAY_PAGED_SEARCH_TOOLS and (
                       key == "page_size" and type(item) is int
                       or key == "cancel" and type(item) is bool))
                   for key, item in args.items())):
        raise ValueError("Invalid PC gateway tool arguments")
    if "file_receipt" in value and (
        value["file_receipt"] is not True or tool not in _PC_GATEWAY_FILE_RECEIPT_TOOLS
    ):
        raise ValueError("Invalid PC file receipt policy")
    if "file_retry_fingerprint" in value:
        fingerprint = value["file_retry_fingerprint"]
        if (value.get("file_receipt") is not True or "job_id" in args or not isinstance(fingerprint, str)
                or re.fullmatch(r"[0-9a-f]{64}", fingerprint) is None):
            raise ValueError("Invalid PC file retry fingerprint")
    browser = tool in _PC_GATEWAY_BROWSER_TOOLS
    if tool == "claw.pc.browser_act":
        if (not set(args) <= _PC_GATEWAY_TOOLS[tool] or args.get("action") not in {"click", "type"}
                or not (args.get("text", "").strip() or args.get("name", "").strip())
                or (args.get("action") == "type" and not args.get("value"))):
            raise ValueError("Invalid PC browser action")
    elif tool in _PC_GATEWAY_RESUME_TOOLS and set(args) == {"job_id"}:
        if _PC_GATEWAY_JOB_ID.fullmatch(args["job_id"]) is None:
            raise ValueError("Invalid PC gateway job id")
    elif set(args) != _PC_GATEWAY_TOOLS[tool] and not (
            tool == "claw.pc.edit_file"
            and set(args) == _PC_GATEWAY_TOOLS[tool] - {"replace_all"}) and not (
            tool == "claw.pc.write_file"
            and set(args) == _PC_GATEWAY_TOOLS[tool] - {"mode"}) and not (
            # A range read may leave out the length, and it may leave out both
            # numbers entirely, which is the whole-file read it always was. A
            # listing may carry its depth the same way: the key set only grows
            # toward the admitted keys, and every value is re-checked below.
            tool in _PC_GATEWAY_PAGED_SEARCH_TOOLS | {"claw.pc.read_file_chunk", "claw.pc.list_files"}
            and {"path"} <= set(args)
            and set(args) <= _PC_GATEWAY_TOOLS[tool]):
        raise ValueError("Invalid PC gateway tool arguments")
    if tool in _PC_GATEWAY_PAGED_SEARCH_TOOLS and (
            ("cursor" in args and _PC_GATEWAY_SEARCH_CURSOR.fullmatch(args["cursor"]) is None)
            or ("page_size" in args and (type(args["page_size"]) is not int or not 1 <= args["page_size"] <= 50))  # tier-limit-keep: 3 mirrors the receiving-side page rows (SEARCH_PAGE_ROWS); this package has no core dependency
            or ("cancel" in args and (type(args["cancel"]) is not bool
                                      or args["cancel"] and "cursor" not in args))):
        raise ValueError("Invalid PC gateway tool arguments")
    if tool == "claw.pc.list_files":
        depth, offset = args.get("depth", 1), args.get("offset", 0)
        if (type(depth) is not int or depth < 1 or type(offset) is not int or offset < 0
                or depth > 1 and offset
                or ("cursor" in args and (
                    depth == 1 or _PC_GATEWAY_WALK_CURSOR.fullmatch(args["cursor"]) is None))):
            raise ValueError("Invalid PC gateway tool arguments")
    if tool == "claw.pc.read_file_chunk":
        line_mode = "start_line" in args or "line_count" in args
        pdf_mode = "page" in args or "page_count" in args
        xlsx_mode = "sheet" in args or "range" in args
        xlsx_list_mode = "xlsx_list" in args
        if sum((line_mode, pdf_mode, xlsx_mode, xlsx_list_mode)) > 1:
            raise ValueError("Mixed PC range arguments")
        if xlsx_list_mode:
            if (set(args) != {"path", "xlsx_list"} or args["xlsx_list"] is not True
                    or not args["path"].lower().endswith(".xlsx")):
                raise ValueError("Invalid PC gateway XLSX metadata request")
        elif pdf_mode:
            if (set(args) != {"path", "page", "page_count"}
                    or not _valid_pdf_selection(args["page"], args["page_count"])):
                raise ValueError("Invalid PC gateway PDF range")
        elif xlsx_mode:
            if (set(args) != {"path", "sheet", "range"}
                    or not _valid_xlsx_selection(args["sheet"], args["range"])):
                raise ValueError("Invalid PC gateway XLSX range")
        elif line_mode:
            if (set(args) != {"path", "start_line", "line_count"}
                    or type(args["start_line"]) is not int
                    or not 1 <= args["start_line"] <= (1 << 40)
                    or type(args["line_count"]) is not int
                    or not 1 <= args["line_count"] <= 1000):
                raise ValueError("Invalid PC gateway line range")
        elif any(key in args and (type(args[key]) is not int or args[key] < 0)
                 for key in ("offset", "length")):
            raise ValueError("Invalid PC gateway tool arguments")
    if tool == "claw.pc.write_file" and args.get("mode", "overwrite") not in (
            "overwrite", "append"):
        raise ValueError("Invalid PC gateway write mode")
    if browser:
        if "approval_id" in value or "search_query" in value:
            raise ValueError("Browser confirmation must use ordinary first-party conversation")
        if tool == "claw.pc.browser_open":
            _normalize_gateway_browser_url(args["url"])
    elif "path" in args and (not args["path"].strip()
                             or ("destination" in args and not args["destination"].strip())):
        raise ValueError("Invalid PC gateway path")
    if "browser_context" in value:
        context = value["browser_context"]
        if not browser or not isinstance(context, Mapping) or set(context) != {"url"}:
            raise ValueError("Invalid PC browser context")
        _normalize_gateway_browser_url(context["url"])
    if "search_query" in value and (tool not in _PC_GATEWAY_SEARCH_TOOLS
            or not isinstance(value["search_query"], str) or not value["search_query"].strip()):
        raise ValueError("Invalid PC gateway search")
    result = {**dict(value), "arguments": dict(args)}
    if "browser_context" in result:
        result["browser_context"] = {"url": _normalize_gateway_browser_url(result["browser_context"]["url"])}
    return result


def _run_payload(app_id: str, request: Any, *, allowed: frozenset[str]) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise PadiemAiEngineClientError("invalid_engine_request", "Engine request must be an object")
    data = dict(request)
    deferred = set(data) & _DEFERRED_AUTHORITY_FIELDS
    if deferred:
        # The closed trusted-PC device hint is the one reviewed exception; every
        # other authority-bearing field stays rejected before transport.
        allowed_deferred = (
            {"tool_arguments"}
            if _trusted_pc_tool_arguments(
                data.get("agent_plan"), data.get("tool_arguments")
            )
            else set()
        )
        if deferred - allowed_deferred:
            raise PadiemAiEngineClientError(
                "unsupported_orchestration_field",
                "Engine authority-bearing fields are not client-supplied in this contract version",
            )
    if set(data) - allowed:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine request contains unsupported fields"
        )
    if "context_permission" in data and not isinstance(data["context_permission"], Mapping):
        raise PadiemAiEngineClientError("invalid_engine_request", "Context permission must be an object")
    if "context_permission_required" in data and not isinstance(data["context_permission_required"], bool):
        raise PadiemAiEngineClientError("invalid_engine_request", "Context permission required flag must be boolean")
    if "declared_plan" in data:
        declared = data["declared_plan"]
        if not isinstance(declared, str) or declared not in _PC_PLAN_STEPS:
            raise PadiemAiEngineClientError(
                "invalid_engine_request", "declared_plan must name a supported PC request scope"
            )
    if "agent" not in data or "messages" not in data:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine request requires agent and messages"
        )
    payload: dict[str, Any] = {"app_id": app_id, "agent": data["agent"], "messages": data["messages"]}
    for name in (
        "session_id",
        "additional_system_context",
        "trace_id",
        "subject_id",
        "agent_plan",
        "declared_plan",
        "tool_arguments",
        "recovery_policy",
        "max_retries",
        "require_evidence",
        "require_verification",
        "continuation_ref",
        "context_permission",
        "context_permission_required",
    ):
        if name in data:
            payload[name] = data[name]
    if "user_credential_ref" in data:
        ref = data["user_credential_ref"]
        if app_id != "padiem-chat" or not isinstance(ref, str) or not ref:
            raise PadiemAiEngineClientError("invalid_engine_request", "User credential reference is invalid")
        payload["user_credential_ref"] = ref
    if "pc_tools" in data:
        payload["pc_tools"] = _pc_tools_context(data, app_id)
    if "pc_action_context" in data:
        payload["pc_action_context"] = _pc_action_context(data["pc_action_context"])
    if "pc_delegation" in data:
        plan = data.get("agent_plan")
        steps = plan.get("steps") if isinstance(plan, Mapping) else None
        shape = tuple((step.get("step_id"), step.get("tool_id")) for step in steps) if (
            isinstance(steps, list) and all(isinstance(step, Mapping) for step in steps)
        ) else None
        agent_id = {"padiem-chat": "agent:padiem:chat-pc-query@1",
                    "b54-padiem-claw": "agent:padiem:claw-pc-query@1"}.get(app_id)
        if "pc_tools" not in payload and not (
            agent_id is not None and isinstance(plan, Mapping) and plan.get("agent_id") == agent_id
            and shape in _PC_PLAN_STEPS.values()
        ):
            raise PadiemAiEngineClientError("invalid_engine_request", "PC delegation requires a canonical PC request")
        payload["pc_delegation"] = _pc_delegation(data["pc_delegation"])
    if "pc_gateway" in data:
        plan = data.get("agent_plan")
        steps = plan.get("steps") if isinstance(plan, Mapping) else None
        shape = tuple((step.get("step_id"), step.get("tool_id")) for step in steps) if (
            isinstance(steps, list) and all(isinstance(step, Mapping) for step in steps)
        ) else None
        try:
            gateway = _parse_pc_gateway(data["pc_gateway"])
            if (app_id != "padiem-chat" or data.get("pc_action_context") != [] or "pc_tools" in data
                    or not isinstance(plan, Mapping) or plan.get("agent_id") != "agent:padiem:chat-pc-query@1"
                    or shape not in _PC_PLAN_STEPS.values() or gateway is None
                    or gateway["tool_id"] not in {item[1] for item in shape}):
                raise ValueError("Invalid gateway lane")
            payload["pc_gateway"] = gateway
        except (TypeError, ValueError):
            raise PadiemAiEngineClientError("invalid_engine_request", "PC gateway request is invalid") from None
    if "pc_first_decision" in data:
        payload["pc_first_decision"] = _pc_first_decision(data, app_id)
    if "execution_context" in data:
        payload["execution_context"] = _execution_context(data["execution_context"])
    if "decision" in data:
        payload["decision"] = _decision(data["decision"])
    return payload


def _cancel_payload(app_id: str, request: Any) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise PadiemAiEngineClientError("invalid_engine_request", "Engine cancel request must be an object")
    data = dict(request)
    if set(data) - _CANCEL_ALLOWED:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine cancel request contains unsupported fields"
        )
    ref = data.get("continuation_ref")
    if not isinstance(ref, str) or not _CONTINUATION_RE.fullmatch(ref):
        raise PadiemAiEngineClientError("invalid_engine_request", "continuation_ref is required")
    payload = {"app_id": app_id, "continuation_ref": ref}
    if "reason" in data:
        reason = data["reason"]
        if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 256:
            raise PadiemAiEngineClientError(
                "invalid_engine_request", "cancel reason must be a bounded non-empty string"
            )
        payload["reason"] = reason
    return payload


def _attachment_admission_payload(app_id: str, request: Any) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine attachment request must be an object"
        )
    data = dict(request)
    if set(data) - _ATTACHMENT_ADMISSION_ALLOWED:
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Engine attachment request contains unsupported fields",
        )
    if _ATTACHMENT_ADMISSION_REQUIRED - set(data):
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Engine attachment request is missing required fields",
        )
    session_id = _safe_identifier("session_id", data["session_id"])
    media_type = data["media_type"]
    if (
        not isinstance(media_type, str)
        or media_type.strip().lower() not in SUPPORTED_ATTACHMENT_MEDIA_TYPES
    ):
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Engine attachment media_type is not a supported image type",
        )
    image_base64 = data["image_base64"]
    if not isinstance(image_base64, str):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine attachment payload must be a base64 string"
        )
    if len(image_base64) > MAX_ATTACHMENT_IMAGE_BASE64_CHARS:
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Image attachment payload exceeds the bounded multimodal base64 size",
        )
    payload: dict[str, Any] = {
        "app_id": app_id,
        "session_id": session_id,
        "media_type": media_type.strip().lower(),
        "image_base64": image_base64,
    }
    if "trace_id" in data:
        payload["trace_id"] = _safe_identifier("trace_id", data["trace_id"])
    return payload


def _attachment_projection(body: dict[str, Any]) -> dict[str, Any]:
    if body.get("ok") is not True:
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    attachment = body.get("attachment")
    if not isinstance(attachment, Mapping):
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    attachment = dict(attachment)
    if set(attachment) != set(_ATTACHMENT_PROJECTION_FIELDS):
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    ref = attachment["attachment_ref"]
    if not isinstance(ref, str) or not _ATTACHMENT_REF_RE.fullmatch(ref):
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    media_type = attachment["media_type"]
    if not isinstance(media_type, str) or media_type not in SUPPORTED_ATTACHMENT_MEDIA_TYPES:
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    byte_size = attachment["byte_size"]
    if isinstance(byte_size, bool) or not isinstance(byte_size, int) or byte_size < 1:
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine attachment admission response is invalid"
        )
    expires_at = attachment["expires_at"]
    if expires_at is not None:
        if not isinstance(expires_at, str):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine attachment admission response is invalid"
            )
        try:
            parsed = datetime.fromisoformat(expires_at)
        except ValueError:
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine attachment admission response is invalid"
            ) from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine attachment admission response is invalid"
            )
    return {name: attachment[name] for name in _ATTACHMENT_PROJECTION_FIELDS}


def _document_admission_payload(app_id: str, request: Any) -> dict[str, Any]:
    if not isinstance(request, Mapping):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine document request must be an object"
        )
    data = dict(request)
    if set(data) - _DOCUMENT_ADMISSION_ALLOWED:
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Engine document request contains unsupported fields",
        )
    if _DOCUMENT_ADMISSION_REQUIRED - set(data):
        raise PadiemAiEngineClientError(
            "invalid_engine_request",
            "Engine document request is missing required fields",
        )
    file_id = data["file_id"]
    if not isinstance(file_id, str) or not _DOCUMENT_FILE_ID_RE.fullmatch(file_id):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine document file_id is invalid"
        )
    sha256 = data["sha256"]
    if not isinstance(sha256, str) or not _DOCUMENT_SHA256_RE.fullmatch(sha256):
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine document sha256 is invalid"
        )
    ticket = data["file_ticket"]
    if not isinstance(ticket, Mapping) or set(ticket) != FILE_TICKET_HEADER_NAMES:
        raise PadiemAiEngineClientError(
            "invalid_engine_request", "Engine document file_ticket is invalid"
        )
    # The claim values are the product's own signed bytes: carried unchanged so
    # a second signature can never be minted here, and refused only when the
    # shape could not survive an HTTP header.
    headers = {name: ticket[name] for name in sorted(FILE_TICKET_HEADER_NAMES)}
    for name, value in headers.items():
        if not isinstance(value, str) or not _DOCUMENT_TICKET_VALUE_RE.fullmatch(value):
            raise PadiemAiEngineClientError(
                "invalid_engine_request",
                f"Engine document file_ticket {name} is invalid",
            )
    payload: dict[str, Any] = {
        "app_id": app_id,
        "session_id": _safe_identifier("session_id", data["session_id"]),
        "file_id": file_id,
        "sha256": sha256,
        "file_ticket": headers,
    }
    if "filename" in data:
        filename = data["filename"]
        if not isinstance(filename, str) or not filename.strip():
            raise PadiemAiEngineClientError(
                "invalid_engine_request", "Engine document filename is invalid"
            )
        payload["filename"] = filename.strip()
    return payload


def _document_projection(body: dict[str, Any]) -> dict[str, Any]:
    invalid = PadiemAiEngineClientError(
        "invalid_engine_response", "Engine document admission response is invalid"
    )
    if body.get("ok") is not True:
        raise invalid
    document = body.get("document")
    if not isinstance(document, Mapping) or set(document) != set(_DOCUMENT_PROJECTION_FIELDS):
        raise invalid
    projected = dict(document)
    if not isinstance(projected["document_ref"], str) or not _DOCUMENT_REF_RE.fullmatch(
        projected["document_ref"]
    ):
        raise invalid
    if projected["media_type"] != DOCUMENT_LANE_MEDIA_TYPE:
        raise invalid
    if projected["window_eof"] not in (True, False):
        raise invalid
    for name in ("byte_size", "total_chars", "next_offset"):
        value = projected[name]
        if name == "total_chars" and value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise invalid
    if projected["byte_size"] < 1:
        raise invalid
    if projected["total_chars"] is not None and projected["total_chars"] < projected["next_offset"]:
        raise invalid
    expires_at = projected["expires_at"]
    if expires_at is not None:
        if not isinstance(expires_at, str):
            raise invalid
        try:
            parsed = datetime.fromisoformat(expires_at)
        except ValueError:
            raise invalid from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise invalid
    return {name: projected[name] for name in _DOCUMENT_PROJECTION_FIELDS}


_RUN_STREAM_MAX_LINE_BYTES = 256 * 1024
_RUN_STREAM_MAX_ERROR_BYTES = 64 * 1024


def _run_stream_line(line: bytes) -> dict[str, Any] | None:
    if not line.strip():
        return None
    try:
        data = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PadiemAiEngineClientError(
            "invalid_engine_stream", "Engine returned an invalid stream line"
        ) from None
    if not isinstance(data, dict):
        raise PadiemAiEngineClientError(
            "invalid_engine_stream", "Engine returned an invalid stream record"
        )
    if data.get("ok") is not True:
        error = data.get("error") if isinstance(data.get("error"), Mapping) else {}
        raise PadiemAiEngineClientError(
            error.get("code") if isinstance(error.get("code"), str) else "engine_stream_failed",
            error.get("message") if isinstance(error.get("message"), str) else "Padiem AI Engine stream failed",
            retryable=error.get("retryable") is True,
        )
    event = data.get("event")
    if not isinstance(event, Mapping):
        raise PadiemAiEngineClientError(
            "invalid_engine_stream", "Engine returned an invalid stream event"
        )
    return dict(event)


async def _decode_run_ndjson(chunks: AsyncIterator[bytes]) -> AsyncIterator[dict[str, Any]]:
    buffer = b""
    try:
        async for chunk in chunks:
            if not isinstance(chunk, bytes):
                raise PadiemAiEngineClientError(
                    "invalid_engine_stream", "Engine streaming chunk is invalid"
                )
            buffer += chunk
            while True:
                newline = buffer.find(b"\n")
                if newline < 0:
                    break
                line, buffer = buffer[:newline], buffer[newline + 1:]
                item = _run_stream_line(line)
                if item is not None:
                    yield item
            if len(buffer) > _RUN_STREAM_MAX_LINE_BYTES:
                raise PadiemAiEngineClientError(
                    "invalid_engine_stream", "Engine stream line exceeded the safety bound"
                )
        if buffer.strip():
            item = _run_stream_line(buffer)
            if item is not None:
                yield item
    finally:
        close = getattr(chunks, "aclose", None)
        if callable(close):
            await close()


def _json_body(response: EngineTransportResponse) -> dict[str, Any]:
    try:
        body = json.loads(response.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise PadiemAiEngineClientError(
            "invalid_engine_response",
            "Engine returned an invalid JSON response",
            status=response.status,
        ) from None
    if not isinstance(body, dict):
        raise PadiemAiEngineClientError(
            "invalid_engine_response", "Engine returned an invalid response object", status=response.status
        )
    if body.get("ok") is False:
        error = body.get("error") if isinstance(body.get("error"), Mapping) else {}
        raise PadiemAiEngineClientError(
            error.get("code") if isinstance(error.get("code"), str) else "engine_request_failed",
            error.get("message") if isinstance(error.get("message"), str) else "Padiem AI Engine request failed",
            status=response.status,
            retryable=error.get("retryable") is True,
            metadata=error.get("metadata") if isinstance(error.get("metadata"), Mapping) else None,
        )
    if not 200 <= response.status < 300:
        raise PadiemAiEngineClientError(
            "engine_http_error", "Padiem AI Engine request failed", status=response.status
        )
    return body


_JUDGEMENT_REASONS = frozenset(
    {
        "fresh_public_fact",
        "explicit_request",
        "volatile_business_fact",
        "stable_knowledge",
        "user_supplied_text",
        "clarify_context",
    }
)

class PadiemAiEngineClient:
    def __init__(self, *, transport: EngineTransport, app_id: str, caller_id: str, credential: str) -> None:
        self._transport = _transport(transport)
        self.app_id = _safe_identifier("app_id", app_id)
        self.caller_id = _safe_identifier("caller_id", caller_id)
        self._credential = _credential(credential)

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            _ENGINE_CALLER_HEADER: self.caller_id,
            _ENGINE_CREDENTIAL_HEADER: self._credential,
        }

    async def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        response = await self._transport.request(
            method="POST",
            url=f"{ENGINE_INTERNAL_ORIGIN}{path}",
            headers=self._headers(),
            body=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        )
        return _json_body(response)

    async def execute(self, request: Mapping[str, Any]) -> dict[str, Any]:
        body = await self._post(
            ENGINE_EXECUTE_PATH,
            _run_payload(self.app_id, request, allowed=_EXECUTION_ALLOWED | _EXECUTION_CONTEXT_PERMISSION),
        )
        if body.get("ok") is not True or not isinstance(body.get("answer"), str):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine completed-run response is invalid"
            )
        return body

    async def stream_run(self, request: Mapping[str, Any]) -> EngineRunStream:
        """Open the completed-answer NDJSON stream for an execute-shaped request.

        The call returns only after the Engine has validated the request and
        primed its first event, so a non-200 result is a bounded JSON error the
        caller can answer before committing a 200 of its own.
        """
        payload = _run_payload(
            self.app_id, request, allowed=_EXECUTION_ALLOWED | _EXECUTION_CONTEXT_PERMISSION
        )
        stream_request = getattr(self._transport, "stream_request", None)
        if not callable(stream_request):
            raise PadiemAiEngineClientError(
                "engine_stream_unavailable", "Engine streaming transport is not configured"
            )
        response = await stream_request(
            method="POST",
            url=f"{ENGINE_INTERNAL_ORIGIN}{ENGINE_STREAM_PATH}",
            headers=self._headers(),
            body=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        )
        if not isinstance(response, EngineStreamTransportResponse):
            raise PadiemAiEngineClientError("invalid_engine_stream", "Engine stream response is invalid")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if response.status != 200 or content_type != "application/x-ndjson":
            buffered = bytearray()
            try:
                async for chunk in response.chunks:
                    buffered.extend(chunk)
                    if len(buffered) > _RUN_STREAM_MAX_ERROR_BYTES:
                        break
            finally:
                close = getattr(response.chunks, "aclose", None)
                if callable(close):
                    await close()
            try:
                _json_body(EngineTransportResponse(status=response.status, body=bytes(buffered)))
            except PadiemAiEngineClientError as exc:
                raise exc from None
            raise PadiemAiEngineClientError(
                "engine_http_error", "Padiem AI Engine stream request failed", status=response.status
            )
        return EngineRunStream(
            status=response.status,
            headers=dict(response.headers),
            events=_decode_run_ndjson(response.chunks),
        )

    async def search_evidence(self, *, query: str, agent: Mapping[str, Any]) -> dict[str, Any]:
        """Use the existing authenticated Engine research route with zero model calls.

        Product caller must first authorize a PUBLIC, minimized query. This
        generic Engine client cannot authorize browser text or claim consent.
        B14 model execution remains on the separate existing P01 lane.
        """
        if not isinstance(query, str) or not query.strip() or len(query) > 2_000:
            raise PadiemAiEngineClientError(
                "invalid_public_query", "Evidence query must be bounded public text",
            )
        if not isinstance(agent, Mapping):
            raise PadiemAiEngineClientError(
                "invalid_research_agent", "Research agent profile is required",
            )
        body = await self._post(ENGINE_RESEARCH_PATH, {
            "app_id": self.app_id,
            "operation": "search_evidence",
            "query": query.strip(),
            "agent": dict(agent),
        })
        sources = body.get("sources")
        context = body.get("grounding_context")
        if (
            body.get("ok") is not True
            or body.get("operation") != "search_evidence"
            or body.get("answer") is not None
            or not isinstance(sources, list)
            or not sources
            or not isinstance(context, str)
            or not context.startswith("웹 근거 사용 규칙:")
        ):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine evidence-only response is invalid",
            )
        return {"sources": sources, "grounding_context": context}

    async def search_judgement(self, *, conversation: str, agent: Mapping[str, Any]) -> dict[str, Any]:
        """Ask the existing Engine research route to judge one conversation.

        Judgement only: zero retrieval, zero answer, zero provider authority, and the
        caller's selected answer model is untouched. The product still has to re-check
        the returned query before anything leaves Padiem.
        """
        if (
            not isinstance(conversation, str)
            or not conversation.strip()
            or len(conversation) > 4_000
        ):
            raise PadiemAiEngineClientError(
                "invalid_public_conversation", "Judgement input must be bounded conversation text",
            )
        if not isinstance(agent, Mapping):
            raise PadiemAiEngineClientError(
                "invalid_research_agent", "Research agent profile is required",
            )
        body = await self._post(ENGINE_RESEARCH_PATH, {
            "app_id": self.app_id,
            "operation": "search_judgement",
            "query": conversation.strip(),
            "agent": dict(agent),
        })
        reason = body.get("reason")
        needs_search = body.get("needs_search")
        if (
            body.get("ok") is not True
            or body.get("operation") != "search_judgement"
            or body.get("answer") is not None
            or not isinstance(needs_search, bool)
            or not isinstance(reason, str)
            or reason not in _JUDGEMENT_REASONS
            or (needs_search and not isinstance(body.get("query"), str))
        ):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine search-judgement response is invalid",
            )
        return {
            "needs_search": needs_search,
            "query": body.get("query") if needs_search else None,
            "reason": reason,
        }

    async def orchestrate(
        self, request: Mapping[str, Any], *, on_text: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """One orchestration result; ``on_text`` is given its answer while it is written, if it is."""
        payload = _run_payload(self.app_id, request, allowed=_ORCHESTRATION_ALLOWED)
        open_request = getattr(self._transport, "open_request", None)
        if on_text is not None and callable(open_request):
            return await self._orchestrate_shown(open_request, payload, on_text)
        return self._orchestration(await self._post(ENGINE_ORCHESTRATE_PATH, payload))

    async def _orchestrate_shown(
        self, open_request: Any, payload: Mapping[str, Any], on_text: Callable[[str], None],
    ) -> dict[str, Any]:
        """The same request, accepting text before the result.

        The Engine decides: an answer with nothing to show ahead, a refusal, and an Engine that does
        not know the offer all come back as the ordinary JSON response of this same request.
        """
        response = await open_request(
            method="POST", url=f"{ENGINE_INTERNAL_ORIGIN}{ENGINE_ORCHESTRATE_PATH}",
            headers={**self._headers(), "Accept": "application/x-ndjson"},
            body=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        )
        if isinstance(response, EngineTransportResponse):
            return self._orchestration(_json_body(response))
        result: dict[str, Any] = {}
        try:
            async for record in decode_orchestration_ndjson(response.chunks):
                if "text_delta" in record:
                    on_text(record["text_delta"]["delta"])
                elif "orchestration" in record:
                    result = record["orchestration"]
        except EngineStreamError as exc:
            raise PadiemAiEngineClientError(exc.code, str(exc)) from exc
        except EngineNdjsonContractError as exc:
            raise PadiemAiEngineClientError(
                "invalid_engine_stream", "Engine streaming contract failed",
                metadata={"reason": exc.code, "record_kind": exc.record_kind},
            ) from exc
        return dict(result)

    @staticmethod
    def _orchestration(body: Mapping[str, Any]) -> dict[str, Any]:
        orchestration = body.get("orchestration")
        if body.get("ok") is not True or not isinstance(orchestration, Mapping):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine orchestration response is invalid"
            )
        return dict(orchestration)

    async def stream_orchestration(
        self, request: Mapping[str, Any], *, pc_progress: bool = False
    ) -> AsyncIterator[dict[str, Any]]:
        """Opt-in Engine NDJSON transport; no implicit switch from orchestrate().

        The caller must validate P01 correlation and the terminal result before
        committing success. Partial event yields have no approval/dispatch power.
        """
        if type(pc_progress) is not bool:
            raise PadiemAiEngineClientError("invalid_engine_request", "pc_progress must be boolean")
        headers = self._headers()
        if pc_progress:
            headers["X-Padiem-PC-Progress"] = "1"
        payload = _run_payload(self.app_id, request, allowed=_ORCHESTRATION_ALLOWED)
        stream_request = getattr(self._transport, "stream_request", None)
        if not callable(stream_request):
            raise PadiemAiEngineClientError(
                "engine_stream_unavailable", "Engine streaming transport is not configured"
            )
        response = await stream_request(
            method="POST",
            url=f"{ENGINE_INTERNAL_ORIGIN}{ENGINE_ORCHESTRATE_STREAM_PATH}",
            headers=headers,
            body=json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8"),
        )
        if not isinstance(response, EngineStreamTransportResponse):
            raise PadiemAiEngineClientError("invalid_engine_stream", "Engine stream response is invalid")
        # A non-200 response is a JSON error, never stream events. Never retry.
        if response.status != 200 or response.headers.get("content-type", "").split(";", 1)[0].lower() != "application/x-ndjson":
            close = getattr(response.chunks, "aclose", None)
            if callable(close):
                await close()
            raise PadiemAiEngineClientError(
                "engine_stream_unavailable" if response.status == 404 else "engine_http_error",
                "Padiem AI Engine stream request failed", status=response.status,
            )
        try:
            async for item in decode_orchestration_ndjson(response.chunks):
                yield item
        except EngineStreamError as exc:
            raise PadiemAiEngineClientError(exc.code, str(exc)) from exc
        except EngineNdjsonContractError as exc:
            metadata: dict[str, Any] = {
                "reason": exc.code, "record_kind": exc.record_kind,
            }
            raise PadiemAiEngineClientError(
                "invalid_engine_stream", "Engine streaming contract failed",
                metadata=metadata,
            ) from exc

    async def resume_orchestration(self, request: Mapping[str, Any]) -> dict[str, Any]:
        body = await self._post(
            ENGINE_ORCHESTRATE_RESUME_PATH,
            _run_payload(self.app_id, request, allowed=_ORCHESTRATION_RESUME_ALLOWED),
        )
        orchestration = body.get("orchestration")
        if body.get("ok") is not True or not isinstance(orchestration, Mapping):
            raise PadiemAiEngineClientError(
                "invalid_engine_response", "Engine orchestration resume response is invalid"
            )
        return dict(orchestration)

    async def cancel_orchestration_pause(self, request: Mapping[str, Any]) -> dict[str, Any]:
        return await self._post(
            ENGINE_ORCHESTRATE_CANCEL_PATH,
            _cancel_payload(self.app_id, request),
        )

    async def admit_image_attachment(self, request: Mapping[str, Any]) -> dict[str, Any]:
        body = await self._post(
            ENGINE_MULTIMODAL_ATTACHMENTS_PATH,
            _attachment_admission_payload(self.app_id, request),
        )
        return _attachment_projection(body)

    async def admit_document_reference(self, request: Mapping[str, Any]) -> dict[str, Any]:
        """Admit one COM2 file reference: the lane keeps the bytes, Engine the text.

        The reference shape carries no document bytes, so the request stays far
        below the inline admission envelope. ``file_ticket`` is the product's own
        signed read claim, forwarded unchanged.
        """
        body = await self._post(
            ENGINE_DOCUMENT_ADMISSION_PATH,
            _document_admission_payload(self.app_id, request),
        )
        return _document_projection(body)

    async def health(self) -> dict[str, Any]:
        response = await self._transport.request(
            method="GET",
            url=f"{ENGINE_INTERNAL_ORIGIN}{ENGINE_HEALTH_PATH}",
            headers={},
            body=None,
        )
        return _json_body(response)
