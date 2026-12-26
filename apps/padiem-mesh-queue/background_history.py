"""Queue-only background dispatch metadata; shared claim/lease rules stay in Chat."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import re

from padiem_ai_core.pc_chunk_result import valid_chunk_selectors
from padiem_ai_core.pc_gateway import PC_JOBS_RECENT_PAGE_SIZE, is_pc_shell_job_operation
from padiem_ai_core.pc_action_verification import FILE_MUTATION_OPERATIONS, valid_mutation_job
from padiem_ai_core.pc_detached_page import valid_page_request

from app.history import (
    D1HistoryStore, HistoryError, ORACLE_MESH_CLAIM_LEASE_SECONDS,
    ORACLE_MESH_CLAIMABLE_SQL, _changed_rows, _iso, _now_iso,
)
from app.history_constants import (
    ORACLE_MESH_COMMAND_FIFO_SQL, ORACLE_MESH_FAIR_ORDER_SQL,
    oracle_mesh_command_fifo_sql, oracle_mesh_command_slot_sql,
)
from app.history_store_mesh_failover import fail_unconfirmed_pending

from app.held_request import STOP_LOOK
from app.stop_notice import server_stopping
from command_line import device_line, run_line
from page_expiry import finish_open_page, settle_expired_pages
from pc_helper_waiting import HOLD_SECONDS
from pc_result_waiting import DispatchResults
from pc_helper_roundtrip import roundtrip_line
from pc_helper_sessions import INPUT_ORDER_SQL, WAITING_INPUT_SQL
from turn_end import TURN_NOT_ENDED_SQL, settle_turn_ended


_HOLDS_CONSOLE_SQL = (
    "NOT EXISTS (SELECT 1 FROM queue_background_dispatch AS launch "
    "WHERE launch.dispatch_id=active.dispatch_id AND launch.console_released=1)"
)
_COMMAND_SLOT_SQL = oracle_mesh_command_slot_sql(active_has_console=_HOLDS_CONSOLE_SQL)
#: #9124: the same line for a command the helper runs itself. It uses no console, so what the
#: executor runs there does not hold it back; a step the helper itself has on the line still does.
_BESIDE_CONSOLE_SLOT_SQL = oracle_mesh_command_slot_sql(active_has_console=(
    f"{_HOLDS_CONSOLE_SQL} AND EXISTS (SELECT 1 FROM queue_helper_jobs AS own "
    "WHERE own.dispatch_id=active.dispatch_id AND own.state='leased')"
))


_PAGE_JOB = re.compile(r"dsp_[0-9a-f]{32}")

#: #9124 step five: a job in the helper jobs table belongs to the helper path while it is
#: waiting or its lease is live, so the executor's poll and claim skip it. These fragments
#: are used only while the jobs switch is on; with it off the statements are the old ones.
_NOT_HELPER_OWNED_SQL = (
    "AND NOT EXISTS (SELECT 1 FROM queue_helper_jobs AS owned "
    "WHERE owned.dispatch_id=candidate.dispatch_id "
    "AND (owned.state='assigned' OR (owned.state='leased' AND owned.lease_until>?)))"
)
_HELPER_OWNED_BY_LINK_SQL = (
    "AND EXISTS (SELECT 1 FROM queue_helper_jobs AS owned "
    "WHERE owned.dispatch_id=candidate.dispatch_id AND owned.link_id=? "
    "AND (owned.state='assigned' OR (owned.state='leased' AND owned.lease_until<=?)))"
)

# Only unclaimed writes enter the FIFO: helper ownership of such a row is
# precisely an assigned job. Leased rows have already left the waiting line.
_HELPER_FIFO_SQL = oracle_mesh_command_fifo_sql(same_side=(
    f"NOT {WAITING_INPUT_SQL} AND "
    "EXISTS (SELECT 1 FROM queue_helper_jobs AS h WHERE h.dispatch_id=waiting.dispatch_id "
    "AND h.state='assigned') = "
    "EXISTS (SELECT 1 FROM queue_helper_jobs AS h WHERE h.dispatch_id=candidate.dispatch_id "
    "AND h.state='assigned')"
))


def _operation_json(operation):
    if operation is None:
        return None
    if not isinstance(operation, dict):
        raise HistoryError("invalid background operation")
    op = operation.get("op")
    if op == "output_page":
        # #9124 item 11 part 2: one page of a running detached job's output.
        if (set(operation) != {"op", "job_id", "offset", "length"}
                or not isinstance(operation["job_id"], str)
                or _PAGE_JOB.fullmatch(operation["job_id"]) is None
                or not valid_page_request(operation["offset"], operation["length"])):
            raise HistoryError("invalid output page operation")
        return json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if op == "shell":
        if not is_pc_shell_job_operation(operation):
            raise HistoryError("invalid shell execution mode")
        return json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if op == "browser_act":
        if set(operation) != {"op", "action"} or operation.get("action") not in ("click", "type"):
            raise HistoryError("invalid browser job operation")
        return json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if isinstance(op, str) and op in FILE_MUTATION_OPERATIONS:
        if not valid_mutation_job(operation):
            raise HistoryError("invalid file mutation metadata")
        return json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    fields = {
        "read": {"op", "path"}, "list": {"op", "path"},
        "read_chunk": {"op", "path", "selectors"}, "search": {"op", "path", "search_query"},
        "session": {"op"},
    }
    if op == "list" and "search_query" in operation:
        fields["list"].add("search_query")
    if not isinstance(op, str) or op not in fields or set(operation) != fields[op]:
        raise HistoryError("invalid background operation")
    if op == "read_chunk" and not valid_chunk_selectors(operation["selectors"]):
        raise HistoryError("invalid file range metadata")
    if "search_query" in operation:
        query = operation["search_query"]
        if not isinstance(query, str) or not query.strip() or (op == "search" and len(query) > 200):
            raise HistoryError("invalid search metadata")
    path_keys = () if op == "session" else ("path",)
    for key in path_keys:
        value = operation[key]
        if not isinstance(value, str) or not value or any(ord(ch) < 32 for ch in value):
            raise HistoryError("invalid background operation path")
    return json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))


_RECENT_COMMAND_COLUMNS = (
    "SELECT d.dispatch_id, d.device_id, d.state, d.termination, d.exit_code, "
    "d.result_sha256, d.result_bytes, d.created_at, d.expires_at, "
    "CASE WHEN d.claimed_until IS NOT NULL AND d.claimed_until>? THEN 1 ELSE 0 END AS claimed, "
    "CASE WHEN d.state='pending' AND d.nonce_sha256 IS NULL THEN 0 "
    "WHEN d.expires_at<=? THEN 1 ELSE 0 END AS expired"
)


MAX_ACTIVE_PER_DEVICE = 8  # Half the default 16-worker pool.


class QueueHistoryStore(D1HistoryStore):
    """Add a trusted execution-mode bit on the same SQLite transaction as staging."""

    shell_inputs = None
    #: #9124: the helper report inbox, so what it no longer needs leaves with the same poll.
    helper_reports = None
    #: #9124 step five: set only while the helper jobs switch is on.
    helper_jobs = None
    #: MESH_QUEUE_EXECUTOR_WAKE: told when the line moves, so a waiting poll looks again at once.
    executor_line = None
    #: #9124 step six: set only while the helper commands switch is on.
    helper_commands = None
    #: #261226: status reads held until the dispatch result moves.
    result_waiters = None

    async def fail_unconfirmed_pending_dispatch(self, *, dispatch_id: str) -> bool:
        """Settle only an already claimed, pending pre-epoch queue job."""
        closed = await fail_unconfirmed_pending(self, dispatch_id)
        if closed:
            self._wake_result_waiters(dispatch_id)
        return closed

    async def _discard_shell_input(self, row):
        if self.shell_inputs is not None and row is not None:
            try:
                await self.shell_inputs.discard_command(row["command_text"])
            except OSError:
                # The durable terminal row lets the poll cleanup retry later.
                logging.getLogger(__name__).warning("pc_shell_input_cleanup=deferred")

    #: #9124 A2: set only while the queue holds the direct-migration handoff store.
    direct_handoffs = None

    async def store_oracle_mesh_command_result(self, **kwargs):
        key = await super().store_oracle_mesh_command_result(**kwargs)
        advance, raw, dispatch_id = self.direct_handoffs, kwargs.get("raw"), kwargs.get("dispatch_id")
        if advance is not None and isinstance(dispatch_id, str) and isinstance(raw, (str, bytes)):
            try:
                row = await self.db.prepare(
                    "SELECT node_ref FROM oracle_mesh_dispatch WHERE dispatch_id=?"
                ).bind(dispatch_id).first()
                await advance.direct_handoff_output(
                    dispatch_id=dispatch_id, output=raw,
                    node=row["node_ref"] if row is not None else None,
                    now=datetime.now(timezone.utc))
            except Exception as failed:
                logging.getLogger(__name__).warning(
                    "direct_handoff_output=refused kind=%s", type(failed).__name__)
        return key

    def _wake_result_waiters(self, dispatch_id=None):
        """A result state changed: status reads waiting for it look again now."""
        waiters = self.result_waiters
        if waiters is None:
            return
        try:
            if dispatch_id is None:
                waiters.wake_all()
            else:
                waiters.wake(dispatch_id)
        except Exception:
            logging.getLogger(__name__).warning("pc_result_wake=missed")

    async def _wake_helpers(self, dispatch_id=None):
        """The line moved: the helpers waiting for this dispatch's PC (or for any) look again now."""
        if self.executor_line is not None:
            self.executor_line.moved()
        if self.helper_jobs is None:
            return
        try:
            if dispatch_id is None:
                self.helper_jobs.waiting.wake_all()
            else:
                await self.helper_jobs.wake_same_pc(dispatch_id)
        except Exception:
            # What moved the line is recorded; a helper that was not woken asks again by itself.
            logging.getLogger(__name__).warning("pc_helper_wake=missed")

    async def settle_unredeliverable_oracle_mesh_claims(self):
        settled = await super().settle_unredeliverable_oracle_mesh_claims()
        if settled:
            await self._wake_helpers()
            self._wake_result_waiters()
        return settled

    async def _helper_times(self, dispatch_id):
        """When the steps of a helper's own job were seen here, for the lines about where its time went."""
        if self.helper_reports is None:
            return None
        try:
            return await self.helper_reports.unsettled_times(dispatch_id)
        except Exception:
            logging.getLogger(__name__).warning("pc_helper_result=unmeasured")
            return None

    async def finish_oracle_mesh_dispatch(
        self, *, dispatch_id, outcome, receipt_ref=None, original_message_id=None, stored_by=None,
    ):
        times = await self._helper_times(dispatch_id)
        final_at = None if times is None else datetime.fromisoformat(times["last_at"].replace("Z", "+00:00"))
        if stored_by == "chat" and self.helper_reports is not None:
            await self.helper_reports.mark_stored(dispatch_id)
        finished = await super().finish_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, outcome=outcome,
            receipt_ref=receipt_ref, original_message_id=original_message_id,
        )
        if finished and self.direct_handoffs is not None:
            try:
                await self.direct_handoffs.direct_handoff_finish(
                    dispatch_id=dispatch_id, outcome=outcome, now=datetime.now(timezone.utc))
            except Exception as failed:
                logging.getLogger(__name__).warning(
                    "direct_handoff_finish=refused kind=%s", type(failed).__name__)
        if not finished and receipt_ref is None:
            # A page reply is inspected, not consumed, so its row is still pending (see page_expiry).
            finished = await finish_open_page(self, dispatch_id, outcome)
        if finished and final_at is not None:
            # How long a finished result waited to be kept, and who kept it. No number of anybody's in it.
            by, kept_at = "chat" if stored_by == "chat" else "executor", datetime.now(timezone.utc)
            print("pc_helper_result=settled by=%s ms=%d outcome=%s" % (
                by, (kept_at - final_at) / timedelta(milliseconds=1), outcome), flush=True)
            print(roundtrip_line(dispatch_id, times, by=by, outcome=outcome, kept_at=kept_at), flush=True)
        if finished and self.helper_reports is not None:
            try:
                await self.helper_reports.settled(dispatch_id, by_host=stored_by == "chat")
            except Exception:
                # The result is recorded; the once-a-minute cleanup takes the file instead.
                logging.getLogger(__name__).warning("pc_helper_report_cleanup=deferred")
        if finished:
            await self._wake_helpers(dispatch_id)
            self._wake_result_waiters(dispatch_id)
        if self.shell_inputs is not None:
            row = await self.db.prepare(
                "SELECT command_text FROM oracle_mesh_dispatch WHERE dispatch_id=? AND state IN ('done','failed')"
            ).bind(dispatch_id).first()
            await self._discard_shell_input(row)
        return finished

    async def mark_oracle_mesh_store_failed(self, *, dispatch_id):
        parked = await super().mark_oracle_mesh_store_failed(dispatch_id=dispatch_id)
        if parked:
            self._wake_result_waiters(dispatch_id)
        return parked

    async def cancel_oracle_mesh_dispatches_for_run(self, *, user_id, run_id):
        stopped = await super().cancel_oracle_mesh_dispatches_for_run(user_id=user_id, run_id=run_id)
        if stopped:
            await self._wake_helpers()
            rows = await self.db.prepare(
                "SELECT dispatch_id, command_text FROM oracle_mesh_dispatch "
                "WHERE user_id=? AND run_id=? AND termination='cancelled'"
            ).bind(user_id, run_id).all()
            for row in rows:
                self._wake_result_waiters(row["dispatch_id"])
        if self.shell_inputs is not None:
            rows = await self.db.prepare(
                "SELECT command_text FROM oracle_mesh_dispatch "
                "WHERE user_id=? AND run_id=? AND termination='cancelled'"
            ).bind(user_id, run_id).all()
            for row in rows:
                await self._discard_shell_input(row)
        return stopped

    async def create_oracle_mesh_dispatch(self, *, background=False, job_operation=None,
                                          turn_bound=False, **arguments):
        if type(background) is not bool or type(turn_bound) is not bool:
            raise HistoryError("background and turn_bound must be booleans")
        if background and arguments.get("kind", "read") not in {"read", "command"}:
            raise HistoryError("background requires a read or command dispatch")
        operation_json = _operation_json(job_operation)
        if operation_json is not None and not background and (
                arguments.get("kind") != "command"
                or job_operation["op"] not in FILE_MUTATION_OPERATIONS | {
                    "read_chunk", "list", "search", "browser_act", "output_page"}):
            raise HistoryError("invalid foreground job operation")
        if operation_json is not None and job_operation["op"] == "output_page" and (
                background or arguments.get("read_only") is not True or arguments.get("user_mode") is True):
            raise HistoryError("output page requires a foreground read-only command")
        if is_pc_shell_job_operation(job_operation) and (
            not background or arguments.get("kind") != "command" or arguments.get("read_only") is True
        ):
            raise HistoryError("shell metadata requires a background command")
        if job_operation == {"op": "session"} and (
            arguments.get("kind") != "command" or arguments.get("user_mode") is not True
        ):
            raise HistoryError("session operation requires a user-mode command")
        connection = self.db.connection
        # A savepoint joins a caller's transaction if there is one and otherwise
        # is the transaction. A separate claimer cannot see a dispatch before
        # its mode is recorded. The existing SQLite adapter never yields during
        # its statements, and run ownership is checked before staging.
        connection.execute("SAVEPOINT queue_background_dispatch_create")
        handed = False
        try:
            existing = {
                row["dispatch_id"] for row in await self.db.prepare(
                    "SELECT dispatch_id FROM oracle_mesh_dispatch WHERE user_id=? AND run_id=?"
                ).bind(arguments.get("user_id"), arguments.get("run_id")).all()
            }
            row = await super().create_oracle_mesh_dispatch(**arguments)
            metadata = await self.db.prepare(
                "SELECT background, job_operation_json FROM queue_background_dispatch WHERE dispatch_id=?"
            ).bind(row["dispatch_id"]).first()
            # Legacy rows have normal execution mode. Replaying a correlation
            # cannot silently switch an already staged job to another mode.
            if (metadata is not None and bool(metadata["background"]) != background
                    or metadata is None and row["dispatch_id"] in existing and background):
                raise HistoryError("oracle mesh dispatch execution mode changed")
            if metadata is not None and metadata["job_operation_json"] != operation_json:
                previous = metadata["job_operation_json"]
                shell_replay = (
                    arguments.get("retain_shell_receipt") is True
                    and row["dispatch_id"] in existing
                    and is_pc_shell_job_operation(job_operation)
                    and (previous is None or is_pc_shell_job_operation(json.loads(previous)))
                )
                # A keyed retry keeps the console mode of the original job.
                if not shell_replay:
                    raise HistoryError("oracle mesh dispatch operation changed")
            await self.db.prepare(
                "INSERT OR IGNORE INTO queue_background_dispatch"
                "(dispatch_id, background, job_operation_json, turn_ends_at) VALUES (?,?,?,?)"
            ).bind(row["dispatch_id"], int(background), operation_json,
                   row.get("expires_at") if turn_bound else None).run()
            if self.helper_commands is not None and row["dispatch_id"] not in existing:
                # #9124 step six: in the same savepoint, so no poll claims it in between. A
                # failure here leaves the command with the executor, never unstaged.
                try:
                    handed = await self.helper_commands.offer(row, arguments, job_operation,
                                                              background=background)
                except Exception:
                    logging.getLogger(__name__).warning("pc_helper_commands_assign=deferred")
            connection.execute("RELEASE SAVEPOINT queue_background_dispatch_create")
        except BaseException:
            connection.execute("ROLLBACK TO SAVEPOINT queue_background_dispatch_create")
            connection.execute("RELEASE SAVEPOINT queue_background_dispatch_create")
            raise
        if self.executor_line is not None and handed is not True:
            # One the helper's path was given is not the executor's to take: its line did not move.
            self.executor_line.moved()
        if background:
            return {**row, "background": True, "owner_ref": arguments["user_id"]}
        return row

    async def _background_projection(self, row, *, include_operation=False):
        if row is None:
            return None
        metadata = await self.db.prepare(
            "SELECT background, job_operation_json FROM queue_background_dispatch WHERE dispatch_id=?"
        ).bind(row["dispatch_id"]).first()
        if metadata is not None and metadata["background"] == 1:
            # Only the stored dispatch owner is authoritative. No caller can
            # supply owner_ref independently of the already checked user_id.
            result = {**row, "background": True, "owner_ref": row["user_id"]}
            row = result
        if metadata is not None and metadata["job_operation_json"] is not None:
            operation = json.loads(metadata["job_operation_json"])
            if metadata["background"] == 1 and is_pc_shell_job_operation(operation):
                row = {**row, "shell_detached": operation["detached"]}
            if operation.get("op") == "output_page":
                # The page the PC answers; the job's other operation data stays on the server.
                row = {**row, "page": {"job_id": operation["job_id"], "offset": operation["offset"],
                                       "length": operation["length"]}}
            if include_operation:
                row = {**row, "job_operation": operation}
        return row

    async def oldest_pending_oracle_mesh_dispatch(self, *, short_only=False):
        # Keep later shell commands for this PC unclaimed until the console
        # is free. Read-only work and commands for other PCs can still run.
        # #7562: the same lease rule as Chat ??a row that changes the PC, or one
        # the owner stopped, is settled rather than handed out again.
        settled = await self.settle_unredeliverable_oracle_mesh_claims()
        await settle_turn_ended(self)
        await settle_expired_pages(self)
        if self.shell_inputs is not None:
            try:
                await self.shell_inputs.prune_abandoned(settled=settled > 0)
            except OSError:
                logging.getLogger(__name__).warning("pc_shell_input_cleanup=deferred")
        if self.helper_reports is not None:
            try:
                # At most once a minute, and also while the lane is off: output a PC
                # reported must not stay on disk because nobody reports any more.
                await self.helper_reports.prune()
            except Exception:
                # Tried again on a later poll; cleanup must never cost a claim.
                logging.getLogger(__name__).warning("pc_helper_report_cleanup=deferred")
        if self.helper_jobs is not None:
            try:
                await self.helper_jobs.sweep()
            except Exception:
                # Tried again on a later poll; the sweep must never cost a claim.
                logging.getLogger(__name__).warning("pc_helper_jobs_sweep=deferred")
        now = _now_iso()
        owned = ("", ()) if self.helper_jobs is None else (_NOT_HELPER_OWNED_SQL, (now,))
        row = await self.db.prepare(
            "SELECT dispatch_id, user_id, run_id, kind, command_text, command_id, tool_request_ref, "
            "request_id, revision_ref, evidence_ref, request_fingerprint, account_ref, "
            "workspace_ref, device_id, binding_ref, node_ref, root_ref, path_relative, "
            "file_path, nonce_sha256, state, expires_at, created_at, COALESCE(user_mode,0) AS user_mode, "
            "COALESCE(read_only, CASE WHEN kind='read' THEN 1 ELSE 0 END) AS read_only "
            "FROM oracle_mesh_dispatch AS candidate "
            "WHERE state='pending' AND (nonce_sha256 IS NULL OR expires_at>?) "
            "AND (?=0 OR COALESCE(candidate.read_only, CASE WHEN candidate.kind='read' THEN 1 ELSE 0 END)=1) "
            f"AND {TURN_NOT_ENDED_SQL} "
            f"AND {ORACLE_MESH_CLAIMABLE_SQL} "
            f"AND (SELECT COUNT(*) < ? AND {_COMMAND_SLOT_SQL} "
            "FROM oracle_mesh_dispatch AS active "
            "WHERE active.dispatch_id<>candidate.dispatch_id AND active.state='pending' "
            "AND active.nonce_sha256 IS NOT NULL "
            "AND (active.claimed_until IS NULL OR active.claimed_until>?) "
            "AND (active.node_ref=candidate.node_ref OR active.device_id=candidate.device_id)) "
            f"AND {_HELPER_FIFO_SQL if self.helper_jobs is not None else ORACLE_MESH_COMMAND_FIFO_SQL} "
            f"AND {INPUT_ORDER_SQL} "
            f"{owned[0] + ' ' if owned[0] else ''}"
            f"ORDER BY {ORACLE_MESH_FAIR_ORDER_SQL} LIMIT 1"
        ).bind(now, int(short_only is True), now, now, MAX_ACTIVE_PER_DEVICE, now, now, *owned[1]).first()
        return await self._background_projection(row)

    async def claim_oracle_mesh_dispatch(self, *, dispatch_id, nonce_sha256):
        owned_sql = "" if self.helper_jobs is None else _NOT_HELPER_OWNED_SQL
        return await self._claim(dispatch_id, nonce_sha256, owned_sql, ()) is not None

    async def claim_for_helper_link(self, *, dispatch_id, nonce_sha256, link_id, beside_console=False):
        """The helper path's claim (#9124 step five): the executor's own claim gate.

        The same conditional UPDATE decides, so a job is handed to exactly one claimer per
        round, the nonce rolls (the replaced attempt is kept by the existing trigger) and
        the per-PC console line is respected; ``beside_console`` says the helper runs this one
        without it. Not an allowlisted RPC name: only the jobs store calls it. Returns the
        lease instant, or None when the claim was not won.
        """
        return await self._claim(dispatch_id, nonce_sha256, _HELPER_OWNED_BY_LINK_SQL, (link_id,),
                                 slot_sql=_BESIDE_CONSOLE_SLOT_SQL if beside_console else _COMMAND_SLOT_SQL)

    async def _claim(self, dispatch_id, nonce_sha256, owned_sql, owned_args, *, slot_sql=_COMMAND_SLOT_SQL):
        if not isinstance(dispatch_id, str) or not dispatch_id:
            raise HistoryError("dispatch_id is required")
        if not isinstance(nonce_sha256, str) or not nonce_sha256:
            raise HistoryError("nonce_sha256 is required")
        await settle_expired_pages(self, dispatch_id=dispatch_id)
        moment = datetime.now(timezone.utc)
        now = _iso(moment)
        lease = _iso(moment + timedelta(seconds=ORACLE_MESH_CLAIM_LEASE_SECONDS))
        owned_args = (*owned_args, now) if owned_sql else ()
        written = await self.db.prepare(
            "UPDATE oracle_mesh_dispatch AS candidate SET nonce_sha256=?, claimed_until=?, "
            "expires_at=CASE WHEN nonce_sha256 IS NULL AND "
            "(julianday(expires_at)-julianday(created_at))*86400 <= 3600 THEN "
            "strftime('%Y-%m-%dT%H:%M:%fZ', julianday(?) + "
            "max(1.0/86400.0, julianday(expires_at)-julianday(created_at))) "
            "ELSE expires_at END "
            "WHERE dispatch_id=? AND state='pending' AND (nonce_sha256 IS NULL OR expires_at>?) "
            f"AND {TURN_NOT_ENDED_SQL} "
            f"AND {ORACLE_MESH_CLAIMABLE_SQL} "
            f"AND (SELECT COUNT(*) < ? AND {slot_sql} "
            "FROM oracle_mesh_dispatch AS active "
            "WHERE active.dispatch_id<>candidate.dispatch_id AND active.state='pending' "
            "AND active.nonce_sha256 IS NOT NULL "
            "AND (active.claimed_until IS NULL OR active.claimed_until>?) "
            "AND (active.node_ref=candidate.node_ref OR active.device_id=candidate.device_id)) "
            f"AND {_HELPER_FIFO_SQL if self.helper_jobs is not None else ORACLE_MESH_COMMAND_FIFO_SQL} "
            f"AND {INPUT_ORDER_SQL}"
            f"{' ' + owned_sql if owned_sql else ''}"
        ).bind(
            nonce_sha256, lease,
            now, dispatch_id, now, now, now, MAX_ACTIVE_PER_DEVICE, now, now, *owned_args,
        ).run()
        if _changed_rows(written) != 1:
            return None
        await self._note_first_claim(dispatch_id, now)
        return lease

    async def _note_first_claim(self, dispatch_id, instant):
        """Keep the first claim's instant: the start of the run, apart from the wait in line.

        Information only. A claim never fails because this note could not be written.
        """
        try:
            await self.db.prepare(
                "UPDATE queue_background_dispatch SET claimed_at=? "
                "WHERE dispatch_id=? AND claimed_at IS NULL"
            ).bind(instant, dispatch_id).run()
        except Exception:
            logging.getLogger(__name__).warning("queue_claimed_at=deferred")

    async def oracle_mesh_device_line(self, *, user_id, device_id, dispatch_id=None):
        """One owner's command line on one PC, for status reads (SELECT only)."""
        return await device_line(self, user_id=user_id, device_id=device_id, dispatch_id=dispatch_id)

    async def oracle_mesh_run_line(self, *, user_id, run_id):
        """The line around the command one run is waiting on, for the task card (SELECT only)."""
        return await run_line(self, user_id=user_id, run_id=run_id)

    async def consume_oracle_mesh_dispatch(
        self, *, dispatch_id, nonce, node_ref=None, inspect_result=False, result_receipt=None,
        image_receipt_mode=None,
    ):
        accepted = await super().consume_oracle_mesh_dispatch(
            dispatch_id=dispatch_id, nonce=nonce, node_ref=node_ref,
            inspect_result=inspect_result, result_receipt=result_receipt,
            image_receipt_mode=image_receipt_mode)
        if isinstance(accepted, dict) and accepted.get("claim") in ("first", "retry"):
            dispatch_id = accepted.get("dispatch_id") or dispatch_id
            self._wake_result_waiters(dispatch_id)
        if isinstance(accepted, dict) and accepted.get("claim") == "first":
            # The PC is done with it: the line is free before the result is stored.
            await self._wake_helpers(accepted["dispatch_id"])
            try:
                await self.db.prepare(
                    "UPDATE queue_background_dispatch SET finished_at=? "
                    "WHERE dispatch_id=? AND finished_at IS NULL"
                ).bind(_now_iso(), accepted["dispatch_id"]).run()
            except Exception:
                # Only the estimate on a waiting card reads this; it never fails a result.
                logging.getLogger(__name__).warning("queue_finished_at=deferred")
        return accepted

    async def wait_oracle_mesh_dispatch_for_owner(
        self, *, user_id, dispatch_id, wait=0, seen_state="pending",
    ):
        """Read one owner dispatch, waiting until its result moves or its time ends.

        The waiter is entered before the row is read, so a transition that happens
        just before this call is read and returned at once. Terminal states answer at
        once; a change from ``seen_state`` (such as ``received``) answers at once too.
        While waiting it wakes on a state change and also reads the row once after each
        existing ``STOP_LOOK`` check, so a missed notification still answers promptly
        without short-interval polling. The wait is bounded by the helper jobs door's
        existing hold time.
        """
        if (isinstance(wait, bool) or not isinstance(wait, (int, float))
                or not math.isfinite(float(wait)) or wait < 0):
            raise HistoryError("wait must be a non-negative number")
        if not isinstance(seen_state, str) or seen_state not in (
            "pending", "received", "store_failed", "done", "failed",
        ):
            raise HistoryError("seen_state is invalid")
        if wait <= 0:
            return await self.get_oracle_mesh_dispatch_for_owner(
                user_id=user_id, dispatch_id=dispatch_id,
            )
        if self.result_waiters is None:
            self.result_waiters = DispatchResults()
        waiters = self.result_waiters
        clock = asyncio.get_running_loop().time
        deadline = clock() + min(float(wait), HOLD_SECONDS)
        waiter = waiters.enter(dispatch_id)
        try:
            row = await self.get_oracle_mesh_dispatch_for_owner(
                user_id=user_id, dispatch_id=dispatch_id,
            )
            while isinstance(row, dict):
                state = row.get("state")
                if state in ("done", "failed", "store_failed") or state != seen_state:
                    return row
                if server_stopping():
                    return row
                left = deadline - clock()
                if left <= 0:
                    return await self.get_oracle_mesh_dispatch_for_owner(
                        user_id=user_id, dispatch_id=dispatch_id,
                    )
                await waiter.wake_within(min(left, STOP_LOOK))
                if server_stopping():
                    return row
                row = await self.get_oracle_mesh_dispatch_for_owner(
                    user_id=user_id, dispatch_id=dispatch_id,
                )
                if not isinstance(row, dict):
                    return row
                if deadline - clock() <= 0:
                    return row
            return row
        finally:
            waiters.leave(dispatch_id, waiter)

    async def renew_oracle_mesh_claim(self, *, dispatch_id, nonce_sha256, console_released=False):
        if console_released is True:
            now = _now_iso()
            written = await self.db.prepare(
                "UPDATE queue_background_dispatch SET console_released=1, "
                "console_released_at=COALESCE(console_released_at, ?) "
                "WHERE dispatch_id=? AND background=1 "
                "AND json_extract(job_operation_json,'$.op')='shell' "
                "AND json_type(job_operation_json,'$.detached')='true' "
                "AND EXISTS (SELECT 1 FROM oracle_mesh_dispatch AS claimed "
                "WHERE claimed.dispatch_id=queue_background_dispatch.dispatch_id "
                "AND claimed.state='pending' AND claimed.nonce_sha256=? AND claimed.claimed_until>?)"
            ).bind(now, dispatch_id, nonce_sha256, now).run()
            if _changed_rows(written) != 1:
                return None
            await self._wake_helpers(dispatch_id)
        return await super().renew_oracle_mesh_claim(
            dispatch_id=dispatch_id, nonce_sha256=nonce_sha256,
        )

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        """Private local output authority; does not widen the public RPC row."""
        row = await super().get_oracle_mesh_dispatch_for_owner(
            user_id=user_id, dispatch_id=dispatch_id
        )
        if row is None:
            return None
        target = await self.db.prepare(
            "SELECT device_id FROM oracle_mesh_dispatch WHERE dispatch_id=? AND user_id=?"
        ).bind(dispatch_id, user_id).first()
        if target is None:
            return None
        return await self._background_projection({**row, **target}, include_operation=True)

    def _recent_command_args(self, user_id, device_id, limit):
        if not isinstance(user_id, str) or not user_id:
            raise HistoryError("user_id is required")
        if not isinstance(device_id, str) or not device_id:
            raise HistoryError("device_id is required")
        if type(limit) is not int or not 1 <= limit <= PC_JOBS_RECENT_PAGE_SIZE:
            raise HistoryError("invalid recent job page size")

    @staticmethod
    def _recent_command_row(row):
        return {
            "dispatch_id": row["dispatch_id"],
            "device_id": row["device_id"],
            "state": row["state"],
            "termination": row["termination"],
            "exit_code": row["exit_code"],
            "has_output": row["result_sha256"] is not None,
            "result_bytes": row["result_bytes"] if row["result_sha256"] is not None else None,
            "claimed": bool(row["claimed"]),
            "expired": bool(row["expired"]),
            "created_at": row["created_at"],
            "expires_at": row["expires_at"],
        }

    async def list_recent_pc_command_dispatches(self, *, user_id, device_id, limit):
        """The unchanged single-page member and legacy RPC."""
        self._recent_command_args(user_id, device_id, limit)
        now = _now_iso()
        rows = await self.db.prepare(
            _RECENT_COMMAND_COLUMNS + " FROM oracle_mesh_dispatch AS d "
            "WHERE d.user_id=? AND d.device_id=? AND d.kind='command' "
            "ORDER BY d.created_at DESC, d.dispatch_id DESC LIMIT ?"
        ).bind(now, now, user_id, device_id, limit).all()
        return [self._recent_command_row(row) for row in rows]

    async def page_recent_pc_command_dispatches(self, *, user_id, device_id, limit, before=None):
        """Page by durable admission order on this owner and device."""
        self._recent_command_args(user_id, device_id, limit)
        if before is not None and (type(before) is not int or not 1 <= before <= (1 << 63) - 1):
            raise HistoryError("invalid recent job cursor")
        now = _now_iso()
        boundary = "" if before is None else " AND a.admission_id<?"
        values = () if before is None else (before,)
        rows = await self.db.prepare(
            _RECENT_COMMAND_COLUMNS + ", a.admission_id FROM queue_command_admission AS a "
            "JOIN oracle_mesh_dispatch AS d ON d.dispatch_id=a.dispatch_id "
            "WHERE d.user_id=? AND d.device_id=? AND d.kind='command'"
            + boundary + " ORDER BY a.admission_id DESC LIMIT ?"
        ).bind(now, now, user_id, device_id, *values, limit + 1).all()
        return {
            "rows": [{**self._recent_command_row(row), "admission_id": row["admission_id"]}
                     for row in rows[:limit]],
            "has_more": len(rows) > limit,
        }

    async def get_oracle_mesh_dispatch_for_owner(self, *, user_id, dispatch_id):
        await settle_turn_ended(self, dispatch_id=dispatch_id)
        await settle_expired_pages(self, dispatch_id=dispatch_id)
        row = await self._background_projection(
            await super().get_oracle_mesh_dispatch_for_owner(
                user_id=user_id, dispatch_id=dispatch_id
            ), include_operation=True,
        )
        if row is None or row.get("background") is not True:
            return row
        details = await self.db.prepare(
            "SELECT device_id, node_ref, root_ref, claimed_until, "
            "CASE WHEN nonce_sha256 IS NULL THEN 0 ELSE 1 END AS claimed "
            "FROM oracle_mesh_dispatch WHERE dispatch_id=? AND user_id=?"
        ).bind(dispatch_id, user_id).first()
        if details is None:
            return None
        return {**row, **details, "claimed": bool(details["claimed"])}
