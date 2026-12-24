"""Interactive sessions a PC helper serves on its own path (#9124, step six).

A session lives in the helper's memory, in one store both of its ways in share, so each operation may
come either way: a session the pipe opened is read here and the other way round. An operation is one
user command row, ``{"shell": "session", "command": <the operation>, ...}``, as Chat has always staged it.

* Off unless MESH_QUEUE_PC_HELPER_SESSIONS=on, on top of the helper commands and the public stop read,
  and only to a helper whose last ask said it serves them (``commands_level`` 3).
* Opening, reading, stopping and the status. An input stays with the executor.
* The session must be this owner's on this very PC: the operation's session number is the job that opened
  it, and that job's row is looked at. Two accounts may share one PC and so one helper; the helper
  cannot tell them apart, the queue can.
* One attempt, like any other command. A start whose answer was lost ends as ``no_reply`` and is never
  handed out again; the session it may have opened is reached by the job's own number.
* The answer is not stored as it came. The final names the operation (``session``), and the executor
  that carries it applies the check it applies to an answer over the pipe.
"""
from __future__ import annotations

import base64
import json
import re

LEVEL_SESSIONS = 3
#: How every session row's text begins, for the queries and before anything is parsed.
SESSION_ROW = '{"shell":"session"'
_MATERIAL = frozenset({"shell", "command", "cwd", "timeout_seconds", "distro"})
_SESSION = re.compile(r"[0-9a-f]{32}")
_SERVED = frozenset({"start", "read", "stop", "status"})

_OPENED_HERE = """
    SELECT 1 FROM oracle_mesh_dispatch AS d
    JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id
    WHERE d.dispatch_id=? AND d.user_id=? AND d.node_ref=? AND d.kind='command' AND d.user_mode=1
      AND json_extract(b.job_operation_json, '$.op')='session'
"""


def is_session_row(command_text) -> bool:
    return isinstance(command_text, str) and command_text.startswith(SESSION_ROW)


def _operation(command_text) -> tuple[dict, dict] | None:
    """The row's material and the operation in it, or None for what no builder of ours makes."""
    if not is_session_row(command_text):
        return None
    try:
        material = json.loads(command_text)
        operation = json.loads(base64.b64decode(material["command"], validate=True).decode("utf-8"))
    except (KeyError, TypeError, ValueError):
        return None
    return (material, operation) if type(operation) is dict else None


def session_job(arguments, job_operation, background) -> dict | None:
    """The session operation a staged command is, if the helper serves it: its op and whose session."""
    found = _operation(arguments.get("command_text")) if (
        arguments.get("kind") == "command" and arguments.get("user_mode") is True
        and arguments.get("read_only") is not True) else None
    if found is None:
        return None
    material, operation = found
    op, scope = operation.get("op"), material.get("session_scope")
    starting = op == "start"
    session = {"start": None, "status": scope}.get(op, operation.get("session"))
    if (op not in _SERVED or set(material) - {"session_scope"} != _MATERIAL
            or (op == "status") != ("session_scope" in material)
            or background is not starting or job_operation != ({"op": "session"} if starting else None)
            or not (starting or isinstance(session, str) and _SESSION.fullmatch(session))):
        return None
    return {"op": op, "session": session}


async def opened_here(db, session, arguments) -> bool:
    """Whether the session is one this owner opened on this PC; a start opens its own."""
    if session["op"] == "start":
        return True
    return await db.prepare(_OPENED_HERE).bind(
        "dsp_" + session["session"], arguments.get("user_id"), arguments.get("node_ref")).first() is not None


def helper_material(command_text) -> str:
    """What the helper is handed: the request without the scope, which is the server's own."""
    material = json.loads(command_text)
    material.pop("session_scope", None)
    return json.dumps(material, separators=(",", ":"))


def session_final(row) -> dict:
    """What a finished session operation tells whoever carries it; nothing for any other job."""
    if row["user_mode"] != 1 or not is_session_row(row["command_text"]):
        return {}
    material = json.loads(row["command_text"])
    return {"kind": "session", "session": {"command": material["command"], "scope": material.get("session_scope")}}
