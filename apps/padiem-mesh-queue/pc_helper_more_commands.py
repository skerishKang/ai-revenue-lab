"""Two more kinds of user command a PC helper runs itself, once it says so (#9124, step six).

* A read-only command. The server marks exactly two fixed texts read-only (the list of drives, the PC's
  name: ``natural_pc_query_is_read_only``), and the mark is believed here only for those texts, in
  Windows PowerShell and nowhere but the user's own folder. The helper holds the same two texts and
  refuses a read-only job of any other. Like every read it may be offered again once its lease is over.
* A command with a large input. Its row carries a reference; the material waits beside the queue
  (pc_shell_input_store). The helper is given the server's own launch text for it and asks for the
  bytes through the jobs door, a piece at a time (pc_helper_job_data). It is a write like any other
  command: one attempt, and a taken one whose lease ran out ends as ``no_reply``.

Both need a helper whose last ask said it runs them (``commands_level`` 2) and takes the per-job stop
read. A waiting one whose helper stops saying so goes back to the executor untouched.
"""
from __future__ import annotations

from padiem_ai_core.pc_gateway import is_pc_shell_job_operation

from app.claw_general_pc_intent import natural_pc_query_is_read_only
from app.history import _changed_rows
from app.oracle_mesh_shell_input import helper_shell_input_material, shell_input_ref, staged_for
from pc_helper_sessions import LEVEL_SESSIONS, SESSION_ROW, helper_material, is_session_row

LEVEL_PLAIN, LEVEL_MORE = 1, 2

#: Waiting commands of these kinds and session operations. A row's own first letters tell them from a request.
_WAITING = """
    SELECT h.dispatch_id, h.link_id, d.node_ref, d.read_only, d.command_text FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.state='assigned' AND d.kind='command' AND COALESCE(d.user_mode,0)=1
      AND (COALESCE(d.read_only,0)=1 OR substr(d.command_text, 1, 15)='pc-shell-input:'
           OR substr(d.command_text, 1, length(?))=?)
"""


def is_large_input(arguments, job_operation) -> bool:
    """Whether a staged user command is a large input staged for exactly this owner, run and PC."""
    marker = shell_input_ref(arguments.get("command_text"))
    return (marker is not None and arguments.get("read_only") is not True
            and is_pc_shell_job_operation(job_operation) and staged_for(marker, arguments))


def is_read_only_request(material) -> bool:
    """Whether a helper request is one of the server's fixed read-only texts and nothing beside it."""
    return (material["shell"] == "powershell" and material["cwd"] is None
            and natural_pc_query_is_read_only(material["command"]))


def command_level(row) -> int:
    """The level of commands a helper must say for this user command."""
    if is_session_row(row.get("command_text")):
        return LEVEL_SESSIONS
    more = row.get("read_only") in (True, 1) or shell_input_ref(row.get("command_text")) is not None
    return LEVEL_MORE if more else LEVEL_PLAIN


def command_work_of_row(row) -> dict:
    """What a taken user command's job carries instead of a large input's reference, or of a session's row."""
    if is_session_row(row["command_text"]):
        return {"command_text": helper_material(row["command_text"])}
    marker = shell_input_ref(row["command_text"])
    if marker is None:
        return {}
    return {"command_text": helper_shell_input_material(marker.digest), "input": {"sha256": marker.digest}}


async def sweep_waiting_commands(jobs) -> None:
    for row in await jobs.db.prepare(_WAITING).bind(SESSION_ROW, SESSION_ROW).all():
        if jobs.present(row["link_id"], commands=command_level(row)):
            continue
        written = await jobs.db.prepare(
            "UPDATE queue_helper_jobs SET state='ended' WHERE dispatch_id=? AND link_id=? AND state='assigned'"
        ).bind(row["dispatch_id"], row["link_id"]).run()
        if _changed_rows(written) == 1:
            jobs.door._audit("handed_back", "command_not_offered", row["node_ref"], "",
                             head="pc_helper_job action=assign", tail=" attempt=none")
