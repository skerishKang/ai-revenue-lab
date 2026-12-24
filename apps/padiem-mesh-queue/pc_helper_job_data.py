"""The bytes of a large write or edit, handed to the helper that holds the job (#9124 files levels 7 and 8).

The jobs door's answer is bounded, so a write longer than one answer is given without its bytes. The
helper that took it asks for them through the same door, with the same signature: the body names the
job, the attempt and the place to go on from. Nothing is stored here for it - every piece is cut from
the command the row already holds, recognised again byte for byte (``staged_write``) - and nothing on
the PC starts before the helper has all of them and their digest is the one the operation names.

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

_HELD = """
    SELECT d.command_text FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.dispatch_id=? AND h.link_id=? AND h.attempt=? AND h.state='leased'
      AND d.state='pending' AND d.nonce_sha256=h.nonce_sha256 AND d.kind='command'
      AND COALESCE(d.user_mode,0)=0 AND COALESCE(d.read_only,0)=0 AND COALESCE(d.termination,'')<>'cancelled'
"""


async def job_data(jobs, *, per_window, node, body_sha256, device_proof, dispatch_id, attempt, offset) -> dict[str, Any]:
    """One piece of a large write from ``offset`` on, for the helper attempt that holds the job."""
    if (not isinstance(dispatch_id, str) or type(attempt) is not int or attempt < 1
            or type(offset) is not int or offset < 0):
        return {"outcome": "unknown"}

    async def piece(link_id, epoch):
        row = await jobs.db.prepare(_HELD).bind(dispatch_id, link_id, attempt).first()
        staged = staged_write(row["command_text"]) if row is not None and jobs.file_writes else None
        large = staged is not None and staged[0]["op"] in LARGE_OPS
        # An edit's two texts are one run of bytes, in the order both sides know (payload_sizes).
        content = b"".join(base64.b64decode(staged[1][name]) for name in payload_sizes(staged[0])) if large else b""
        if offset >= len(content):
            return {"outcome": "unknown"}, "refused", "no_such_piece", " attempt=none"
        part = content[offset:offset + PIECE_BYTES]
        return ({"outcome": "piece", "offset": offset, "size": len(content), "server_time": epoch,
                 "content": base64.b64encode(part).decode("ascii")}, "handed", "piece", " attempt=%d" % attempt)

    return await jobs.door.guarded(
        kind="data", head="pc_helper_job action=data", authorize=jobs.door.device_keys.authorize_take,
        per_window=per_window, node=node, body_sha256=body_sha256, device_proof=device_proof, work=piece)


__all__ = ["job_data"]
