"""The door a PC helper connects at with its own key, and is told who it is (#9124).

Step four of the helper's direct connection: key (#9480) -> door -> job table -> commands.
This is the door and nothing behind it. A helper that holds a per-PC device key signs one
small request; the queue checks that key with the same verification the report door uses
(#9480) and answers who the key belongs to. There is no job table and no command here.

* It exists only when the operator sets MESH_QUEUE_PC_HELPER_DOOR=on in the Chat host AND
  the device keys are on (MESH_QUEUE_PC_DEVICE_KEYS=on). With either off the route is not
  registered at all, so the path answers exactly what any unknown path answers today.
* It answers only on the dedicated direct door (the second loopback port, named host):
  a request that came through the front never reaches it.
* A refusal is always the same 404, whichever check failed. Which check it was is written
  to the queue's audit line and nowhere a caller can read.

    POST /api/pc/helper/connect
    X-Padiem-Device-Public-Key: <32-byte Ed25519 public key, hex>
    X-Padiem-Device-Time:       <Unix seconds>
    X-Padiem-Device-Nonce:      <16 random bytes, hex, new every request>
    X-Padiem-Device-Proof:      <Ed25519 signature, hex>
    body: {"node": "<the PC's own Mesh node identity>"}

The signed text joins, with newlines and no trailing one: the connect domain, POST, this
path, the time, the nonce and the SHA-256 of the body. The key must belong to the link of
that very PC. The answer is {"ok": true, "connected": true, "pc": "<last six characters>",
"server_time": <Unix seconds>}.
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Any

from padiem_ai_core.pc_device_identity import is_pc_device_id
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from .direct_door import door_host
from .oracle_mesh_http import _error, _response
from .pc_device_key_wire import (
    CONNECT_PATH, CONNECT_PROOF_HEADER, REPORT_NONCE_HEADER, REPORT_PUBLIC_HEADER,
    REPORT_TIME_HEADER, hex_32_bytes, source_digest, valid_report_proof,
)

HELPER_DOOR_ENV = "MESH_QUEUE_PC_HELPER_DOOR"
PC_HELPER_CONNECT_PATH = CONNECT_PATH
BODY_BYTES = 1024  # tier-limit-keep: 6 read before any proof; the body is one node identity

__all__ = [
    "BODY_BYTES", "HELPER_DOOR_ENV", "PC_HELPER_CONNECT_PATH", "bounded_body", "door_proof",
    "helper_door_requested", "install_pc_helper_door", "node_of_body", "pc_helper_connect",
    "waiting_answer",
]


def helper_door_requested(env: Any) -> bool:
    return str(env.get(HELPER_DOOR_ENV, "") or "").strip().lower() == "on"


def install_pc_helper_door(app: Any, env: Any = None) -> bool:
    """Register the door only when both switches are on; otherwise change nothing at all."""
    env = os.environ if env is None else env
    if not helper_door_requested(env):
        return False
    if (getattr(app.state, "pc_device_keys_enabled", False) is not True
            or getattr(app.state, "queue_client", None) is None):
        print("pc_helper_door=off reason=device_keys_off", flush=True)
        return False
    app.router.routes.insert(0, Route(PC_HELPER_CONNECT_PATH, pc_helper_connect, methods=["POST"]))
    app.state.pc_helper_door_enabled = True
    if str(env.get("PADIEM_PC_HELPER_INSTALL_TICKET_ENABLED", "")).strip().lower() == "true":
        app.state.pc_helper_install_ticket_enabled = True
    return True


def door_proof(request: Request) -> dict[str, str] | None:
    names = (REPORT_PUBLIC_HEADER, REPORT_TIME_HEADER, REPORT_NONCE_HEADER, CONNECT_PROOF_HEADER)
    if any(len(request.headers.getlist(name)) != 1 for name in names):
        return None
    public, sent_at, nonce, signature = (request.headers[name] for name in names)
    if not valid_report_proof(public, sent_at, nonce, signature):
        return None
    return {"public": public, "sent_at": sent_at, "nonce": nonce, "signature": signature,
            "source_sha256": source_digest(request)}


async def bounded_body(request: Request, most: int = BODY_BYTES) -> bytes | None:
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdecimal() or int(declared) > most):
        return None
    pieces, size = [], 0
    async for piece in request.stream():
        size += len(piece)
        if size > most:
            return None
        pieces.append(piece)
    return b"".join(pieces)


def node_of_body(raw: bytes) -> str | None:
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if type(body) is not dict or set(body) != {"node"}:
        return None
    node = body["node"]
    return node if is_pc_device_id(node) else None


def waiting_answer(outcome: dict) -> JSONResponse | None:
    """The answer for a PC or a source that has to wait, or None when the outcome is not that."""
    if outcome.get("outcome") not in ("throttled", "limited"):
        return None
    response = _error(429, "pc_helper_door_throttled")
    retry = outcome.get("retry_after")
    response.headers["Retry-After"] = str(retry if type(retry) is int and retry > 0 else 1)
    return response


def _answer(outcome: Any) -> JSONResponse:
    if not isinstance(outcome, dict):
        return _error(503, "pc_helper_door_unavailable")
    waiting = waiting_answer(outcome)
    if waiting is not None:
        return waiting
    word = outcome.get("outcome")
    pc, moment = outcome.get("pc"), outcome.get("server_time")
    if (word == "connected" and isinstance(pc, str) and pc and type(moment) is int
            and moment > 0):
        return _response({"ok": True, "connected": True, "pc": pc, "server_time": moment})
    return _error(404, "not_found")


async def pc_helper_connect(request: Request) -> JSONResponse:
    """Verify one signed connect request and ask the queue who the key belongs to."""
    if (getattr(request.app.state, "pc_helper_door_enabled", False) is not True
            or door_host(request.scope) is None):
        return _error(404, "not_found")
    call = getattr(getattr(request.app.state, "queue_client", None), "call", None)
    proof = door_proof(request)
    if not callable(call) or proof is None or not hex_32_bytes(proof["public"]):
        return _error(404, "not_found")
    try:
        raw = await bounded_body(request)
    except Exception:
        return _error(400, "pc_helper_door_invalid")
    if raw is None:
        return _error(413, "pc_helper_door_too_large")
    node = node_of_body(raw)
    if node is None:
        return _error(404, "not_found")
    try:
        options = {}
        if getattr(request.app.state, "pc_helper_install_ticket_enabled", False) is True:
            options["install_receipt"] = True
        outcome = await call("connect_pc_helper", node=node, **options,
                             body_sha256=hashlib.sha256(raw).hexdigest(), device_proof=proof)
    except Exception:
        return _error(503, "pc_helper_door_unavailable")
    return _answer(outcome)
