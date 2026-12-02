"""Build the fixed session v1 helper document without persisting input values."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re

from padiem_ai_core.pc_shell_input import valid_shell_input_text
from padiem_ai_core.pc_tool_limits import SHELL_INPUT_MAX_CHARS_MEMBER

_SESSION = re.compile(r"[0-9a-f]{32}\Z")
_PREFIX = re.compile(r"[0-9a-f]{8}\Z")
_INPUT_PART_CHARS = 3000  # tier-limit-keep: 3 입력 조각(3,000자씩 나눠 보냄)
_KEYS = {"enter", "ctrl_c", "ctrl_d", "ctrl_z", "tab", "esc", "up", "down"}
_FIELDS = {
    "start": {"shell", "command", "terminal", "cols", "rows", "keep_minutes", "input_encoding", "wait_ms"},
    "input": {"session", "enter", "key", "secret", "offset", "length", "wait_ms"},
    "read": {"session", "offset", "length", "wait_ms"},
    "stop": {"session", "offset", "length"},
    "status": set(),
}


class SessionRequestRefused(ValueError):
    def __init__(self, code: str = "pc_session_bad_request") -> None:
        super().__init__(code)
        self.code = code


def session_material(command_text: str | None) -> dict | None:
    try:
        value = json.loads(command_text or "")
    except (ValueError, TypeError):
        return None
    return value if isinstance(value, dict) and value.get("shell") == "session" else None


def session_operation(material: dict) -> dict:
    try:
        encoded = material["command"]
        if not isinstance(encoded, str):
            raise ValueError
        value = json.loads(base64.b64decode(encoded, validate=True).decode("utf-8"))
    except (KeyError, ValueError, TypeError, UnicodeError) as exc:
        raise SessionRequestRefused() from exc
    if not isinstance(value, dict) or type(value.get("v")) is not int or value["v"] != 1:
        raise SessionRequestRefused()
    op = value.get("op")
    if not isinstance(op, str) or op not in _FIELDS or set(value) - (_FIELDS[op] | {"v", "op"}):
        raise SessionRequestRefused()
    return value


def _integer(value: object, low: int, high: int | None = None) -> bool:
    return type(value) is int and value >= low and (high is None or value <= high)


def input_has_parts(material) -> bool:
    marker = material.get("session_input") if isinstance(material, dict) else None
    return isinstance(marker, dict) and "parts" in marker


def usable_input_text(value: object, *, has_parts: bool = False) -> bool:
    return valid_shell_input_text(value, max_chars=None if has_parts else SHELL_INPUT_MAX_CHARS_MEMBER)


def valid_polled_session_input(command_text: str | None, value: object) -> bool:
    material = session_material(command_text)
    return material is not None and usable_input_text(value, has_parts=input_has_parts(material))


def _encoded_operation(operation: dict) -> str:
    return base64.b64encode(json.dumps(
        operation, ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")).decode("ascii")


def session_input_parts(command: str, *, dispatch_id: str, text: str):
    """Frame a verified large input without exceeding the console's argv size.

    Each staged frame can carry up to 12,000 UTF-8 bytes before Base64 and the
    two pipe envelopes. The original request ID is reserved for the commit.
    """
    commit = json.loads(base64.b64decode(command, validate=True))
    for index, offset in enumerate(range(0, len(text), _INPUT_PART_CHARS)):
        request_id = "req_" + hashlib.sha256(
            f"{dispatch_id}:input:{index}".encode("ascii"),
        ).hexdigest()[:32]
        value = text[offset:offset + _INPUT_PART_CHARS]
        yield request_id, _encoded_operation({
            "v": 1, "op": "input", "session": commit["session"],
            "transfer": commit["transfer"], "part": index,
            "text_b64": base64.b64encode(value.encode("utf-8")).decode("ascii"),
        })


def prepare_session_command(
    material: dict, *, dispatch_id: str, text: str | None, background: bool,
) -> str:
    """Return a completed base64 helper document; the queued material stays intact.

    Only the queue marker is durable. A one-shot value is checked against that
    marker here, immediately before framing, and is never copied into a dispatch.
    """
    if (not isinstance(dispatch_id, str) or not dispatch_id.startswith("dsp_")
            or _SESSION.fullmatch(dispatch_id[4:]) is None):
        raise SessionRequestRefused()
    if (set(material) - {"shell", "command", "cwd", "timeout_seconds", "distro", "session_input", "session_scope"}
            or type(material.get("timeout_seconds")) is not int
            or material["timeout_seconds"] != 0 or material.get("distro") is not None):
        raise SessionRequestRefused()
    operation = session_operation(material)
    op = operation["op"]
    scope = material.get("session_scope")
    if op == "status":
        if not isinstance(scope, str) or _SESSION.fullmatch(scope) is None:
            raise SessionRequestRefused()
    elif scope is not None:
        raise SessionRequestRefused()
    if op != "start" and material.get("cwd") is not None:
        raise SessionRequestRefused()
    if op in {"input", "read", "stop"}:
        session = operation.get("session")
        if not isinstance(session, str) or _SESSION.fullmatch(session) is None:
            raise SessionRequestRefused()
    for key, low, high in (("wait_ms", 0, 10000), ("length", 1, 65536), ("offset", 0, None),
                           ("cols", 20, 500), ("rows", 5, 200), ("keep_minutes", 1, 480)):
        if key in operation and not _integer(operation[key], low, high):
            raise SessionRequestRefused()
    for key in ("terminal", "enter", "secret"):
        if key in operation and type(operation[key]) is not bool:
            raise SessionRequestRefused()
    if op == "start":
        if (operation.get("shell", "powershell") not in ("powershell", "cmd", "bash")
                or not isinstance(operation.get("command", ""), str)
                or operation.get("input_encoding", "utf-8") not in ("utf-8", "cp949")):
            raise SessionRequestRefused()
    marker = material.get("session_input")
    if op != "input":
        if marker is not None or text is not None:
            raise SessionRequestRefused()
    else:
        # Background job receipts serialize their dispatch. Inputs must never
        # enter that path, even if a malformed server projection asks for it.
        if background:
            raise SessionRequestRefused("pc_session_input_uncertain")
        key = operation.get("key")
        if key is not None and (not isinstance(key, str) or key not in _KEYS):
            raise SessionRequestRefused()
        if marker is None:
            if text is not None or key is None:
                raise SessionRequestRefused("pc_session_input_uncertain")
        else:
            has_parts = input_has_parts(material)
            if not usable_input_text(text, has_parts=has_parts) or not isinstance(marker, dict):
                raise SessionRequestRefused("pc_session_input_uncertain")
            raw = text.encode("utf-8")
            secret = operation.get("secret", False)
            ref_key = "parts" if has_parts else "ref"
            expected = {ref_key, "chars", "bytes"} | (set() if secret else {"sha256_prefix"})
            refs = marker.get("parts") if has_parts else [marker.get("ref")]
            if (set(marker) != expected or not isinstance(refs, list) or not refs
                    or any(not isinstance(ref, str) or _SESSION.fullmatch(ref) is None for ref in refs)
                    or len(refs) != len(set(refs))
                    or not _integer(marker.get("chars"), 1) or marker["chars"] != len(text)
                    or not _integer(marker.get("bytes"), 1) or marker["bytes"] != len(raw)
                    or (has_parts and len(text) <= SHELL_INPUT_MAX_CHARS_MEMBER)):
                raise SessionRequestRefused("pc_session_input_uncertain")
            if not secret:
                prefix = marker.get("sha256_prefix")
                if (not isinstance(prefix, str) or _PREFIX.fullmatch(prefix) is None
                        or prefix != hashlib.sha256(raw).hexdigest()[:8]):
                    raise SessionRequestRefused("pc_session_input_uncertain")
            if has_parts:
                operation["transfer"] = dispatch_id[4:]
                operation["part_count"] = (len(text) + _INPUT_PART_CHARS - 1) // _INPUT_PART_CHARS
            else:
                operation["text_b64"] = base64.b64encode(raw).decode("ascii")
    try:
        encoded = _encoded_operation(operation)
    except (ValueError, UnicodeError) as exc:
        raise SessionRequestRefused() from exc
    if len(encoded) > 50000:
        raise SessionRequestRefused()
    return encoded


def session_enabled(environ=None) -> bool:
    env = os.environ if environ is None else environ
    return str(env.get("PADIEM_MCP_PC_SESSION_ENABLED", "")).strip().lower() in {"1", "true", "yes", "on"}


def background_session_error(dispatch) -> str | None:
    """Reject one-shot input before the background manager can serialize it."""
    material = session_material(dispatch.command_text)
    if dispatch.session_input_text is not None or (material is not None and "session_input" in material):
        return "pc_session_input_uncertain"
    if material is not None:
        try:
            if session_operation(material)["op"] == "input":
                return "pc_session_input_uncertain"
        except SessionRequestRefused:
            return "pc_session_bad_request"
    return None


def session_transport_failure(material: dict, *, handed_over: bool = False) -> str:
    """The error code for a transport failure, split by whether it was sent.

    ``handed_over`` means the request reached the PC helper before the reply was
    lost, so the command may already have run: retrying a push could repeat it.
    Before hand-off nothing ran, and a retry is safe (#28).
    """
    if material.get("shell") == "session":
        try:
            # This is the completed frame, whose input now has text_b64.
            operation = json.loads(base64.b64decode(material.get("command", ""), validate=True))
            if isinstance(operation, dict) and operation.get("op") == "input":
                return "pc_session_input_uncertain"
        except (ValueError, TypeError):
            pass
    return "user_session_outcome_uncertain" if handed_over else "user_session_unavailable"
