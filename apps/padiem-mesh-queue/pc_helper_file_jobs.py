"""The queue's part of direct file reads and changes on the helper (#9124, files).

The file lane's reads (listings, name searches, text ranges) are staged as the PowerShell command
the server has always built, now optionally led by a header that says the same thing in the
helper's terms (padiem_ai_core.pc_file_op_wire). This module decides whether a freshly staged
read is also handed to its PC's helper. It adds no table and no way in for a result: the helper's
job, its reports and its final use #9533, #9292 and the finals route unchanged.

* Off unless MESH_QUEUE_PC_HELPER_FILES=on, and only on top of the commands (#9542) and the
  public stop read. Off, nothing here runs and no command is handed over for its header.
* Which reads. A foreground or background command that is read-only, not a user-mode command,
  and whose text starts with a header that is byte for byte what the server builds. A read-only
  row without one is not looked at; the changes have their own rule below.
* Which PC. The same live link the other helper commands need (an account's own active link with a
  device key, not paused; the administrator's managed mark is not asked about), and the header's folder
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
* Changes (level 3: write, edit, new folder; level 4: move, delete, chat attachment) only while MESH_QUEUE_PC_HELPER_FILE_WRITES=on. The
  command must be byte for byte the one the server builds from its header and its own bytes
  (``staged_write``), and the recorded job's expected size and digest must be that header's. A
  change is one attempt: a waiting one may still go back to the executor untouched, a taken one
  whose lease ran out ends as ``no_reply`` (#7562) and is never offered again to anybody. It keeps
  the PC's console line while it runs, so changes on one PC stay in their order.
* A whole file (level 5) is the file lane's own ``kind='read'`` row, which carries no command. What the
  helper is asked for is said from that row alone (``whole_file_op``): the approved folder, the path
  below it and the size bound are the ones the executor's poll would name for the same row. The
  helper reports the file's bytes as they are; the executor that carries the final gives them the
  shape it gives a file it fetched itself, so the result route sees no difference. The read of one file
  the deployment names (Claw's TXT read) is the same kind of row; its folder is what stands before the
  staged path, and like any other it must be one of the PC's approved folders, else the executor reads it.
* A search inside files and the file panel's search by name (level 6) are header-led commands like the
  other reads.
* A part of a document (PDF, Excel, Word, HWPX) is asked of the helper as that same whole-file read, so
  the helper needs no document parser and no level of its own for it. The final says it is a document,
  and Chat's result route reads the part the command's header names with the server's parser.
"""
from __future__ import annotations

import json
from typing import Any

from padiem_ai_core.pc_file_op_wire import (
    LARGE_OPS, OP_ATTACH_COMMIT, OP_READ_DOCUMENT, OP_READ_FILE, checked_file_op, decode_file_op, helper_file_op, is_change,
    op_job, op_level, root_key,
)

from app.history import _changed_rows, _now_iso
from app.oracle_mesh_pc_paths import _PC_FILES_READ_ROOT_REF
from app.oracle_mesh_poll import _oracle_mesh_poll_granted_root, _oracle_mesh_poll_max_bytes
from app.pc_file_write_direct import staged_write
from pc_helper_report_store import JOB_BYTES

#: One file read (or change: the last bound value says which). The row must still be unclaimed and not cancelled; the link must be live, and the
#: header's folders must each be one of its active approved folders (spelled by root_key).
_ASSIGN_FILE = """
    INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, attempt, assigned_at)
    SELECT d.dispatch_id, l.link_id, l.mesh_node_id, 'assigned', 0, ?
    FROM oracle_mesh_dispatch AS d
    JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
    JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE d.dispatch_id=? AND d.state='pending' AND d.nonce_sha256 IS NULL
      AND d.kind IN ('command', 'read') AND COALESCE(d.user_mode,0)=0
      AND COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END)=?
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

#: File work still waiting for a helper: every console-mode row here that is no browser or screen step.
_WAITING_FILE = """
    SELECT h.dispatch_id, h.link_id, d.node_ref, d.kind, d.command_text, d.root_ref, d.path_relative,
           d.file_path, d.tool_request_ref FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.state='assigned' AND COALESCE(d.user_mode,0)=0 AND d.kind<>'desktop'
      AND substr(d.tool_request_ref, 1, 11)<>'pc_browser:'
"""

_COMMAND = """
    SELECT kind, command_text, root_ref, path_relative, file_path, tool_request_ref
    FROM oracle_mesh_dispatch WHERE dispatch_id=? AND COALESCE(user_mode,0)=0
"""

_AUDIT_HEAD = "pc_helper_job action=assign"


def _named_file_root(row) -> str | None:
    """The folder of a read whose file the deployment names: what stands before the staged path."""
    file_path, relative = row.get("file_path"), row.get("path_relative")
    if not isinstance(file_path, str) or not isinstance(relative, str) or not relative:
        return None
    whole, tail = file_path.replace("\\", "/"), "/" + relative
    return whole[:-len(tail)] or None if whole.lower().endswith(tail.lower()) else None


def whole_file_op(row) -> dict[str, Any] | None:
    """The whole-file read one ``kind='read'`` row stands for, or None (a share, another lane's row)."""
    root = (_oracle_mesh_poll_granted_root(row) if row.get("root_ref") == _PC_FILES_READ_ROOT_REF
            else _named_file_root(row))
    if root is None:
        return None
    return checked_file_op({"v": 1, "op": OP_READ_FILE, "root": root, "relative": row["path_relative"],
                            "max_bytes": _oracle_mesh_poll_max_bytes(row)})


def _operation(row) -> dict[str, Any] | None:
    """What a staged row asks for: a read row says it itself, a command says it in its header."""
    if row["kind"] == "read":
        return whole_file_op(row)
    operation = decode_file_op(row["command_text"])
    if operation is None:
        staged = staged_write(row["command_text"])          # a change right below the row's bound has no header
        return None if staged is None else staged[0]
    return None if operation["op"] == OP_READ_FILE else operation


def file_read_job(arguments, job_operation) -> dict[str, Any] | None:
    """The checked operation of a staged read the helper may do for itself, else None."""
    # Staged without a word about it, a row is a read and a read is read-only, as the row itself then says.
    kind = arguments.get("kind", "read")
    read_only = arguments.get("read_only")
    if (kind not in ("command", "read") or arguments.get("user_mode") is True
            or not (read_only is True or kind == "read" and read_only is None)):
        return None
    operation = _operation({"command_text": None, **arguments, "kind": kind})
    if operation is None or is_change(operation):
        return None
    if job_operation is not None and job_operation.get("op") != op_job(operation):
        return None
    return operation


def file_write_job(arguments, job_operation) -> dict[str, Any] | None:
    """The checked operation of a staged change the helper may make itself, else None."""
    if (arguments.get("kind") != "command" or arguments.get("user_mode") is True
            or arguments.get("read_only") is True):
        return None
    staged = staged_write(arguments.get("command_text"))
    if staged is None:
        return None
    operation = staged[0]
    if job_operation is not None and (
            job_operation.get("op") != op_job(operation)
            or (job_operation.get("mode") == "append") != operation.get("append", False)
            or (job_operation.get("mode") == "attachment") != (operation["op"] == OP_ATTACH_COMMIT)
            or job_operation.get("expected_bytes") != operation.get("bytes")
            or job_operation.get("expected_sha256") != operation.get("sha256")):
        return None
    return operation


def file_work_of_row(row) -> dict[str, Any]:
    """What a taken row's job carries beside the command: a read's operation, or a change with its bytes.

    A change goes without its command text: the helper runs no text, and the text would not fit the
    door's answer.
    """
    if row["user_mode"] == 0 and not row["read_only"]:
        staged = staged_write(row["command_text"])
        if staged is not None:
            # A large change goes without its bytes; the helper asks for them (pc_helper_job_data).
            data = {} if staged[0]["op"] in LARGE_OPS else staged[1]
            return {"file_op": staged[0], "file_data": data, "command_text": None}
    operation = file_op_of_row(row)
    if operation is None:
        return {}
    if operation["op"] == OP_READ_DOCUMENT:
        return {"file_op": helper_file_op(operation, most_bytes=JOB_BYTES), "kind": "read", "command_text": None}
    return {"file_op": operation}


def final_kind(row) -> dict[str, str]:
    """What a finished file job tells the executor about its bytes; nothing for any other job."""
    operation = file_op_of_row(row) if row["kind"] == "read" or row["command_text"] else None
    word = {OP_READ_FILE: "read", OP_READ_DOCUMENT: "document"}.get(operation["op"]) if operation else None
    return {} if word is None else {"kind": word}


def file_op_of_row(row) -> dict[str, Any] | None:
    """The operation a taken row names (read-only, console mode, header exact), else None."""
    if row["user_mode"] != 0 or not row["read_only"]:
        return None
    operation = _operation(row)
    return None if operation is None or is_change(operation) else operation


def level_of(row) -> int:
    """The level a helper must say for this staged file work; a text without a header needs the first."""
    operation = _operation(row)
    return 1 if operation is None else op_level(operation)


async def helper_may_take(jobs, *, dispatch_id, link_id) -> bool:
    """Whether the helper that is asking runs this row's read (any row that is no file read: yes).

    A read whose lease ran out is offered again, and the helper that asks now may be an older one
    than the helper that took it first. A read above its level is left for the executor.
    """
    row = await jobs.db.prepare(_COMMAND).bind(dispatch_id).first()
    if row is None or _operation(row) is None:
        return True
    return _runs(jobs, link_id, row)


def _runs(jobs, link_id, row) -> bool:
    """Whether this link's helper runs the row's work now: its level, and the switch of that kind of work."""
    operation = _operation(row)
    if operation is not None and not (jobs.file_writes if is_change(operation) else jobs.file_jobs):
        return False
    return jobs.present(link_id, files=level_of(row))


async def assign_file_job(jobs, *, dispatch_id, roots, write=False) -> dict[str, str]:
    """Give one never-claimed file read (or change) to the helper path (not an RPC name)."""
    if (not isinstance(dispatch_id, str) or not dispatch_id or not isinstance(roots, list) or not roots
            or not all(isinstance(root, str) for root in roots)):
        return {"outcome": "unknown"}
    written = await jobs.db.prepare(_ASSIGN_FILE).bind(
        _now_iso(), dispatch_id, int(not write), json.dumps([root_key(root) for root in roots])).first()
    node = await jobs._node_of(dispatch_id)
    if written is not None:
        jobs.door._audit("assigned", "file", node, "", head=_AUDIT_HEAD, tail=" attempt=0")
        return {"outcome": "assigned"}
    jobs.door._audit("refused", "file_refused", node, "", head=_AUDIT_HEAD, tail=" attempt=none")
    return {"outcome": "unknown"}


async def sweep_waiting_files(jobs) -> None:
    """File work still waiting goes back to the executor, untouched, once its helper stops saying it runs it."""
    for row in await jobs.db.prepare(_WAITING_FILE).all():
        if _runs(jobs, row["link_id"], row):
            continue
        written = await jobs.db.prepare(
            "UPDATE queue_helper_jobs SET state='ended' "
            "WHERE dispatch_id=? AND link_id=? AND state='assigned'"
        ).bind(row["dispatch_id"], row["link_id"]).run()
        if _changed_rows(written) == 1:
            jobs.door._audit("handed_back", "files_not_offered", row["node_ref"], "",
                             head=_AUDIT_HEAD, tail=" attempt=none")
