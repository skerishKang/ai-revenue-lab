"""The jobs door's part of screen steps on the helper (#9124, desktop).

Only while MESH_QUEUE_PC_HELPER_DESKTOP=on in the Chat host as well: a helper that sends
``X-Padiem-Device-Desktop: 1`` beside the stop opt-in says it runs screen steps, and only then is that
said to the queue. A screen step it is handed is a job of kind ``desktop`` without a command text. It
carries ``"desktop_op"`` (a look, a click, a typed text or a key combo) and, for a text, the text itself in
``"desktop_text"``. Off, the header is never passed on and no such job is ever answered.

Nothing of a step is written to a log here.
"""
from __future__ import annotations

import hashlib
from typing import Any

HELPER_DESKTOP_ENV = "MESH_QUEUE_PC_HELPER_DESKTOP"
DESKTOP_OPT_IN_HEADER = "X-Padiem-Device-Desktop"
DESKTOP_ACTIONS_OPT_IN_HEADER = "X-Padiem-Device-Desktop-Actions"

_FIELDS = {
    "capture": {"v": int, "op": str},
    "click": {"v": int, "op": str, "x": int, "y": int, "screen": str},
    "double_click": {"v": int, "op": str, "x": int, "y": int, "screen": str},
    "right_click": {"v": int, "op": str, "x": int, "y": int, "screen": str},
    "scroll": {"v": int, "op": str, "x": int, "y": int, "screen": str, "delta": int},
    "drag": {"v": int, "op": str, "x": int, "y": int, "end_x": int, "end_y": int, "screen": str},
    "type": {"v": int, "op": str, "chars": int, "sha256": str},
    "keys": {"v": int, "op": str, "combo": str},
}


def desktop_switch_on(env: Any) -> bool:
    return str(env.get(HELPER_DESKTOP_ENV, "") or "").strip().lower() == "on"


def desktop_asked(request: Any) -> bool:
    """Whether this ask says its helper runs screen steps, and this host passes that on."""
    return (request.headers.get(DESKTOP_OPT_IN_HEADER) == "1"
            and getattr(request.app.state, "pc_helper_desktop_enabled", False) is True)


def desktop_actions_asked(request: Any) -> bool:
    return desktop_asked(request) and request.headers.get(DESKTOP_ACTIONS_OPT_IN_HEADER) == "1"


def desktop_fields(job: dict[str, Any], *, actions: bool = False) -> dict[str, Any] | None:
    """What one screen step's answer carries, only in the shape the helper reads; else None."""
    op, text = job.get("desktop_op"), job.get("desktop_text")
    fields = _FIELDS.get(op.get("op")) if type(op) is dict and isinstance(op.get("op"), str) else None
    if (fields is None or set(op) != set(fields) or job.get("read_only") is not False
            or job.get("command_text") is not None
            or not all(type(op[name]) is kind for name, kind in fields.items())):
        return None
    if op["op"] in {"scroll", "double_click", "right_click", "drag"} and not actions:
        return None
    if op["op"] != "type":
        return None if "desktop_text" in job else {"desktop_op": dict(op)}
    if (not isinstance(text, str) or len(text) != op["chars"]
            or hashlib.sha256(text.encode("utf-8", "replace")).hexdigest() != op["sha256"]):
        return None
    return {"desktop_op": dict(op), "desktop_text": text}
