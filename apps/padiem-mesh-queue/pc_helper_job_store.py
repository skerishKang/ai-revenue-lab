"""The jobs one PC helper may take (#9124, step five): the table and the way out of it.

Step five of the helper's direct connection: key (#9480) -> door (#9520) -> job table -> commands.
This is the table and the take. The helper does not run anything here (step six).

What a job is stays where it already is. ``oracle_mesh_dispatch`` holds the claim: the lease
(``claimed_until``), the attempt identity (``nonce_sha256``, rolled on every claim, the replaced
attempt kept by the existing trigger) and the result rules of #9122 and #9146. A second table
for the same facts would be a second authority, so ``queue_helper_jobs`` holds only what the
dispatch row cannot say: which PC link may take the job, and how many times it did.

    assigned  waiting for its link to take it. The executor's poll and claim skip it.
    leased    taken; the claim is live. Skipped by the executor while the lease lasts.
    ended     not takeable any more (finished, stopped, taken over, or its link is gone).

* Assignment is one conditional INSERT: only a user-mode command nobody ever claimed, whose
  account has a live link with a device key for exactly that PC. A claimed job is never
  assigned, and an assigned job is never claimed by the executor (while the jobs switch is
  on), so one job has one owner at a time. Nothing in this change calls assignment; the
  caller is step six.
* A take is the executor's own claim gate (``claim_for_helper_link``): one conditional UPDATE
  decides per round, the per-PC console line is respected, and the lease is the shared 60
  seconds. A lost response is not repaired by a second run: a write whose lease ran out ends
  as ``no_reply`` (#7562), exactly as for the executor.
* After a lease runs out a read is offered again (to the helper or, once the lease is past, the
  executor); a write is settled, never run twice. A late result of the replaced attempt lands
  in that attempt's own history, not on the current one.
* The attempt's nonce is derived from the job, the attempt number and the link. It is not a
  secret and not an authority: who may act on an attempt is decided by the device key and
  this table. It lets step six name any attempt, old or current, without storing more.

* #105: a browser step is a console-mode command the helper may also run (step six's browser
  switch). It is assigned by its own conditional INSERT (``assign_browser_job``, not an RPC
  name), only to a link whose last ask within one lease said its helper runs browser steps
  and takes the per-job stop read; any other ask, or no ask for a lease, hands a step that is
  still waiting back to the executor untouched. A taken step keeps the PC's console line, so
  browser steps on one PC still run one at a time, as they do on the console.

* #9124 files: a header-led file read (padiem_ai_core.pc_file_op_wire; see pc_helper_file_jobs) is a
  read-only console-mode command the helper may also read for itself. It is assigned by its own
  conditional INSERT (``assign_file_job``, not an RPC name), only to a link whose last ask within one
  lease said its helper runs file reads; any other ask, or no ask for a lease, hands a read that is
  still waiting back to the executor untouched. A taken read carries ``file_op`` and, being read-only,
  never holds the PC's console line. The ask also says which level of reads the helper runs
  (``files_level``, 1 when it says none); a read above it is neither assigned nor taken. Levels 3 and 4
  add the changes, under a switch of their own; a change is a write row, so it is taken once and keeps
  the console line.

* #9124 desktop: a screen step (``kind='desktop'``) is assigned by its own conditional INSERT, only to a
  link whose last ask said its helper runs them; see pc_helper_desktop_jobs. An input that was assigned
  never goes back to the executor, and one that was taken is never offered again.

* A user command with a large input and a fixed read-only command (pc_helper_more_commands) go only to a
  helper that says it runs them (``commands_level`` 2).

* A helper that says it saves trips is told with its job whether the job was stopped (pc_helper_one_trip).

* A helper that says it waits (``wait``) and finds no job is held until one is assigned to
  its PC, see pc_helper_waiting. The signature, the time, the nonce and the budget were checked when
  it asked, and its key and link are looked at once more before a held request is given a job.

Audit lines (standard output, like the door): ``pc_helper_job action=<take|assign> result=...``
with the internal reason, the PC's last six characters, a short source digest and the attempt
number. Never a key, a signature, a nonce, a token or a command body.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json

from app.claw_pc_browser_command import browser_step_op
from app.history import _changed_rows, _now_iso
from app.history_constants import ORACLE_MESH_CLAIM_LEASE_SECONDS, ORACLE_MESH_FAIR_ORDER_SQL
from app.mcp_device_selection import device_id6
from app.held_request import STOP_LOOK
from app.stop_notice import server_stopping
from pc_helper_door_store import Knock
from pc_helper_sessions import INPUT_ORDER_SQL
from pc_helper_waiting import HOLD_SECONDS, WaitingHelpers, fresh_seconds
from padiem_ai_core.pc_file_op_wire import files_level_under
from pc_helper_job_data import job_data
from pc_helper_desktop_jobs import (
    SeenScreens, desktop_may_take, desktop_work, end_undoable, sweep_waiting_desktop,
)
from pc_helper_file_jobs import assign_file_job, file_work_of_row, helper_may_take, sweep_waiting_files
from pc_helper_more_commands import LEVEL_MORE, LEVEL_PLAIN, command_level, command_work_of_row, sweep_waiting_commands
from pc_helper_one_trip import one_trip_word

HELPER_JOB_METHODS = frozenset({"assign_pc_helper_job", "take_pc_helper_job", "read_pc_helper_job_data"})
TAKES_PER_WINDOW = 60  # tier-limit-keep: 1 a PC's own jobs-door budget; a helper that asks faster is told to wait
TAKE_CANDIDATES = 8  # tier-limit-keep: 4 how many waiting jobs one take looks at before it answers "none"
ATTEMPT_DOMAIN = "padiem-helper-attempt:v1"


def attempt_nonce(dispatch_id: str, attempt: int, link_id: str) -> str:
    """The claim nonce of one helper attempt, in the shape the executor's nonce has."""
    return hashlib.sha256(
        "\n".join((ATTEMPT_DOMAIN, dispatch_id, str(attempt), link_id)).encode("utf-8")
    ).hexdigest()


def attempt_nonce_sha256(dispatch_id: str, attempt: int, link_id: str) -> str:
    return hashlib.sha256(attempt_nonce(dispatch_id, attempt, link_id).encode("utf-8")).hexdigest()


def _epoch(instant: str) -> int:
    return int(datetime.fromisoformat(instant.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp())


_ASSIGN = """
    INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, attempt, assigned_at)
    SELECT d.dispatch_id, l.link_id, l.mesh_node_id, 'assigned', 0, ?
    FROM oracle_mesh_dispatch AS d
    JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
    JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE d.dispatch_id=? AND d.state='pending' AND d.nonce_sha256 IS NULL
      AND d.kind='command' AND COALESCE(d.user_mode,0)=1
      AND COALESCE(d.termination,'')<>'cancelled'
      AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
    LIMIT 1
    ON CONFLICT(dispatch_id) DO NOTHING RETURNING link_id
"""

#: #105: one browser step. The same INSERT for a console-mode, foreground, one-attempt command
#: whose reference is a browser step's; the command store checked the bytes before it asks.
_ASSIGN_BROWSER = """
    INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, attempt, assigned_at)
    SELECT d.dispatch_id, l.link_id, l.mesh_node_id, 'assigned', 0, ?
    FROM oracle_mesh_dispatch AS d
    JOIN pc_device_links AS l ON l.user_id=d.user_id AND l.mesh_node_id=d.node_ref
    JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE d.dispatch_id=? AND d.state='pending' AND d.nonce_sha256 IS NULL
      AND d.kind='command' AND COALESCE(d.user_mode,0)=0 AND COALESCE(d.read_only,0)=0
      AND substr(d.tool_request_ref, 1, 11)='pc_browser:'
      AND NOT EXISTS (SELECT 1 FROM queue_background_dispatch AS b
                      WHERE b.dispatch_id=d.dispatch_id AND b.background=1)
      AND COALESCE(d.termination,'')<>'cancelled'
      AND l.state='active' AND l.paused_at IS NULL AND l.device_keys_disabled=0
    LIMIT 1
    ON CONFLICT(dispatch_id) DO NOTHING RETURNING link_id
"""

#: Browser steps still waiting for a helper, told from a waiting file change by their reference.
_WAITING_BROWSER = """
    SELECT h.dispatch_id, h.link_id, d.node_ref FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=h.dispatch_id
    WHERE h.state='assigned' AND COALESCE(d.user_mode,0)=0
      AND COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END)=0
      AND substr(d.tool_request_ref, 1, 11)='pc_browser:'
"""

_LIVE_LINK = """
    EXISTS (SELECT 1 FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id
            WHERE l.link_id=queue_helper_jobs.link_id AND l.state='active'
              AND l.paused_at IS NULL AND l.device_keys_disabled=0)
"""

#: What a held request is checked against once more: its link is live and its key is still the one.
_STILL_ITS_KEY = """
    SELECT 1 FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id
    WHERE l.link_id=? AND k.current_sha256=? AND l.state='active'
      AND l.paused_at IS NULL AND l.device_keys_disabled=0
"""

#: The links with a job waiting on the PC whose dispatch just ended: its console line may be free.
_WAITING_ON_SAME_PC = """
    SELECT DISTINCT h.link_id FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS ended ON ended.node_ref=h.mesh_node_id
    WHERE ended.dispatch_id=? AND h.state='assigned'
"""

_SWEEP = f"""
    UPDATE queue_helper_jobs SET state='ended'
    WHERE state IN ('assigned', 'leased') AND (
        NOT EXISTS (SELECT 1 FROM oracle_mesh_dispatch AS d
                    WHERE d.dispatch_id=queue_helper_jobs.dispatch_id AND d.state='pending')
        OR (state='assigned' AND EXISTS (
            SELECT 1 FROM oracle_mesh_dispatch AS d
            WHERE d.dispatch_id=queue_helper_jobs.dispatch_id AND d.nonce_sha256 IS NOT NULL))
        OR (state='leased' AND NOT EXISTS (
            SELECT 1 FROM oracle_mesh_dispatch AS d
            WHERE d.dispatch_id=queue_helper_jobs.dispatch_id
              AND d.nonce_sha256=queue_helper_jobs.nonce_sha256))
        OR (state='assigned' AND NOT {_LIVE_LINK})
    )
"""

_CANDIDATES = f"""
    SELECT h.dispatch_id, h.attempt, candidate.kind, COALESCE(candidate.user_mode,0) AS user_mode, candidate.read_only,
           CASE WHEN candidate.user_mode=1 THEN candidate.command_text END AS command_text
    FROM queue_helper_jobs AS h
    JOIN oracle_mesh_dispatch AS candidate ON candidate.dispatch_id=h.dispatch_id
    WHERE h.link_id=? AND h.state IN ('assigned', 'leased') AND candidate.state='pending'
      AND {INPUT_ORDER_SQL}
    ORDER BY {ORACLE_MESH_FAIR_ORDER_SQL} LIMIT ?
"""

_JOB = """
    SELECT d.dispatch_id, d.kind, d.command_text, d.expires_at, d.tool_request_ref,
           d.root_ref, d.path_relative, d.file_path,
           COALESCE(d.user_mode,0) AS user_mode,
           COALESCE(d.read_only, CASE WHEN d.kind='read' THEN 1 ELSE 0 END) AS read_only,
           b.job_operation_json
    FROM oracle_mesh_dispatch AS d
    LEFT JOIN queue_background_dispatch AS b ON b.dispatch_id=d.dispatch_id
    WHERE d.dispatch_id=?
"""


class PcHelperJobStore:
    def __init__(self, db, history, door):
        self.db = db
        self.history = history
        self.door = door
        #: When each link's helper last asked this door, verified and within budget (step six).
        self._asked: dict[str, int] = {}
        #: #105: the links whose last ask said their helper runs browser steps.
        self._browser: set[str] = set()
        #: #9124 files: the links whose last ask said their helper runs file reads, and which level.
        self._files: dict[str, int] = {}
        #: The links whose last ask said their helper runs more than plain commands, and which level.
        self._commands: dict[str, int] = {}
        #: #9124 files: set only while the helper files switch is on (and the stop read with it).
        self.file_jobs = False
        #: #9124 files level 3: the same for the changes, under their own switch.
        self.file_writes = False
        #: Interactive sessions: set only while the sessions switch is on (and the stop read with it).
        self.sessions = False
        #: ... and the texts of the inputs being handed over (pc_helper_sessions).
        self.session_texts = None
        #: #105: set only while the helper browser switch is on (and the stop read with it).
        self.browser_jobs = False
        #: #9124 desktop: set only while the helper desktop switch is on (and the stop read with it).
        self.desktop_jobs = False
        #: The links whose last ask said their helper runs screen steps, what the looks they answered
        #: saw, and the one-shot store of typed texts.
        self._desktop: set[str] = set()
        self._desktop_actions: set[str] = set()
        self.screens = SeenScreens()
        self.desktop_texts = None
        #: The stop state goes along with a job. Set only while the one-trip switch is on (and the stop read with it).
        self.one_trip = False
        #: Step six: a job the helper runs itself never holds the PC's console, so its take marks
        #: the console released and another command for the same PC may run beside it, and it does
        #: not wait for a command the executor has on that console. Set only while the helper
        #: commands switch is on; off, the one-command-per-console rule stands.
        self.release_console = False
        #: The helpers held at this door until a job is assigned to their PC.
        self.waiting = WaitingHelpers()
        self.cancel_fields = None

    def present(self, link_id, *, browser=False, files=0, desktop=False,
                desktop_actions=False, commands=LEVEL_PLAIN) -> bool:
        """Whether this link's helper asked its jobs door within one claim lease (and, for a browser
        step, a screen step, a file read of level ``files`` or a command of level ``commands``, said
        at that ask that it runs them)."""
        asked = self._asked.get(link_id)
        epoch = int(self.door._now().timestamp())
        return (asked is not None and asked > epoch - ORACLE_MESH_CLAIM_LEASE_SECONDS
                and (not browser or link_id in self._browser)
                and (not desktop or link_id in self._desktop)
                and (not desktop_actions or link_id in self._desktop_actions)
                and self._files.get(link_id, 0) >= files
                and self._commands.get(link_id, LEVEL_PLAIN) >= commands)

    def _note_asked(self, link_id, epoch, *, browser=False, files=0, desktop=False,
                    desktop_actions=False, commands=LEVEL_PLAIN) -> None:
        self._asked = {link: at for link, at in self._asked.items()
                       if at > epoch - ORACLE_MESH_CLAIM_LEASE_SECONDS}
        self._asked[link_id] = epoch
        self._browser = {link for link in self._browser if link in self._asked and link != link_id}
        if browser:
            self._browser.add(link_id)
        self._desktop = {link for link in self._desktop if link in self._asked and link != link_id}
        if desktop:
            self._desktop.add(link_id)
        self._desktop_actions = {link for link in self._desktop_actions if link in self._asked and link != link_id}
        if desktop_actions:
            self._desktop_actions.add(link_id)
        self._files = {link: level for link, level in self._files.items()
                       if link in self._asked and link != link_id}
        if files:
            self._files[link_id] = int(files)
        self._commands = {link: level for link, level in self._commands.items()
                          if link in self._asked and link != link_id}
        if commands > LEVEL_PLAIN:
            self._commands[link_id] = commands

    async def sweep(self) -> None:
        """End the rows nobody can take any more; a row that was waiting for a gone link goes back."""
        # #9124 desktop: first, because an input whose helper is gone ends here and does not go back.
        await sweep_waiting_desktop(self)
        await self.db.prepare(_SWEEP).run()
        # #105: a waiting browser step goes back to the executor, untouched, as soon as its
        # link's helper has not said within one lease that it runs browser steps.
        for row in await self.db.prepare(_WAITING_BROWSER).all():
            if self.present(row["link_id"], browser=True):
                continue
            written = await self.db.prepare(
                "UPDATE queue_helper_jobs SET state='ended' "
                "WHERE dispatch_id=? AND link_id=? AND state='assigned'"
            ).bind(row["dispatch_id"], row["link_id"]).run()
            if _changed_rows(written) == 1:
                self.door._audit("handed_back", "browser_not_offered", row["node_ref"], "",
                                 head="pc_helper_job action=assign", tail=" attempt=none")
        # #9124 files: the same for a file read the helper no longer says it runs.
        await sweep_waiting_files(self)
        await sweep_waiting_commands(self)
        if self.session_texts is not None:
            await self.session_texts.sweep(self.db)

    async def assign_pc_helper_job(self, *, dispatch_id):
        """Give one never-claimed user-mode command to the helper path (internal RPC, step six calls it)."""
        if not isinstance(dispatch_id, str) or not dispatch_id:
            return {"outcome": "unknown"}
        written = await self.db.prepare(_ASSIGN).bind(_now_iso(), dispatch_id).first()
        if written is not None:
            self.door._audit("assigned", "ok", await self._node_of(dispatch_id), "",
                             head="pc_helper_job action=assign", tail=" attempt=0")
            return {"outcome": "assigned"}
        reason = await self._assign_refusal(dispatch_id)
        self.door._audit("refused", reason, await self._node_of(dispatch_id), "",
                         head="pc_helper_job action=assign", tail=" attempt=none")
        return {"outcome": "unknown"}

    async def assign_browser_job(self, *, dispatch_id):
        """Give one never-claimed browser step to the helper path (#105; not an RPC name)."""
        if not isinstance(dispatch_id, str) or not dispatch_id:
            return {"outcome": "unknown"}
        written = await self.db.prepare(_ASSIGN_BROWSER).bind(_now_iso(), dispatch_id).first()
        node = await self._node_of(dispatch_id)
        if written is not None:
            self.door._audit("assigned", "browser", node, "",
                             head="pc_helper_job action=assign", tail=" attempt=0")
            return {"outcome": "assigned"}
        self.door._audit("refused", "browser_refused", node, "",
                         head="pc_helper_job action=assign", tail=" attempt=none")
        return {"outcome": "unknown"}

    async def assign_file_job(self, *, dispatch_id, roots, write=False):
        """Give one never-claimed file read or change to the helper path (#9124 files; not an RPC name)."""
        return await assign_file_job(self, dispatch_id=dispatch_id, roots=roots, write=write)

    def _files_said(self, level) -> int:
        """The level of file work an ask counts for under this queue's own two switches."""
        return files_level_under(level, reads=self.file_jobs, writes=self.file_writes)

    async def _node_of(self, dispatch_id):
        row = await self.db.prepare(
            "SELECT node_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?").bind(dispatch_id).first()
        return row["node_ref"] if row is not None else None

    async def _assign_refusal(self, dispatch_id):
        """Which condition refused, for the audit line only."""
        row = await self.db.prepare(
            "SELECT d.state, d.nonce_sha256, d.kind, COALESCE(d.user_mode,0) AS user_mode, "
            "COALESCE(d.termination,'') AS termination, "
            "(SELECT 1 FROM queue_helper_jobs AS h WHERE h.dispatch_id=d.dispatch_id) AS assigned, "
            "(SELECT 1 FROM pc_device_links AS l JOIN pc_device_keys AS k ON k.link_id=l.link_id "
            " WHERE l.user_id=d.user_id AND l.mesh_node_id=d.node_ref AND l.state='active' "
            " AND l.paused_at IS NULL AND l.device_keys_disabled=0) AS live_link "
            "FROM oracle_mesh_dispatch AS d WHERE d.dispatch_id=?"
        ).bind(dispatch_id).first()
        if row is None:
            return "unknown_job"
        if row["assigned"]:
            return "already_assigned"
        if row["state"] != "pending" or row["termination"] == "cancelled":
            return "not_pending"
        if row["nonce_sha256"] is not None:
            return "already_claimed"
        if row["kind"] != "command" or not row["user_mode"]:
            return "not_a_user_mode_command"
        return "no_live_link" if not row["live_link"] else "refused"

    async def take_pc_helper_job(self, *, node, body_sha256, device_proof, cancel_opt_in=False,
                                 browser_opt_in=False, files_opt_in=False, files_level=1,
                                 desktop_opt_in=False, desktop_actions_opt_in=False,
                                 commands_level=LEVEL_PLAIN, wait=0, one_trip=False):
        """The jobs door's call: a signed request names the PC; the queue answers with its job or none."""
        if type(wait) is not int or wait < 0 or (type(cancel_opt_in) is not bool or type(browser_opt_in) is not bool
                or type(desktop_opt_in) is not bool or type(desktop_actions_opt_in) is not bool
                or type(one_trip) is not bool
                or type(files_opt_in) is not bool or type(files_level) is not int or files_level < 1
                or type(commands_level) is not int or commands_level < LEVEL_PLAIN):
            return {"outcome": "unknown"}
        # #105: a helper runs browser steps only with the confirmed stop read before the send.
        browser = (self.browser_jobs and browser_opt_in and cancel_opt_in
                   and self.cancel_fields is not None)
        # #9124 files: a helper reads files itself only with the stop read, like a browser step.
        files = self._files_said(files_level) if (
            files_opt_in and cancel_opt_in and self.cancel_fields is not None) else 0
        # #9124 desktop: the same for screen steps.
        desktop = (self.desktop_jobs and desktop_opt_in and cancel_opt_in
                   and self.cancel_fields is not None)
        desktop_actions = desktop and desktop_actions_opt_in
        commands = commands_level if cancel_opt_in and self.cancel_fields is not None else LEVEL_PLAIN
        if not self.sessions:
            commands = min(commands, LEVEL_MORE)
        one_trip = self.one_trip and one_trip and cancel_opt_in and self.cancel_fields is not None
        held, knock = None, Knock()

        async def taken(link_id, job, epoch):
            # An ask that leaves with a job is not one of the asks the budget is there to hold back.
            self.door.uncount("take", link_id, knock)
            if cancel_opt_in and self.cancel_fields is not None:
                job.update(self.cancel_fields(job["dispatch_id"]))
            if one_trip:
                job["one_trip"] = await one_trip_word(self.history, job["dispatch_id"])
            return {"outcome": "taken", "job": job, "server_time": epoch}

        async def take(link_id, epoch):
            nonlocal held
            self._note_asked(link_id, epoch, browser=browser, files=files, desktop=desktop,
                             desktop_actions=desktop_actions, commands=commands)
            if wait:
                # Before the first look, so an assignment right after it is not missed.
                held = (link_id, self.waiting.enter(link_id))
            job = await self._take(link_id)
            if job is None:
                reply = {"outcome": "empty", "server_time": epoch}
                return reply, "empty", "none_waiting", " attempt=none"
            return await taken(link_id, job, epoch), "taken", "leased", " attempt=%d" % job["attempt"]

        try:
            reply = await self.door.guarded(
                kind="take", head="pc_helper_job action=take",
                authorize=self.door.device_keys.authorize_take, per_window=TAKES_PER_WINDOW,
                node=node, body_sha256=body_sha256, device_proof=device_proof, work=take,
                knock=knock)
            if held is None or reply["outcome"] != "empty":
                return reply
            job = await self._held(*held, node, device_proof["public"], min(wait, HOLD_SECONDS))
            if type(job) is not dict:
                if held[1].job_there:
                    self.door.send_back("take", held[0], knock)
                return ({"outcome": "unknown"} if job is None else
                        {**reply, "server_time": self._epoch_now(), **({"ask_again": True} if job else {})})
            self.door._audit("taken", "leased_waiting", node, device_proof["source_sha256"],
                             head="pc_helper_job action=take", tail=" attempt=%d" % job["attempt"])
            return await taken(held[0], job, self._epoch_now())
        finally:
            if held is not None:
                self.waiting.leave(*held)

    async def read_pc_helper_job_data(self, **asked):
        """The next bytes of a large write this helper holds (pc_helper_job_data)."""
        return await job_data(self, per_window=TAKES_PER_WINDOW, **asked)

    def _epoch_now(self) -> int:
        return int(self.door._now().timestamp())

    async def _held(self, link_id, waiting, node, public, seconds):
        """Wait for a job. The job; True: ask again now; False: ask later; None: not this key's any more."""
        clock = asyncio.get_running_loop().time
        asked = clock()
        while (left := asked + seconds - clock()) > 0:
            # Between looks at a flag in memory: was this server told to stop?
            woken = not server_stopping() and await waiting.wake_within(min(left, STOP_LOOK))
            if waiting.replaced or server_stopping():
                return False
            if waiting.ask_now:
                return True
            if not woken or await self.db.prepare(
                    "SELECT 1 FROM queue_helper_jobs WHERE link_id=? AND state='assigned'"
            ).bind(link_id).first() is None:
                continue
            fingerprint = hashlib.sha256(bytes.fromhex(public)).hexdigest()
            if await self.db.prepare(_STILL_ITS_KEY).bind(link_id, fingerprint).first() is None:
                return None
            if clock() - asked > fresh_seconds(TAKES_PER_WINDOW):
                waiting.job_there = True
                return True
            job = await self._take(link_id)
            if job is not None:
                return job
        return True

    async def wake_same_pc(self, dispatch_id) -> None:
        """A dispatch ended: a helper waiting for the same PC's console line may take its job now."""
        if not len(self.waiting):
            return
        for row in await self.db.prepare(_WAITING_ON_SAME_PC).bind(dispatch_id).all():
            self.waiting.wake(row["link_id"])

    async def _take(self, link_id):
        # The rules an executor's poll applies first: a write whose lease ran out is settled,
        # never offered again; then the rows nobody can take are ended.
        await self.history.settle_unredeliverable_oracle_mesh_claims()
        await self.sweep()
        waiting = await self.db.prepare(_CANDIDATES).bind(link_id, _now_iso(), TAKE_CANDIDATES).all()
        connection = self.db.connection
        for row in waiting:
            dispatch_id, attempt = row["dispatch_id"], row["attempt"] + 1
            if row["user_mode"] == 1 and not self.present(link_id, commands=command_level(row)):
                continue
            screen_step, work = row["kind"] == "desktop", {}
            if not await (desktop_may_take if screen_step else helper_may_take)(
                    self, dispatch_id=dispatch_id, link_id=link_id):
                continue
            digest = attempt_nonce_sha256(dispatch_id, attempt, link_id)
            # #105: a browser step keeps the console line, one step per PC at a time.
            no_console = self.release_console and row["user_mode"] == 1
            # The claim and the row change together or not at all.
            connection.execute("SAVEPOINT queue_helper_take")
            try:
                lease = await self.history.claim_for_helper_link(
                    dispatch_id=dispatch_id, nonce_sha256=digest, link_id=link_id,
                    beside_console=no_console)
                kept = lease is not None
                if kept:
                    written = await self.db.prepare(
                        "UPDATE queue_helper_jobs SET state='leased', attempt=?, nonce_sha256=?, "
                        "lease_until=?, taken_at=? WHERE dispatch_id=? AND link_id=? AND attempt=? "
                        "AND state IN ('assigned', 'leased')"
                    ).bind(attempt, digest, lease, _now_iso(), dispatch_id, link_id,
                           row["attempt"]).run()
                    kept = _changed_rows(written) == 1
                if kept and screen_step:
                    # Only for the one who has the claim: a typed text is there to be taken once.
                    work = await desktop_work(self, dispatch_id)
                    kept = work is not None
                if kept and no_console:
                    await self.db.prepare(
                        "UPDATE queue_background_dispatch SET console_released=1, "
                        "console_released_at=COALESCE(console_released_at, ?) WHERE dispatch_id=?"
                    ).bind(_now_iso(), dispatch_id).run()
                if kept:
                    connection.execute("RELEASE SAVEPOINT queue_helper_take")
                    return {**await self._job(dispatch_id, attempt, lease), **work}
                connection.execute("ROLLBACK TO SAVEPOINT queue_helper_take")
                connection.execute("RELEASE SAVEPOINT queue_helper_take")
                if work is None:
                    await end_undoable(self, dispatch_id)
            except BaseException:
                connection.execute("ROLLBACK TO SAVEPOINT queue_helper_take")
                connection.execute("RELEASE SAVEPOINT queue_helper_take")
                raise
        return None

    async def _job(self, dispatch_id, attempt, lease):
        row = await self.db.prepare(_JOB).bind(dispatch_id).first()
        operation = row["job_operation_json"]
        job = {
            "dispatch_id": dispatch_id, "attempt": attempt, "lease_until": _epoch(lease),
            "kind": row["kind"], "command_text": row["command_text"],
            "operation": json.loads(operation) if operation else None,
            "read_only": bool(row["read_only"]), "expires_at": row["expires_at"],
        }
        if row["user_mode"] == 0 and row["kind"] != "desktop":
            # #105: only a browser step is a console-mode row here; say which, never guess.
            op = browser_step_op(row["tool_request_ref"], row["command_text"])
            if op is not None:
                job["browser_op"] = op
            else:
                # #9124 files: any other console-mode row is a header-led file read or change, or nothing.
                job.update(file_work_of_row(row))
        elif row["user_mode"] == 1:
            job.update(command_work_of_row(row))
        return job
