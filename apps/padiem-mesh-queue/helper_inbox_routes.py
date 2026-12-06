"""The executor's read of what one job's helper has reported (#9124).

The other half of the report lane: the PC writes through the public Chat door, and the
executor reads here instead of asking the PC over the console. Both legs are served by
the PC queue only, which listens on loopback, and both take the channel secret the
claim poll takes. Nothing here claims, renews or changes a dispatch.

    POST .../mesh-reads/helper-inbox          {"dispatch_id", "after_seq"?}
        -> next_seq, the byte counts so far, when the last report came and what it
           was, the end once it arrived whole, and whether the lane gave this job up.
           With "X-Oracle-Mesh-Wait: 5" the answer is held until a report newer than
           after_seq is there, or the hold runs out.
    POST .../mesh-reads/helper-inbox/output   {"dispatch_id", "stream", "offset"}
        -> the bytes of that stream from offset; an empty body at its end.
    POST .../mesh-reads/helper-finals         {}
        -> #9124 step six, only while MESH_QUEUE_PC_HELPER_COMMANDS is on: the oldest whole
           final of a job the helper ran itself, with what the executor submits it with
           (the attempt's nonce, the node, status, exit code, both streams), or null.
"""
from __future__ import annotations

import asyncio
import time

from starlette.requests import Request
from starlette.responses import Response

from app.oracle_mesh_http import _channel_proof, _channel_source, _error, _read_body, _response

HELPER_INBOX_PATH = "/api/claw/connector/mesh-reads/helper-inbox"
HELPER_INBOX_OUTPUT_PATH = HELPER_INBOX_PATH + "/output"
HELPER_FINALS_PATH = "/api/claw/connector/mesh-reads/helper-finals"
WAIT_SECONDS = 5  # tier-limit-keep: 3 the claim poll's own hold; the executor asks again at once
_WAIT_STEP = 0.2

__all__ = [
    "HELPER_FINALS_PATH", "HELPER_INBOX_OUTPUT_PATH", "HELPER_INBOX_PATH", "helper_finals",
    "helper_inbox", "helper_inbox_output",
]


def _refusal(request: Request):
    source = _channel_source(request)
    if source is None:
        return _error(503, "oracle_mesh_unconfigured")
    if not _channel_proof(request, source):
        return _error(403, "oracle_mesh_channel_rejected")
    return None


async def helper_inbox(request: Request):
    refused = _refusal(request)
    if refused is not None:
        return refused
    body = await _read_body(request, frozenset({"dispatch_id"}), optional=frozenset({"after_seq"}))
    after = body.get("after_seq", 0) if body is not None else None
    if type(after) is not int or after < 0:
        return _error(400, "helper_inbox_invalid")
    store = request.app.state.pc_helper_report_store
    hold = WAIT_SECONDS if request.headers.get("x-oracle-mesh-wait", "") == "5" else 0
    deadline = time.monotonic() + hold
    while True:
        view = await store.helper_inbox(dispatch_id=body["dispatch_id"])
        if view is None:
            return _error(404, "helper_inbox_unknown")
        moved = view["next_seq"] - 1 > after or view["final"] or view["refused"]
        if moved or time.monotonic() >= deadline:
            return _response({"ok": True, **view})
        await asyncio.sleep(_WAIT_STEP)


async def helper_inbox_output(request: Request):
    refused = _refusal(request)
    if refused is not None:
        return refused
    body = await _read_body(request, frozenset({"dispatch_id", "stream", "offset"}))
    if body is None:
        return _error(400, "helper_inbox_invalid")
    data = await request.app.state.pc_helper_report_store.read_helper_output(**body)
    if data is None:
        return _error(404, "helper_inbox_unknown")
    return Response(data, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store"})


async def helper_finals(request: Request):
    refused = _refusal(request)
    if refused is not None:
        return refused
    if await _read_body(request, frozenset()) is None:
        return _error(400, "helper_finals_invalid")
    store = getattr(request.app.state, "pc_helper_command_store", None)
    if store is None:
        return _error(404, "not_found")
    return _response({"ok": True, "job": await store.next_final()})
