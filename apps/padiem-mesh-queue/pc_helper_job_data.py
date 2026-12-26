"""The bytes of a large write, edit or command input, handed to the helper that holds the job (#9124).

The jobs door's answer is bounded, so a write longer than one answer is given without its bytes. The
helper that took it asks for them through the same door, with the same signature: the body names the
job, the attempt and the place to go on from. Nothing is stored here for it - every piece is cut from
the command the row already holds, recognised again byte for byte (``staged_write``) - and nothing on
the PC starts before the helper has all of them and their digest is the one the operation names.

* A command with a large input is asked for the same way; its bytes are the material that waits for it
  beside the queue (pc_shell_input_store), which stays until the job is over.
* So is the text of a session's input (pc_helper_sessions). Its last ask, at the very end, says the helper
  has it all, and the text is dropped here.
* Only the attempt that holds the claim right now is answered: another PC, an earlier attempt, a job
  that ended or was stopped is ``unknown``.
* The pieces have a budget of their own at the door, the size of the takes' budget, so a large write
  never uses up the asks for the next job.
"""
from __future__ import annotations

import base64
from typing import Any

from app.oracle_mesh_helper_report import PIECE_BYTES
from app.pc_file_write_direct import staged_write
from padiem_ai_core.pc_file_op_wire import LARGE_OPS, payload_sizes
from pc_helper_sessions import is_session_row

_HELD = """
    SELECT d.command_text, COALESCE(d.user_mode,0) AS user_mode FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.dispatch_id=? AND h.link_id=? AND h.attempt=? AND h.state='leased'
      AND d.state='pending' AND d.nonce_sha256=h.nonce_sha256 AND d.kind='command'
      AND COALESCE(d.read_only,0)=0 AND COALESCE(d.termination,'')<>'cancelled'
"""


async def _content(jobs, row, dispatch_id, attempt) -> bytes:
    """All the bytes one held job may ask for; none for a job that carries its own."""
    if row is not None and row["user_mode"] == 1 and is_session_row(row["command_text"]):
        return b"" if jobs.session_texts is None else await jobs.session_texts.of(dispatch_id, attempt, row["command_text"])
    if row is not None and row["user_mode"] == 1:
        inputs = jobs.history.shell_inputs
        return (await inputs.material_for_helper(row["command_text"]) if inputs is not None else None) or b""
    staged = staged_write(row["command_text"]) if row is not None and jobs.file_writes else None
    if staged is None or staged[0]["op"] not in LARGE_OPS:
        return b""
    # An edit's two texts are one run of bytes, in the order both sides know (payload_sizes).
    return b"".join(base64.b64decode(staged[1][name]) for name in payload_sizes(staged[0]))


async def job_data(jobs, *, per_window, node, body_sha256, device_proof, dispatch_id, attempt, offset) -> dict[str, Any]:
    """One piece of a large write or input from ``offset`` on, for the helper attempt that holds the job."""
    if (not isinstance(dispatch_id, str) or type(attempt) is not int or attempt < 1
            or type(offset) is not int or offset < 0):
        return {"outcome": "unknown"}

    async def piece(link_id, epoch):
        row = await jobs.db.prepare(_HELD).bind(dispatch_id, link_id, attempt).first()
        content = await _content(jobs, row, dispatch_id, attempt)
        if offset == len(content) and jobs.session_texts is not None:
            jobs.session_texts.drop(dispatch_id)
        if offset >= len(content):
            return {"outcome": "unknown"}, "refused", "no_such_piece", " attempt=none"
        part = content[offset:offset + PIECE_BYTES]
        return ({"outcome": "piece", "offset": offset, "size": len(content), "server_time": epoch,
                 "content": base64.b64encode(part).decode("ascii")}, "handed", "piece", " attempt=%d" % attempt)

    return await jobs.door.guarded(
        kind="data", head="pc_helper_job action=data", authorize=jobs.door.device_keys.authorize_take,
        per_window=per_window, node=node, body_sha256=body_sha256, device_proof=device_proof, work=piece)


__all__ = ["job_data"]
