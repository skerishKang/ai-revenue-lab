"""The door a PC helper reports its own state at (#9124): versions, update result, drives.

The same direct door, headers and refusals as the connect door (``pc_helper_door``), under a signing
domain and a path of its own, so no other door's signature opens it and its signature opens no other.
It exists only while MESH_QUEUE_PC_HELPER_STATUS is on in the Chat host and the connect door is there;
otherwise the path answers what any unknown path answers.

    POST /api/pc/helper/status
    body: {"node": "<the PC's own Mesh node identity>",
           "helper": {<the readiness fields, padiem_ai_core.pc_helper_ready>},   optional
           "drives": [<the drive fields, padiem_ai_core.pc_drive_inventory>]}    optional

A stored report is answered {"ok": true, "server_time": <Unix seconds>}. A field or a value outside
those shapes is refused whole (400) after the signature was checked, by the queue that stores it.
The PC and the time a row carries are the server's own, never the report's.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
from typing import Any

from padiem_ai_core.pc_device_identity import is_pc_device_id
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .direct_door import door_host
from .oracle_mesh_contract import _MAX_PRESENCE_BODY_BYTES
from .oracle_mesh_http import _error, _response
from .pc_device_key_wire import STATUS_PATH, hex_32_bytes
from .pc_helper_door import bounded_body, door_proof, waiting_answer
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

HELPER_STATUS_ENV = "MESH_QUEUE_PC_HELPER_STATUS"
PC_HELPER_STATUS_PATH = STATUS_PATH
_SAID = frozenset({"helper", "drives"})

__all__ = ["HELPER_STATUS_ENV", "PC_HELPER_STATUS_PATH", "install_pc_helper_status", "pc_helper_status",
           "status_wanted"]


def install_pc_helper_status(app: Any, env: Any = None) -> bool:
    """Register the status door only when its switch and the helper door are on; else change nothing."""
    env = os.environ if env is None else env
    if str(env.get(HELPER_STATUS_ENV, "") or "").strip().lower() != "on":
        return False
    if getattr(app.state, "pc_helper_door_enabled", False) is not True:
        print("pc_helper_status=off reason=helper_door_off", flush=True)
        return False
    app.router.routes.insert(0, Route(PC_HELPER_STATUS_PATH, pc_helper_status, methods=["POST"]))
    app.state.pc_helper_status_enabled = True
    return True


def status_wanted(state: Any, outcome: Any) -> dict[str, list[str]]:
    """What the queue wants this helper to report, for its take answer; nothing while this door is shut.

    The key alone, with an empty list, says that this server has a status door.
    """
    wanted = outcome.get("status_wanted") if isinstance(outcome, dict) else None
    if getattr(state, "pc_helper_status_enabled", False) is not True or not isinstance(wanted, list):
        return {}
    return {"status_wanted": [word for word in sorted(_SAID) if word in wanted]}


def _report(raw: bytes) -> dict[str, Any] | None:
    """The report's own parts beside the PC it names, or None for any other shape."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if type(body) is not dict or not is_pc_device_id(body.get("node")):
        return None
    said = set(body) - {"node"}
    return body if said and said <= _SAID else None


async def pc_helper_status(request: Request) -> JSONResponse:
    """Hand one signed report to the queue, which checks the key and stores it."""
    if (getattr(request.app.state, "pc_helper_status_enabled", False) is not True
            or door_host(request.scope) is None):
        return _error(404, "not_found")
    call = getattr(getattr(request.app.state, "queue_client", None), "call", None)
    proof = door_proof(request)
    if not callable(call) or proof is None or not hex_32_bytes(proof["public"]):
        return _error(404, "not_found")
    try:
        # The bound every other thing a PC says about itself has.
        raw = await bounded_body(request, _MAX_PRESENCE_BODY_BYTES)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_helper_status", stage="read_body", exc=exc)
        return _error(400, "pc_helper_door_invalid")
    if raw is None:
        return _error(413, "pc_helper_door_too_large")
    report = _report(raw)
    if report is None:
        return _error(400, "pc_helper_door_invalid")
    try:
        outcome = await call("report_pc_helper_status", **report,
                             body_sha256=hashlib.sha256(raw).hexdigest(), device_proof=proof)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_helper_status", stage="queue_call", exc=exc)
        return _error(503, "pc_helper_door_unavailable")
    if not isinstance(outcome, dict):
        return _error(503, "pc_helper_door_unavailable")
    waiting = waiting_answer(outcome)
    if waiting is not None:
        return waiting
    if outcome.get("outcome") == "invalid":
        return _error(400, "pc_helper_door_invalid")
    moment = outcome.get("server_time")
    if outcome.get("outcome") == "stored" and type(moment) is int and moment > 0:
        return _response({"ok": True, "server_time": moment})
    return _error(404, "not_found")
