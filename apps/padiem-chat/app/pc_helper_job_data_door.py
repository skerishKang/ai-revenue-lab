"""The jobs door, asked for the next bytes of a large write instead of a new job (#9124 files level 7).

    POST /api/pc/helper/jobs/take          (the same path, headers and signature as a take)
    body: {"node", "dispatch_id", "attempt", "offset"}

    200 {"ok": true, "piece": {"offset", "size", "content"}, "server_time": <Unix seconds>}
    404 for anything else: another PC's job, an earlier attempt, a job that ended, a place past the end

It is the same door on purpose: the public way to this host lets that one path through, and the body
is part of what the helper signs. A server that does not know this body answers 404 as it always did,
and is never asked, because it never hands out such a write.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from typing import Any

from starlette.responses import JSONResponse

from .oracle_mesh_http import _error, _response
from .pc_device_pairing_store import is_pc_device_id
from .pc_helper_door import waiting_answer
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
_FIELDS = {"node", "dispatch_id", "attempt", "offset"}
_DISPATCH = re.compile(r"dsp_[0-9a-f]{32}")


def data_ask(raw: bytes) -> dict[str, Any] | None:
    """The job, attempt and place one signed body asks bytes of, or None for any other body."""
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if (type(body) is not dict or set(body) != _FIELDS or not is_pc_device_id(body["node"])
            or not isinstance(body["dispatch_id"], str) or not _DISPATCH.fullmatch(body["dispatch_id"])
            or type(body["attempt"]) is not int or type(body["offset"]) is not int):
        return None
    return body


async def job_data_answer(call: Any, asked: dict[str, Any], raw: bytes, proof: dict[str, str]) -> JSONResponse:
    try:
        outcome = await call("read_pc_helper_job_data", **asked, body_sha256=hashlib.sha256(raw).hexdigest(),
                             device_proof=proof)
    except Exception as exc:
        log_swallowed_failure(_LOG, event="pc_helper_job_data_door", stage="queue_call", exc=exc)
        return _error(503, "pc_helper_door_unavailable")
    if not isinstance(outcome, dict):
        return _error(503, "pc_helper_door_unavailable")
    waiting = waiting_answer(outcome)
    if waiting is not None:
        return waiting
    if (outcome.get("outcome") != "piece" or not isinstance(outcome.get("content"), str)
            or any(type(outcome.get(key)) is not int for key in ("offset", "size", "server_time"))):
        return _error(404, "not_found")
    return _response({"ok": True, "piece": {key: outcome[key] for key in ("offset", "size", "content")},
                      "server_time": outcome["server_time"]})


__all__ = ["data_ask", "job_data_answer"]
