"""The queue's part of direct file reads on the helper (#9124, files).

The file lane's reads (listings, name searches, text ranges) are staged as the PowerShell command
the server has always built, now optionally led by a header that says the same thing in the
helper's terms (padiem_ai_core.pc_file_op_wire). This module decides whether a freshly staged
read is also handed to its PC's helper. It adds no table and no way in for a result: the helper's
job, its reports and its final use #9533, #9292 and the finals route unchanged.

* Off unless MESH_QUEUE_PC_HELPER_FILES=on, and only on top of the commands (#9542) and the
  public stop read. Off, nothing here runs and no command is handed over for its header.
* Which reads. A foreground or background command that is read-only, not a user-mode command,
  and whose text starts with a header that is byte for byte what the server builds. A write, a
  move or a delete never carries one, and a read-only row without one is not looked at.
* Which PC. The same live link the other helper commands need (an account's own active link with a
  device key, not paused, marked managed - that mark is not changed here), and the header's folder
  must be one of that very link's active approved folders (every one of them, when a search names
  several), compared in the one spelling ``root_key`` gives. The server already checked the owner and the folder before the row existed;
  this is the second look, in SQL, at the row itself.
* Which helper. One that asked its jobs door within one lease and said at that ask that it runs
  file reads and takes the per-job stop read, and whose level is at least the read's own
  (``op_level``: a helper of the first slice says nothing about a level and is given the first
  slice's two reads only). Any other ask hands a read that is still waiting
  back to the executor untouched, so a read the helper does not take is read exactly as today.
* Assignment is one conditional INSERT (``ON CONFLICT DO NOTHING``), so a row has one owner: the
  executor's poll skips an assigned row, and a taken row is claimed by one conditional UPDATE.
* A read may run twice (a lease that ran out is offered again, to the helper or the executor); it
  changes nothing on the PC, so both runs give the same answer, and the inbox tells attempts apart.
"""
from __future__ import annotations

import json
from typing import Any

from padiem_ai_core.pc_file_op_wire import decode_file_op, op_job, op_level, root_key

from app.history import _changed_rows, _now_iso

#: One file read. The row must still be unclaimed and not cancelled; the link must be live, and the
#: header's folders must each be one of its active approved folders (spelled by root_key).
_ASSIGN_FILE = """
    INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, attempt, assigned_at)
    SELECT d.dispatch_id, l.link_id, l.mesh_node_id, 'assigned', 0, ?
    FROM oracle_mesh_dispatch AS d
    JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
    JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE d.dispatch_id=? AND d.state='pending' AND d.nonce_sha256 IS NULL
      AND d.kind='command' AND COALESCE(d.user_mode,0)=0
      AND COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END)=1
      AND COALESCE(d.termination,'')<>'cancelled'
      AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
      AND NOT EXISTS (
        SELECT 1 FROM json_each(?) AS asked
        WHERE NOT EXISTS (SELECT 1 FROM json_each(l.roots_json) AS r
                          WHERE json_extract(r.value,'$.state')='active'
                            AND lower(rtrim(replace(json_extract(r.value,'$.path'), char(92), '/'), '/'))
                                =asked.value))
    LIMIT 1
    ON CONFLICT(dispatch_id) DO NOTHING RETURNING link_id
"""

#: File reads still waiting for a helper. Only file reads are read-only console-mode rows here.
_WAITING_FILE = """
    SELECT h.dispatch_id, h.link_id, d.node_ref, d.command_text FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.state='assigned' AND COALESCE(d.user_mode,0)=0
      AND COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END)=1
"""

_COMMAND = """
    SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=? AND COALESCE(user_mode,0)=0
      AND COALESCE(read_only, CASE WHEN kind='read' THEN 1 ELSE 0 END)=1
"""

_AUDIT_HEAD = "pc_helper_job action=assign"


def file_read_job(arguments, job_operation) -> dict[str, Any] | None:
    """The checked operation of a staged command the helper may read for itself, else None."""
    if (arguments.get("kind") != "command" or arguments.get("user_mode") is True
            or arguments.get("read_only") is not True):
        return None
    operation = decode_file_op(arguments.get("command_text"))
    if operation is None:
        return None
    if job_operation is not None and job_operation.get("op") != op_job(operation):
        return None
    return operation


def file_op_of_row(row) -> dict[str, Any] | None:
    """The operation a taken row names (read-only, console mode, header exact), else None."""
    if row["user_mode"] != 0 or not row["read_only"]:
        return None
    return decode_file_op(row["command_text"])


def level_of(command_text) -> int:
    """The level a helper must say for this staged read; a text without a header needs the first."""
    operation = decode_file_op(command_text)
    return 1 if operation is None else op_level(operation)


async def helper_may_take(jobs, *, dispatch_id, link_id) -> bool:
    """Whether the helper that is asking runs this row's read (any row that is no file read: yes).

    A read whose lease ran out is offered again, and the helper that asks now may be an older one
    than the helper that took it first. A read above its level is left for the executor.
    """
    row = await jobs.db.prepare(_COMMAND).bind(dispatch_id).first()
    if row is None or decode_file_op(row["command_text"]) is None:
        return True
    return jobs.present(link_id, files=level_of(row["command_text"]))


async def assign_file_job(jobs, *, dispatch_id, roots) -> dict[str, str]:
    """Give one never-claimed file read to the helper path (not an RPC name)."""
    if (not isinstance(dispatch_id, str) or not dispatch_id or not isinstance(roots, list) or not roots
            or not all(isinstance(root, str) for root in roots)):
        return {"outcome": "unknown"}
    written = await jobs.db.prepare(_ASSIGN_FILE).bind(
        _now_iso(), dispatch_id, json.dumps([root_key(root) for root in roots])).first()
    node = await jobs._node_of(dispatch_id)
    if written is not None:
        jobs.door._audit("assigned", "file", node, "", head=_AUDIT_HEAD, tail=" attempt=0")
        return {"outcome": "assigned"}
    jobs.door._audit("refused", "file_refused", node, "", head=_AUDIT_HEAD, tail=" attempt=none")
    return {"outcome": "unknown"}


async def sweep_waiting_files(jobs) -> None:
    """A file read still waiting goes back to the executor, untouched, once its helper stops saying it runs them."""
    for row in await jobs.db.prepare(_WAITING_FILE).all():
        if jobs.present(row["link_id"], files=level_of(row["command_text"])):
            continue
        written = await jobs.db.prepare(
            "UPDATE queue_helper_jobs SET state='ended' "
            "WHERE dispatch_id=? AND link_id=? AND state='assigned'"
        ).bind(row["dispatch_id"], row["link_id"]).run()
        if _changed_rows(written) == 1:
            jobs.door._audit("handed_back", "files_not_offered", row["node_ref"], "",
                             head=_AUDIT_HEAD, tail=" attempt=none")
