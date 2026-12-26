"""Interactive sessions a PC helper serves on its own path (#9124, step six).

A session lives in the helper's memory, in one store both of its ways in share, so each operation may
come either way: a session the pipe opened is read here and the other way round. An operation is one
user command row, ``{"shell": "session", "command": <the operation>, ...}``, as Chat has always staged it.

* Off unless MESH_QUEUE_PC_HELPER_SESSIONS=on, on top of the helper commands and the public stop read,
  and only to a helper whose last ask said it serves them (``commands_level`` 3).
* Opening, reading, stopping, the status, and (``commands_level`` 4) the inputs.
* Inputs of one session go in the order they were staged, whichever way each goes: neither claim gate
  gives one out while an earlier one of that session is not over (``INPUT_ORDER_SQL``).
* An input's text is never in the row. The helper that holds the job asks for it (pc_helper_job_data);
  it waits in this process's memory only and is dropped as soon as that helper says it has it all.
* The session must be this owner's on this very PC: the operation's session number is the job that opened
  it, and that job's row is looked at. Two accounts may share one PC and so one helper; the helper
  cannot tell them apart, the queue can.
* One attempt, like any other command. A start whose answer was lost ends as ``no_reply`` and is never
  handed out again; the session it may have opened is reached by the job's own number.
* The answer is not stored as it came. The final names the operation (``session``), and whoever stores
  it, the Chat host or the executor, applies the check an answer over the pipe goes through.
"""
from __future__ import annotations

import base64
import json
import re
import time

from app.mcp_gateway_session import session_input_refs
from desktop_text_store import DEFAULT_TTL_SECONDS

LEVEL_SESSIONS, LEVEL_SESSION_INPUT = 3, 4
#: How every session row's text begins, for the queries and before anything is parsed.
SESSION_ROW = '{"shell":"session"'
_MATERIAL = frozenset({"shell", "command", "cwd", "timeout_seconds", "distro"})
_SESSION = re.compile(r"[0-9a-f]{32}")
_SERVED = frozenset({"start", "read", "stop", "status", "input"})
#: How the row of an input begins. Three bytes are four letters of Base64, and both cuts fall on such a
#: border, so equal letters are the same operation on the same session and nothing has to be decoded.
_INPUT_HEAD = SESSION_ROW + ',"command":"' + base64.b64encode(b'{"v":1,"op":"input","session":').decode("ascii")
_INPUT_NAME = len(_INPUT_HEAD) + len(base64.b64encode(b'"' + b"0" * 32))


def _is_input_sql(row) -> str:
    return f"substr(COALESCE({row}.command_text,''),1,{len(_INPUT_HEAD)})='{_INPUT_HEAD}'"


#: Binds the present instant once. An earlier input counts until it is over; one nobody took counts only
#: while somebody still could.
INPUT_ORDER_SQL = f"""NOT ({_is_input_sql('candidate')} AND EXISTS (
    SELECT 1 FROM oracle_mesh_dispatch AS earlier
    WHERE earlier.state='pending' AND earlier.node_ref=candidate.node_ref
      AND substr(earlier.command_text,1,{_INPUT_NAME})=substr(candidate.command_text,1,{_INPUT_NAME})
      AND (earlier.created_at<candidate.created_at
           OR (earlier.created_at=candidate.created_at AND earlier.rowid<candidate.rowid))
      AND (earlier.nonce_sha256 IS NOT NULL
           OR (earlier.expires_at>? AND COALESCE(earlier.termination,'')<>'cancelled'))))"""
#: An input the helper has yet to take holds back the later ones of its session and no other command.
WAITING_INPUT_SQL = f"""({_is_input_sql('waiting')} AND EXISTS (
    SELECT 1 FROM queue_helper_jobs AS h WHERE h.dispatch_id=waiting.dispatch_id AND h.state='assigned'))"""

#: How the row of an operation that only asks begins: a read, a status. Both cuts fall on a border of three bytes too.
_ASKING_HEADS = tuple(SESSION_ROW + ',"command":"' + base64.b64encode(head).decode("ascii")
                      for head in (b'{"v":1,"op":"read"', b'{"v":1,"op":"statu'))


def only_asks_sql(row) -> str:
    """Whether a row is a session operation that changes nothing on the PC and can simply be asked again."""
    return "(" + " OR ".join(
        f"substr(COALESCE({row}.command_text,''),1,{len(head)})='{head}'" for head in _ASKING_HEADS) + ")"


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


def _input_named(command_text, material, operation) -> bool:
    """An input whose row begins the way the order is kept by, with a text's marker or a key alone."""
    if not command_text.startswith(_INPUT_HEAD) or "text_b64" in operation:
        return False
    if "session_input" in material:
        return bool(session_input_refs(command_text, allow_parts=True))
    return isinstance(operation.get("key"), str)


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
    if op == "input" and not _input_named(arguments["command_text"], material, operation):
        return None
    if (op not in _SERVED or set(material) - {"session_scope", "session_input"} != _MATERIAL
            or op != "input" and "session_input" in material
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


def session_level(command_text) -> int:
    return LEVEL_SESSION_INPUT if command_text.startswith(_INPUT_HEAD) else LEVEL_SESSIONS


def session_work(command_text) -> dict:
    """What the helper is handed: the request without the scope, which is the server's own, and what
    it may check an input's text by. A secret's marker names its lengths and no digest."""
    material = json.loads(command_text)
    material.pop("session_scope", None)
    marker = material.pop("session_input", None)
    return {"command_text": json.dumps(material, separators=(",", ":")),
            **({"input": {name: marker[name] for name in ("chars", "bytes", "sha256_prefix") if name in marker}}
               if marker is not None else {})}


class SessionTexts:
    """The texts of inputs being handed over: in memory, for the one attempt that holds the job."""

    def __init__(self, texts):
        self._texts = texts
        self._held: dict[str, tuple[float, int, bytes]] = {}

    async def of(self, dispatch_id, attempt, command_text) -> bytes:
        now = time.monotonic()
        self._held = {job: held for job, held in self._held.items() if held[0] > now}
        if dispatch_id not in self._held:
            parts = [await self._texts.take_desktop_text(ref=ref)
                     for ref in session_input_refs(command_text, allow_parts=True)]
            if not parts or not all(parts):
                return b""
            self._held[dispatch_id] = (now + DEFAULT_TTL_SECONDS, attempt, "".join(parts).encode("utf-8"))
        _, holder, data = self._held[dispatch_id]
        return data if holder == attempt else b""

    def drop(self, dispatch_id) -> None:
        self._held.pop(dispatch_id, None)

    async def sweep(self, db) -> None:
        """A text whose job is not held any more has nobody left to ask for it."""
        for dispatch_id in list(self._held):
            if await db.prepare("SELECT 1 FROM queue_helper_jobs WHERE dispatch_id=? AND state='leased'"
                                ).bind(dispatch_id).first() is None:
                self.drop(dispatch_id)


def session_final(row) -> dict:
    """What a finished session operation tells whoever carries it; nothing for any other job."""
    if row["user_mode"] != 1 or not is_session_row(row["command_text"]):
        return {}
    material = json.loads(row["command_text"])
    return {"kind": "session", "session": {"command": material["command"], "scope": material.get("session_scope")}}
