"""The queue's part of screen steps on the helper (#9124, desktop).

A screen step is a ``kind='desktop'`` row: a look at the screen, a click, a typed text or a key combo.
The Mesh executor runs it over its own relay today. This module decides whether a freshly staged step
goes to its PC's helper instead, and keeps the one rule that matters here: an input runs once.

* Off unless MESH_QUEUE_PC_HELPER_DESKTOP=on, and only on top of the commands (#9542) and the public
  stop read. Off, a desktop row is not looked at here and stays with the executor.
* Which helper. One that asked its jobs door within one lease and said at that ask that it runs screen
  steps and takes the per-job stop read, for the account's own live link to exactly that PC. A helper
  that says nothing about screen steps never sees one.
* An input given to the helper's path never goes back to the executor. One that nobody took ends as
  ``not_executed`` (certain: nothing left the queue); one that was taken and not answered within its lease
  ends as ``no_reply`` (#7562: nobody knows), and neither is handed to anybody again. A look changes
  nothing, so one that nobody took goes back to the executor.
* A click names the picture its coordinates were read from. That is the last finished look of the same
  run on the same PC. Its word for the screens is kept in memory from the helper's own answer. A look the
  executor took keeps its click with the executor; a click without a look, or whose word is not here any
  more, is not made: the screen has to be looked at again first.
* A typed text is taken out of its one-shot store when the helper takes the job, and is gone from here
  with that. A text that is not there any more ends the step as not executed.
* One screen step at a time on one PC.

Nothing here writes a text, a combo, a coordinate or a picture to a log line.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from app.history import _changed_rows, _now_iso
from app.oracle_mesh_desktop_ops import _desktop_text_ref, _parse_desktop_op_text
from desktop_text_store import text_marker
from pc_helper_report_store import _QUIET_SECONDS, LOOK

_AUDIT_HEAD = "pc_helper_job action=assign"
_SCREEN = re.compile(r"[0-9a-f]{64}")

#: The account's own live link to exactly this PC, with a device key. The row must be unclaimed.
_ASSIGN_DESKTOP = """
    INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, attempt, assigned_at)
    SELECT d.dispatch_id, l.link_id, l.mesh_node_id, 'assigned', 0, ?
    FROM oracle_mesh_dispatch AS d
    JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
    JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE d.dispatch_id=? AND d.state='pending' AND d.nonce_sha256 IS NULL
      AND d.kind='desktop' AND COALESCE(d.user_mode,0)=0 AND COALESCE(d.read_only,0)=0
      AND COALESCE(d.termination,'')<>'cancelled'
      AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
    LIMIT 1
    ON CONFLICT(dispatch_id) DO NOTHING RETURNING link_id
"""

#: Screen steps nobody took yet, and whether their link could still take them.
_WAITING_DESKTOP = """
    SELECT h.dispatch_id, h.link_id, d.node_ref, d.command_text,
           EXISTS (SELECT 1 FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id
                   WHERE l.link_id=h.link_id AND l.state='active' AND l.paused_at IS NULL
                     AND l.device_keys_disabled=0) AS live_link
    FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.state='assigned' AND d.kind='desktop' AND d.state='pending' AND d.nonce_sha256 IS NULL
"""

#: A step nobody ever had: it ends, and the end says that nothing was done.
_END_UNSTARTED = """
    UPDATE oracle_mesh_dispatch SET state='failed', termination=CASE
        WHEN COALESCE(termination,'')='cancelled' THEN 'cancelled' ELSE ? END
    WHERE dispatch_id=? AND kind='desktop' AND state='pending' AND nonce_sha256 IS NULL
"""

#: The same for every input that was given to the helper's path before this process started: neither the
#: helper's word nor a typed text outlives the process, and the executor must not get it.
_END_LEFT_BEHIND = """
    UPDATE oracle_mesh_dispatch SET state='failed', termination=CASE
        WHEN COALESCE(termination,'')='cancelled' THEN 'cancelled' ELSE 'not_executed' END
    WHERE kind='desktop' AND command_text<>? AND state='pending' AND nonce_sha256 IS NULL
      AND dispatch_id IN (SELECT dispatch_id FROM queue_helper_jobs WHERE state='assigned')
"""

#: The last finished look before one click, in the same run on the same PC, and who took it.
_LAST_LOOK = """
    SELECT look.dispatch_id, EXISTS (SELECT 1 FROM queue_helper_jobs AS h
        WHERE h.dispatch_id=look.dispatch_id AND h.nonce_sha256=look.nonce_sha256) AS by_helper
    FROM oracle_mesh_dispatch AS click
    JOIN oracle_mesh_dispatch AS look ON look.user_id=click.user_id AND look.run_id=click.run_id
      AND look.node_ref=click.node_ref AND look.rowid<click.rowid
    WHERE click.dispatch_id=? AND look.kind='desktop' AND look.command_text=? AND look.state='done'
    ORDER BY look.rowid DESC LIMIT 1
"""

#: Another screen step somebody is doing on the same PC right now.
_BUSY = """
    SELECT 1 FROM oracle_mesh_dispatch AS mine
    JOIN oracle_mesh_dispatch AS other ON other.node_ref=mine.node_ref AND other.dispatch_id<>mine.dispatch_id
    WHERE mine.dispatch_id=? AND other.kind='desktop' AND other.state='pending'
      AND other.nonce_sha256 IS NOT NULL AND (other.claimed_until IS NULL OR other.claimed_until>?)
    LIMIT 1
"""


def desktop_step(arguments) -> str | None:
    """The operation of one staged screen step as the server builds it, else None."""
    if (arguments.get("kind") != "desktop" or arguments.get("user_mode") is True
            or arguments.get("read_only") is True):
        return None
    parsed = _parse_desktop_op_text(arguments.get("command_text"))
    if parsed is None or (parsed[0] == "type" and _desktop_text_ref(arguments["command_text"]) is None):
        return None
    return parsed[0]


def screen_of_answer(frame: bytes) -> str | None:
    """The screens' word in one answer of the helper to a look, or None when it holds none."""
    size = int.from_bytes(frame[:4], "big")  # tier-limit-keep: 3 받는 쪽 한계 - 답 묶음 앞 4바이트는 머리말 길이다
    try:
        header = json.loads(frame[4:4 + size].decode("utf-8"))  # tier-limit-keep: 3 받는 쪽 한계 - 답 묶음 앞 4바이트는 머리말 길이다
    except ValueError:
        return None
    screen = header.get("screen") if type(header) is dict and header.get("state") == "captured" else None
    return screen if isinstance(screen, str) and _SCREEN.fullmatch(screen) else None


class SeenScreens:
    """The screens' word of each look the helper answered, in memory only, for a day."""

    def __init__(self) -> None:
        self._seen: dict[str, tuple[int, str]] = {}

    def note(self, dispatch_id: str, frame: bytes, epoch: int) -> None:
        self._seen = {look: kept for look, kept in self._seen.items() if kept[0] > epoch - _QUIET_SECONDS}
        screen = screen_of_answer(frame)
        if screen is not None:
            self._seen[dispatch_id] = (epoch, screen)

    def of(self, dispatch_id: str) -> str | None:
        return self._seen.get(dispatch_id, (0, None))[1]


async def _end_unstarted(jobs, dispatch_id, reason, termination="not_executed") -> None:
    written = await jobs.db.prepare(_END_UNSTARTED).bind(termination, dispatch_id).run()
    if _changed_rows(written) == 1:
        jobs.door._audit("not_executed", reason, await jobs._node_of(dispatch_id), "",
                         head=_AUDIT_HEAD, tail=" attempt=none")


def end_inputs_left_behind(connection) -> None:
    """At start: an input that waited for a helper when the last process ended is not done by anybody."""
    helped = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='queue_helper_jobs'").fetchone()
    if helped is not None:            # a queue that never had a helper's job has no such table
        connection.execute(_END_LEFT_BEHIND, (LOOK,))


async def _last_look(jobs, dispatch_id):
    return await jobs.db.prepare(_LAST_LOOK).bind(dispatch_id, LOOK).first()


async def hand_over_desktop(jobs, row, arguments, link) -> str | None:
    """Give one freshly staged step to the helper. None when that is settled, else why the executor has it."""
    op, dispatch_id = desktop_step(arguments), row["dispatch_id"]
    if op is None:
        return "not_a_desktop_step"
    here = link is not None and jobs.present(link["link_id"], desktop=True)
    pinned = False
    if op in ("click", "scroll", "double_click", "right_click"):
        look = await _last_look(jobs, dispatch_id)
        pinned = look is not None and bool(look["by_helper"])
        if look is not None and not pinned:
            return "looked_on_the_old_path"
        if here and look is None:
            await _end_unstarted(jobs, dispatch_id, "look_first")
            return None
        if pinned and (not here or jobs.screens.of(look["dispatch_id"]) is None):
            # Its coordinates are the helper's own picture's: nobody else may use them.
            await _end_unstarted(jobs, dispatch_id, "look_again" if here else "helper_not_there")
            return None
    if op in ("scroll", "double_click", "right_click") and here and not jobs.present(link["link_id"], desktop=True, desktop_actions=True):
        await _end_unstarted(jobs, dispatch_id, "helper_update_required", "helper_update_required")
        return None
    if not here:
        return "helper_does_not_run_this"
    written = await jobs.db.prepare(_ASSIGN_DESKTOP).bind(_now_iso(), dispatch_id).first()
    if written is None:
        if pinned:
            await _end_unstarted(jobs, dispatch_id, "assignment_refused")
            return None
        return "assignment_refused"
    jobs.door._audit("assigned", "desktop", row["node_ref"], "", head=_AUDIT_HEAD, tail=" attempt=0")
    jobs.waiting.wake(link["link_id"])
    return None


async def sweep_waiting_desktop(jobs) -> None:
    """Steps nobody took whose helper is not there any more: a look goes back, an input ends."""
    for row in await jobs.db.prepare(_WAITING_DESKTOP).all():
        if row["live_link"] and jobs.present(row["link_id"], desktop=True):
            continue
        if row["command_text"] != LOOK:
            await _end_unstarted(jobs, row["dispatch_id"], "desktop_not_offered")
            continue
        written = await jobs.db.prepare(
            "UPDATE queue_helper_jobs SET state='ended' WHERE dispatch_id=? AND link_id=? AND state='assigned'"
        ).bind(row["dispatch_id"], row["link_id"]).run()
        if _changed_rows(written) == 1:
            jobs.door._audit("handed_back", "desktop_not_offered", row["node_ref"], "",
                             head=_AUDIT_HEAD, tail=" attempt=none")


async def desktop_may_take(jobs, *, dispatch_id, link_id) -> bool:
    """Whether the helper that is asking may have this step now: it runs them, and none is going on there."""
    row = await jobs.db.prepare("SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=?").bind(dispatch_id).first()
    parsed = _parse_desktop_op_text(row["command_text"]) if row else None
    needs_actions = parsed is not None and parsed[0] in ("scroll", "double_click", "right_click")
    return (jobs.present(link_id, desktop=True, desktop_actions=needs_actions)
            and await jobs.db.prepare(_BUSY).bind(dispatch_id, _now_iso()).first() is None)


async def desktop_work(jobs, dispatch_id) -> dict[str, Any] | None:
    """What a just claimed step's job carries, its text taken out of the store; None when it cannot be done."""
    row = await jobs.db.prepare(
        "SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=?").bind(dispatch_id).first()
    parsed = _parse_desktop_op_text(row["command_text"])
    if parsed is None:
        return None
    op, argument = parsed
    step: dict[str, Any] = {"v": 1, "op": op}
    work: dict[str, Any] = {"desktop_op": step, "command_text": None}
    if op in ("click", "scroll", "double_click", "right_click"):
        look = await _last_look(jobs, dispatch_id)
        screen = jobs.screens.of(look["dispatch_id"]) if look is not None else None
        if screen is None:
            return None
        if op == "scroll":
            fields = argument.split(",")
            step.update(x=int(fields[0]), y=int(fields[1]), screen=screen,
                        direction=fields[2], steps=int(fields[3]))
        else:
            coordinates = [int(value) for value in argument.split(",")]
            step.update(screen=screen)
            step.update(x=coordinates[0], y=coordinates[1])
    elif op == "keys":
        step["combo"] = argument
    elif op == "type":
        ref = _desktop_text_ref(row["command_text"])
        text = await jobs.desktop_texts.take_desktop_text(ref=ref)
        if text is None or argument != "#" + text_marker(text) + ":" + ref:
            return None
        step.update(chars=len(text), sha256=hashlib.sha256(text.encode("utf-8")).hexdigest())
        work["desktop_text"] = text
    return work


async def end_undoable(jobs, dispatch_id) -> None:
    """A step whose text or picture is not here any more: nobody was given it, and nobody will be."""
    await _end_unstarted(jobs, dispatch_id, "text_or_picture_gone")
