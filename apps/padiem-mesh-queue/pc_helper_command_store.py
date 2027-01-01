"""The server half of a PC helper running commands itself (#9124, step six).

Step six of the helper's direct connection: key (#9480) -> door (#9520) -> job table (#9533) ->
commands. This is the queue's part of the commands and nothing on a PC: which new commands are
handed to the helper, how the helper's own reports keep its claim alive, and how a finished
job's result reaches the one result route there is. Taking, running and reporting on the PC is
the helper's part and comes separately.

* Off unless MESH_QUEUE_PC_HELPER_COMMANDS=on, and only on top of the job table (#9533) and the
  report inbox (#9292). Off, no command is assigned, no report renews anything and the finals
  route does not exist.
* Which commands. A new user-mode write command whose text is the helper's own pipe request
  (``{"shell": powershell|cmd|bash, "command", "cwd", "timeout_seconds", "distro"}``), run in the
  foreground or as a background shell job, for an account link whose helper asked its jobs door
  within one claim lease. A helper that says so is also given the two fixed read-only commands and a
  large input passed by reference (pc_helper_more_commands). The administrator's managed mark is not asked about: it only paces how a
  new helper version is rolled out (owner decision, 2026-12-21). Everything else - a session operation, a SYSTEM command, a PC whose
  helper is not there - stays with the Mesh executor exactly as today.
* Assignment runs inside the savepoint that stages the command, so no executor poll can claim it
  in between, and it is #9533's own conditional INSERT. Any failure leaves the command with the
  executor.
* A command that stays with the executor leaves one line on standard output, ``pc_helper_offer
  result=old_path kind=<what it is> reason=<which condition>``: never a command, an address, a
  path or an id. A refused assignment also has the job table's own audit line.
* Renewal. A report the inbox accepted for the attempt that holds the claim moves that claim on
  by one lease, through the same renew the executor's renew route uses.
* Result. Once the inbox holds a whole final for the attempt that holds the claim, the finals
  route hands it, with that attempt's nonce and the dispatch's node, to the Mesh executor over
  the channel secret, one job per call. The executor submits it through the existing result
  route like any other result: a result still has exactly one way in. A job handed out is not
  handed out again within one lease, so a result the route keeps refusing is asked about once a
  lease, not every round.
* File reads and changes (#9124 files), each only while its own switch is on: see pc_helper_file_jobs.
* Screen steps (#9124 desktop), only while MESH_QUEUE_PC_HELPER_DESKTOP=on: see pc_helper_desktop_jobs.
* Browser steps (#105), only while MESH_QUEUE_PC_HELPER_BROWSER=on as well, on top of the
  commands and the public stop read. A step is handed over only when it is byte for byte one
  the server's browser builder made (``browser_step_op``), so the verified-bundle preamble
  (#9907), the pinned helper hash (#9994) and the broker's own Job ride with it unchanged, and
  only to a helper whose last ask said it runs browser steps and takes the per-job stop read.
  The row keeps its console mode, so a step that comes back is run by the executor exactly as
  today, under its dispatch Job (#9980) and its confirmed stop read before the send (#9994).
"""


from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json

from padiem_ai_core.pc_file_op_wire import op_level, op_roots
from padiem_ai_core.pc_gateway import is_pc_shell_job_operation

from app.claw_pc_browser_command import PC_BROWSER_CLAIMED_OPS, browser_step_op
from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS
from app.history_text import _iso
from pc_helper_desktop_jobs import LOOK, hand_over_desktop
from pc_helper_file_jobs import file_read_job, file_write_job, final_kind
from pc_helper_job_store import attempt_nonce
from pc_helper_more_commands import LEVEL_PLAIN, command_level, is_large_input, is_read_only_request
from pc_helper_report_store import _QUIET_SECONDS, _RECORDED, _STOP_RECORDED, STORED
from pc_helper_sessions import opened_here, session_final, session_job

HELPER_SHELLS = frozenset({"powershell", "cmd", "bash"})
_MATERIAL = frozenset({"shell", "command", "cwd", "timeout_seconds", "distro"})
_STREAMS = ("stdout", "stderr")
#: The Chat host's read of one finished job (service secret, internal store door only).
HELPER_RESULT_METHODS = frozenset({"read_helper_result", "waiting_helper_results", "helper_result_followed"})
#: The sorts of result that host knows how to store. Any other stays with the executor.
HOST_KINDS = frozenset({"command", "read", "document", "session", "desktop"})
#: How many results one ask of that host is handed.
HANDED_AT_ONCE = 16
#: In claim leases: how long a result is left alone after it came in, then after each time it was handed
#: to the host and is still here. One that cannot be stored is tried less and less often, and never dropped.
_LEFT_ALONE = (1, 1, 2, 5, 10, 30)

_LINK = """
    SELECT l.link_id FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE l.user_id=? AND l.mesh_node_id=? AND l.state='active' AND l.paused_at IS NULL
      AND l.device_keys_disabled=0
"""

#: Why there is no such link, for the one line about it only.
_LINK_REFUSAL = """
    SELECT l.paused_at, l.device_keys_disabled FROM pc_device_links AS l
    WHERE l.user_id=? AND l.mesh_node_id=? AND l.state='active'
"""

#: The helper attempt that holds the claim right now, if this dispatch is one.
_CURRENT = """
    SELECT h.nonce_sha256 FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.dispatch_id=? AND h.state='leased' AND d.state='pending'
      AND d.nonce_sha256=h.nonce_sha256
"""

#: Whole finals of the attempt that holds (or last held) the claim.
_ALL_FINALS = """
    SELECT d.dispatch_id, d.node_ref, d.kind, d.command_text, d.root_ref, d.path_relative, d.file_path,
           d.tool_request_ref, COALESCE(d.user_mode,0) AS user_mode,
           COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END) AS read_only,
           d.user_id, d.tool_call_ref, h.attempt, h.link_id, i.final_json, i.last_at, i.last_kind,
           i.stdout_bytes, i.stderr_bytes, """ + _STOP_RECORDED % "d.dispatch_id" + """ AS stop_recorded,
           """ + _RECORDED % "d.dispatch_id" + """ AS recorded
    FROM queue_helper_report_inbox AS i
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=i.dispatch_id
    JOIN queue_helper_jobs AS h ON h.dispatch_id=d.dispatch_id AND h.nonce_sha256=d.nonce_sha256
    WHERE i.final_json IS NOT NULL AND i.refused IS NULL
"""
#: The same, result not recorded yet.
_FINALS = _ALL_FINALS + " AND NOT " + _RECORDED % "d.dispatch_id"
_IN_ORDER = " ORDER BY i.last_at, d.dispatch_id"
_FINALS_IN_ORDER = _FINALS + _IN_ORDER
#: What the Chat host still has to do: store a result, or finish what follows one it stored.
_FOR_HOST = _ALL_FINALS + " AND i.attempt=h.attempt AND (i.last_kind='" + STORED + "' OR NOT " + (
    _RECORDED % "d.dispatch_id") + ")" + _IN_ORDER
#: One of them, for a caller that names whose job it is, on which PC, and which attempt ran it.
_ONE_FINAL = _FINALS + " AND d.dispatch_id=? AND d.user_id=? AND d.node_ref=? AND h.attempt=? AND i.attempt=h.attempt"


def direct_command(arguments, job_operation) -> bool:
    """Whether a staged command is one the helper runs itself (see the module text)."""
    if arguments.get("kind") != "command" or arguments.get("user_mode") is not True:
        return False
    if is_large_input(arguments, job_operation):
        return True
    read_only = arguments.get("read_only") is True
    if job_operation is not None and (read_only or not is_pc_shell_job_operation(job_operation)):
        return False
    try:
        material = json.loads(arguments.get("command_text") or "")
    except (TypeError, ValueError):
        return False
    return (type(material) is dict and set(material) == _MATERIAL
            and material["shell"] in HELPER_SHELLS
            and isinstance(material["command"], str) and bool(material["command"])
            and (not read_only or is_read_only_request(material)))


def browser_job(arguments, job_operation, background) -> bool:
    """Whether a staged command is one browser step exactly as the server built it (#105)."""
    if (background is not False or arguments.get("kind") != "command"
            or arguments.get("user_mode") is True or arguments.get("read_only") is True):
        return False
    op = browser_step_op(arguments.get("tool_request_ref"), arguments.get("command_text"))
    if op is None:
        return False
    return job_operation is None or (op == "browser_act" and job_operation.get("op") == op)


def _kind(arguments, job_operation) -> str:
    """The sort of work a staged command is, in one of this module's own words."""
    reference = arguments.get("tool_request_ref")
    if isinstance(reference, str) and reference.startswith("pc_browser:"):
        op = reference.split(":")[1]
        return op if op in PC_BROWSER_CLAIMED_OPS else "browser"
    if file_read_job(arguments, job_operation) is not None:
        return "file_read"
    if file_write_job(arguments, job_operation) is not None:
        return "file_write"
    if arguments.get("kind") == "command" and arguments.get("user_mode") is True:
        return "user_command"
    return "other"


class PcHelperCommandStore:
    #: #105: browser steps go to the helper too. Set only while the helper browser switch is on.
    browser = False
    #: #9124 files: header-led file reads go to the helper too. Set only while the files switch is on.
    files = False
    #: #9124 files level 3: header-led changes too. Set only while the file writes switch is on.
    file_writes = False
    #: #9124 desktop: screen steps go to the helper too. Set only while the helper desktop switch is on.
    desktop = False
    #: Interactive sessions too (pc_helper_sessions). Set only while the sessions switch is on.
    sessions = False

    def __init__(self, db, history, jobs, reports, *, now=None):
        self.db = db
        self.history = history
        self.jobs = jobs
        self.reports = reports
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._offered: dict[str, int] = {}
        #: When the Chat host first read a result. The executor waits one lease from then, and no longer
        #: however often the host comes back: a result the host cannot store must reach the executor.
        self._host_read: dict[str, int] = {}
        #: When a waiting result was last handed to the Chat host, and how often so far.
        self._handed: dict[str, tuple[int, int]] = {}

    async def offer(self, row, arguments, job_operation, *, background=False) -> bool:
        """Hand one freshly staged command to its PC's helper when it qualifies; else leave it."""
        reason = await self._hand_over(row, arguments, job_operation, background)
        if reason is not None:
            print("pc_helper_offer result=old_path kind=%s reason=%s" % (
                "desktop" if self._screen_step(arguments) else _kind(arguments, job_operation), reason), flush=True)
        return reason is None

    def _screen_step(self, arguments) -> bool:
        return self.desktop and arguments.get("kind") == "desktop"

    async def _hand_over(self, row, arguments, job_operation, background) -> str | None:
        """None once the helper has the command, else the condition that kept it here."""
        if row.get("nonce_sha256") is not None:
            return "already_claimed"
        if self._screen_step(arguments):
            link = await self.db.prepare(_LINK).bind(arguments.get("user_id"), arguments.get("node_ref")).first()
            return await hand_over_desktop(self.jobs, row, arguments, link)
        file_op, change = None, False
        if direct_command(arguments, job_operation):
            browser, assign = False, self.jobs.assign_pc_helper_job
        elif browser_job(arguments, job_operation, background):
            if not self.browser:
                return "browser_switch_off"
            browser, assign = True, self.jobs.assign_browser_job
        elif (file_op := file_read_job(arguments, job_operation)) is not None:
            if not self.files:
                return "files_switch_off"
            browser, assign = False, None
        elif (file_op := file_write_job(arguments, job_operation)) is not None:
            if not self.file_writes:
                return "file_writes_switch_off"
            browser, assign, change = False, None, True
        elif (session := session_job(arguments, job_operation, background)) is not None:
            if not self.sessions:
                return "sessions_switch_off"
            if not await opened_here(self.db, session, arguments):
                return "not_this_accounts_session"
            browser, assign = False, self.jobs.assign_pc_helper_job
        else:
            return "not_a_direct_command"
        owner_and_pc = (arguments.get("user_id"), arguments.get("node_ref"))
        link = await self.db.prepare(_LINK).bind(*owner_and_pc).first()
        if link is None:
            return await self._link_refusal(owner_and_pc)
        if not self.jobs.present(link["link_id"]):
            return "helper_not_asking"
        if not self.jobs.present(
                link["link_id"], browser=browser, files=op_level(file_op) if file_op else 0,
                commands=command_level(arguments) if arguments.get("user_mode") is True else LEVEL_PLAIN):
            return "helper_does_not_run_this"
        if file_op is not None:
            answer = await self.jobs.assign_file_job(
                dispatch_id=row["dispatch_id"], roots=op_roots(file_op), write=change)
        else:
            answer = await assign(dispatch_id=row["dispatch_id"])
        if answer.get("outcome") != "assigned":
            return "assignment_refused"
        self.jobs.waiting.wake(link["link_id"])
        return None

    async def _link_refusal(self, owner_and_pc) -> str:
        link = await self.db.prepare(_LINK_REFUSAL).bind(*owner_and_pc).first()
        if link is None:
            return "no_active_link"
        if link["paused_at"] is not None:
            return "link_paused"
        return "keys_disabled" if link["device_keys_disabled"] else "no_device_key"

    async def renew(self, dispatch_id) -> str | None:
        """Move the current helper attempt's claim on by one lease; None when there is none."""
        current = await self.db.prepare(_CURRENT).bind(dispatch_id).first()
        if current is None:
            return None
        until = await self.history.renew_oracle_mesh_claim(
            dispatch_id=dispatch_id, nonce_sha256=current["nonce_sha256"])
        if until is None:
            return None
        await self.db.prepare(
            "UPDATE queue_helper_jobs SET lease_until=? "
            "WHERE dispatch_id=? AND state='leased' AND nonce_sha256=?"
        ).bind(until, dispatch_id, current["nonce_sha256"]).run()
        return until

    async def _stream(self, dispatch_id, stream, size):
        pieces, offset = [], 0
        while offset < size:
            block = await self.reports.read_helper_output(
                dispatch_id=dispatch_id, stream=stream, offset=offset)
            if not block:
                return None
            pieces.append(block)
            offset += len(block)
        data = b"".join(pieces)
        return data if len(data) == size else None

    def _final_job(self, row) -> dict | None:
        """What a finished job says about itself; None for a stop that is already stored."""
        final = json.loads(row["final_json"])
        if row["stop_recorded"] and final["status"] == "cancelled":
            return None
        return {"nonce": attempt_nonce(row["dispatch_id"], row["attempt"], row["link_id"]),
                "status": final["status"], "exit_code": final["exit_code"],
                 **{stream + "_sha256": final[stream + "_sha256"] for stream in _STREAMS},
                 "tool_request_ref": row["tool_request_ref"],
                # Only a file the helper fetched says so: its bytes are then shaped as that file.
                # A session's answer says so too: whoever stores it checks it first, by the one check there is.
                # A screen step's answer is one frame, opened by whoever stores it.
                **({"kind": "desktop"} if row["kind"] == "desktop" else final_kind(row)), **session_final(row)}

    async def _note_look(self, row, epoch) -> None:
        """Keep what a finished look says about the screens, for the click that is made on its picture."""
        if row["kind"] == "desktop" and row["command_text"] == LOOK:
            answer = await self._stream(row["dispatch_id"], "stdout", row["stdout_bytes"])
            self.jobs.screens.note(row["dispatch_id"], answer or b"", epoch)

    async def result_of(self, dispatch_id) -> dict | None:
        """The names ``read_helper_result`` asks for, of the helper attempt that holds the job.

        ``tool_call_ref`` is for a host that hears the result is stored already: with it the host can see
        whether what follows a stored result is still to be done.
        """
        row = await self.db.prepare(
            "SELECT d.user_id, d.node_ref, d.tool_call_ref, h.attempt FROM oracle_mesh_dispatch AS d "
            "JOIN queue_helper_jobs AS h ON h.dispatch_id=d.dispatch_id AND h.nonce_sha256=d.nonce_sha256 "
            "WHERE d.dispatch_id=?").bind(dispatch_id).first()
        return None if row is None else dict(row)

    async def read_helper_result(self, *, dispatch_id, user_id, node_ref, attempt, stream=None, offset=0):
        """One finished job, not stored yet, for the host that will store it; None for anything else.

        Without ``stream``: how it ended, the claim's nonce, and each stream's length and digest, once both
        files are whole. With it: the bytes from ``offset`` on, a block at a time. The owner, the PC and the
        attempt must all be this job's own, and its sort one of ``HOST_KINDS``. The reader checks the digests
        over what it put together, and may name itself when it finishes the job (``stored_by``).
        """
        if (not all(isinstance(value, str) and value for value in (dispatch_id, user_id, node_ref))
                or type(attempt) is not int or type(offset) is not int or offset < 0
                or stream not in (None, *_STREAMS)):
            return None
        row = await self.db.prepare(_ONE_FINAL).bind(dispatch_id, user_id, node_ref, attempt).first()
        job = None if row is None else self._final_job(row)
        if job is None or (job := {"kind": row["kind"], **job})["kind"] not in HOST_KINDS:
            return None
        if stream is None:
            sizes = {name: row[name + "_bytes"] for name in _STREAMS}
            if not await self.reports.holds_whole(dispatch_id, sizes, json.loads(row["final_json"])):
                return None
            # The executor leaves it alone for one lease; after that it may bring it, and either is one result.
            epoch = int(self._now().timestamp())
            self._host_read.setdefault(dispatch_id, epoch)
            await self._note_look(row, epoch)
            return {**job, **{name + "_bytes": size for name, size in sizes.items()},
                    "names_storer": True, "asks_follow": True}
        block = await self.reports.read_helper_output(dispatch_id=dispatch_id, stream=stream, offset=offset)
        if block is None:
            return None
        return {"offset": offset, "size": row[stream + "_bytes"], "data": base64.b64encode(block).decode("ascii")}

    async def waiting_helper_results(self) -> dict:
        """The finished jobs the Chat host still has something to do for, oldest first, a few at a time.

        Each is handed to one asker and then left alone for a while (``_LEFT_ALONE``), so several host
        processes share the work and one that cannot be stored never stands in front of the others. With
        nothing to hand out now, ``again_in`` says in how many seconds there will be; None when nothing waits.
        """
        now = int(self._now().timestamp())
        rows = await self.db.prepare(_FOR_HOST).all()
        waiting = {row["dispatch_id"] for row in rows}
        self._handed = {job: told for job, told in self._handed.items() if job in waiting}
        results, soonest = [], None
        for row in rows:
            dispatch_id = row["dispatch_id"]
            job = self._final_job(row)
            stored = bool(row["recorded"]) or job is None
            if stored and row["last_kind"] != STORED:
                continue
            if not stored and {"kind": row["kind"], **job}["kind"] not in HOST_KINDS:
                continue
            came = int(datetime.fromisoformat(row["last_at"].replace("Z", "+00:00")).timestamp())
            at, tries = self._handed.get(dispatch_id, (came, 0))
            ready = at + ORACLE_MESH_CLAIM_LEASE_SECONDS * _LEFT_ALONE[tries]
            if ready > now or len(results) == HANDED_AT_ONCE:
                soonest = ready if soonest is None or ready < soonest else soonest
                continue
            self._handed[dispatch_id] = (now, tries + 1 if tries + 1 < len(_LEFT_ALONE) else tries)  # tier-limit-keep: 3 받는 쪽 한계 - 간격 표의 마지막 칸에 머문다. 횟수에는 끝이 없다
            results.append({"dispatch_id": dispatch_id, "stored": stored, "tries": tries, **{
                name: row[name] for name in ("user_id", "node_ref", "attempt", "tool_call_ref")}})
        return {"results": results, "again_in": None if soonest is None else soonest - now if soonest > now else 1}

    async def helper_result_followed(self, *, dispatch_id, user_id, node_ref, attempt) -> bool:
        """The Chat host stored this job's result and did what follows it: nothing of it is needed here."""
        row = await self.db.prepare(
            _ALL_FINALS + " AND i.last_kind='" + STORED + "' AND d.dispatch_id=? AND d.user_id=? "
            "AND d.node_ref=? AND h.attempt=? AND i.attempt=h.attempt"
        ).bind(dispatch_id, user_id, node_ref, attempt).first()
        if row is None or not (row["recorded"] or self._final_job(row) is None):
            return False
        await self.reports.forget([dispatch_id])
        return True

    async def next_final(self):
        """The oldest whole final not handed out within one lease, or None.

        One that has waited for more than a day is left to the Chat host, as it was once dropped by then.
        """
        epoch = int(self._now().timestamp())
        a_day_ago = _iso(self._now() - timedelta(seconds=_QUIET_SECONDS))
        self._offered = {job: at for job, at in self._offered.items()
                         if at > epoch - ORACLE_MESH_CLAIM_LEASE_SECONDS}
        rows = await self.db.prepare(_FINALS_IN_ORDER).all()
        waiting = {row["dispatch_id"] for row in rows}
        self._host_read = {job: at for job, at in self._host_read.items() if job in waiting}
        for row in rows:
            dispatch_id = row["dispatch_id"]
            if (dispatch_id in self._offered or row["last_at"] < a_day_ago
                    or self._host_read.get(dispatch_id, 0) > epoch - ORACLE_MESH_CLAIM_LEASE_SECONDS):
                continue
            job = self._final_job(row)
            if job is None:
                continue
            job.update(dispatch_id=dispatch_id, node_ref=row["node_ref"])
            for stream in _STREAMS:
                data = await self._stream(dispatch_id, stream, row[stream + "_bytes"])
                if data is None or hashlib.sha256(data).hexdigest() != job[stream + "_sha256"]:
                    break
                job[stream + "_b64"] = base64.b64encode(data).decode("ascii")
            else:
                self._offered[dispatch_id] = epoch
                await self._note_look(row, epoch)
                return job
        return None
