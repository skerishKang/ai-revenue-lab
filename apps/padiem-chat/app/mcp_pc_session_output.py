"""Read a verified helper reply from the shared PC output store."""

from __future__ import annotations

import logging

from padiem_ai_core.pc_output_cursor import iter_verified_output

from .claw_local_task_result_projection import result_message_id
from .history import validate_conversation_id
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


async def read_session_original(request, *, identity, dispatch, conversation_id):
    history = request.app.state.history_store
    reference = getattr(history, "reference_pc_original", None)
    subject_id = identity.get("subject_id")
    if not callable(reference) or not subject_id:
        from .mcp_gateway_shell import _read_original
        return await _read_original(request, uid=identity["user_id"], dispatch=dispatch,
                                    run_row={"conversation_id": conversation_id})
    cid = validate_conversation_id(conversation_id)
    if not cid:
        return None
    owner = dict(user_id=identity["user_id"], subject_id=subject_id,
                 run_id=dispatch["run_id"], device_id=identity["device_id"])
    try:
        message_id = result_message_id(conversation_id=cid, command_id=dispatch["command_id"],
                                       revision_ref=dispatch["revision_ref"])
        ref = await reference(**owner, dispatch=dispatch, conversation_id=cid, message_id=message_id)

        async def fetch(payload):
            return await history.read_pc_output(**owner, **payload)

        # The helper protocol returns one session observation per operation.
        # Its own cursor in the header addresses the live session's output.
        return "".join([page async for page in iter_verified_output(
            ref, fetch=fetch, sha256=dispatch["result_sha256"],
        )])
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="mcp_pc_session_output", stage="read_session_original", exc=exc)
        return None
