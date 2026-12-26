"""Periodic deletion of expired one-shot rows (expired-data purge, stage 1).

The targets are only the rows whose whole meaning dies with their deadline:
sign-in handoffs, reset tokens, pairing codes, approval handoffs, dispatch
receipts, OAuth states. Attachment and PC work records, audit and consent
ledgers keep their own retention — the owner has not decided those retention
periods yet, so this module never touches them. BookAI records have a decided
30-day trash window and are shed by ``app.bookai_records`` inside this daily
pass (the same way conversations have their own purge pass below).

Conversations are a separate, decided retention (#7388): the owner deletes a
conversation, the row is marked and disappears from every product surface, and
``app.conversation_purge`` deletes the messages, the row and the R2 originals
once the 30-day window closes. That pass is the second one this daily run makes;
it is not a table in ``PURGE_TARGETS`` because it needs three stores in one
transaction, not a single-table column cutoff.

``claw_coding_conversation_grant`` is not purged here either: nothing writes or
reads it any more (its feature was never switched on and is gone), a row lost
its meaning ten minutes after it was made, and account deletion removes the
member's rows. ``oracle_mesh_dispatch`` is documented as never deleted by the application
(migration 047: expired or consumed rows stay fail-closed for replay
protection).

The table list below is explicit, never inferred from the schema. Adding a
table to it is a reviewed decision, not a discovery.

Two storage lanes reuse the existing access layer (``prepare().bind().run()``
on a D1 binding): the COM2 host runs this module against the local SQLite file
through ``d1_sqlite.SqliteD1``, and a D1 deployment can hand the same function
its binding without a second SQL dialect.

Each table sheds at most one batch per run so a large backlog decays over
several daily ticks instead of locking the database once for a long single
DELETE. The result names only tables and row counts: never a row's content and
never a row identifier.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sqlite3
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .conversation_purge import retention_days_from_env as conversation_retention_days_from_env
from .local_cron import _entry_mode
from .pc_store_guard import PC_QUEUE_TABLES, install_pc_store_guard, pc_tables_live_in_queue
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

STATUS_PREFIX = "CHAT_EXPIRED_PURGE="

# #7621 후속: the daily purge bounds its account-cleanup pass the same way the
# withdrawal request path does (#7605), with roomier values. One external call
# waits at most 60s (six times the request path — the timer lane is not inside
# a response). The pass stops starting new items after 240s, which sits inside
# the smallest systemd TimeoutStartSec for this run (300s staging; production
# 600s) with headroom for the two passes before it, so a run of hung calls
# ends by itself instead of being killed with the whole service. A call the
# timeout cuts counts as one failed attempt and stays for the next daily run;
# healthy runs are unaffected (calls are sub-second, the 500-item batch fits).
_PURGE_DRAIN_CALL_TIMEOUT_SECONDS = 60.0
_PURGE_DRAIN_DEADLINE_SECONDS = 240.0
_MONOTONIC = time.monotonic

DEFAULT_GRACE_DAYS = 7
DEFAULT_BATCH = 1000

GRACE_DAYS_ENV = "PADIEM_CHAT_EXPIRED_PURGE_GRACE_DAYS"
BATCH_ENV = "PADIEM_CHAT_EXPIRED_PURGE_BATCH"


@dataclass(frozen=True)
class PurgeTarget:
    """One explicit purge decision from the stage-1 survey.

    ``column_kind`` selects the comparison value: every TEXT deadline column in
    this list stores a fixed-width UTC ISO string, so a lexicographic
    comparison with the same fixed-width cutoff is order-correct. The single
    epoch column (``claw_github_oauth_states``, migration 046) stores
    ``int(time.time())`` seconds, compared against an epoch cutoff.
    """

    table: str
    column: str
    column_kind: str  # "text" | "epoch_seconds"
    # A surviving receipt may still cite the row. Those receipts are audit
    # shaped and their foreign keys are NO ACTION, so shedding a cited parent
    # either fails the statement or orphans evidence: the pair is left alone
    # until the receipt's own retention is decided.
    key_column: str | None = None
    referenced_by: tuple[tuple[str, str], ...] = ()


# Stage-1 survey (docs/operations/EXPIRED_PURGE_20261103.md): one-shot data
# whose deadline already passed. Deliberately absent from this list:
# claw_coding_conversation_grant (no writer or reader left), oracle_mesh_dispatch
# (never deleted by the application), every audit/consent/identity/connection
# table, and conversations/messages (decided separately, #7388: the marked-row
# pass in app.conversation_purge, which must remove messages and R2 originals
# with the row instead of shedding a single table by column cutoff).
PURGE_TARGETS: tuple[PurgeTarget, ...] = (
    PurgeTarget("claw_approval_handoff", "pause_expires_at", "text"),
    PurgeTarget("claw_github_oauth_states", "expires_at", "epoch_seconds"),
    PurgeTarget(
        "claw_web_xlsx_p01_requests", "pause_expires_at", "text",
        key_column="request_ref",
        referenced_by=(("claw_web_xlsx_p01_decision_receipts", "request_ref"),),
    ),
    PurgeTarget("claw_web_xlsx_quote_write_pauses", "pause_expires_at", "text"),
    PurgeTarget(
        "claw_web_xlsx_selections", "expires_at", "text",
        key_column="selection_ref",
        referenced_by=(("claw_web_xlsx_quote_edit_receipts", "selection_ref"),),
    ),
    PurgeTarget("lovetree_login_handoffs", "expires_at", "text"),
    PurgeTarget("orchestration_continuations", "expires_at", "text"),
    PurgeTarget("padiem_android_auth_handoffs", "expires_at", "text"),
    PurgeTarget("padiem_mcp_approvals", "expires_at", "text"),
    PurgeTarget("padiem_mcp_oauth_codes", "expires_at", "text"),
    PurgeTarget("password_reset_tokens", "expires_at", "text"),
    PurgeTarget("pc_pairing_codes", "expires_at", "text"),
)


def _positive_int(raw: str | None, default: int) -> int:
    try:
        value = int(str(raw or "").strip())
    except ValueError:
        return default
    return value if value > 0 else default


def grace_days_from_env(env: dict[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return _positive_int(source.get(GRACE_DAYS_ENV), DEFAULT_GRACE_DAYS)


def batch_size_from_env(env: dict[str, str] | None = None) -> int:
    source = os.environ if env is None else env
    return _positive_int(source.get(BATCH_ENV), DEFAULT_BATCH)


def _cutoff_values(now: datetime, grace_days: int) -> dict[str, Any]:
    """The same deadline rendered once per column kind, UTC only."""
    deadline = now.astimezone(timezone.utc) - timedelta(days=grace_days)
    return {
        "text": deadline.replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "epoch_seconds": int(deadline.timestamp()),
    }


async def _table_exists(binding: Any, table: str) -> bool:
    """One bounded existence check against the shared schema table.

    An environment that has not received its migration yet skips that table
    instead of failing the whole daily pass; a present table whose DELETE then
    fails is a real storage fault and still raises.
    """
    row = await binding.prepare(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?"
    ).bind(table).first()
    return row is not None


async def purge_expired_rows(
    binding: Any,
    *,
    grace_days: int = DEFAULT_GRACE_DAYS,
    batch_size: int = DEFAULT_BATCH,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, int]:
    """Shed one bounded batch of expired rows per target table.

    Returns ``{table: rows}`` — rows deleted, or rows a dry run would delete.
    A table the database does not have (an older environment that has not
    received its migration yet) is reported as ``0`` rows, never created, never
    retried in a loop. No row content and no row identifier is returned.
    """
    if grace_days < 0:
        raise ValueError("grace_days must not be negative")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    cutoffs = _cutoff_values(now or datetime.now(timezone.utc), grace_days)
    result: dict[str, int] = {}
    for target in PURGE_TARGETS:
        if target.table in PC_QUEUE_TABLES and pc_tables_live_in_queue(binding):
            # 운영에서 이 표의 원본은 큐 DB 다. Chat DB 의 빈 표는 건드리지 않는다.
            result[target.table] = 0
            continue
        if not await _table_exists(binding, target.table):
            result[target.table] = 0
            continue
        cutoff = cutoffs[target.column_kind]
        # A receipt that still cites the row keeps it: the guard runs in both
        # modes, so a dry run counts exactly what a real pass would shed.
        source = f"{target.table} AS s" if target.referenced_by else target.table
        qualifier = "s" if target.referenced_by else target.table
        guard = "".join(
            f" AND NOT EXISTS (SELECT 1 FROM {child} AS c"
            f" WHERE c.{child_column} = s.{target.key_column})"
            for child, child_column in target.referenced_by
        )
        where = (
            f"{qualifier}.{target.column} IS NOT NULL"
            f" AND {qualifier}.{target.column} < ?{guard}"
        )
        if dry_run:
            row = await binding.prepare(
                f"SELECT COUNT(*) AS n FROM {source} WHERE {where}"
            ).bind(cutoff).first()
            result[target.table] = int(row["n"]) if row and row.get("n") is not None else 0
            continue
        # The inner LIMIT keeps every DELETE short: one batch per table per run,
        # so the writer lock is held for a bounded number of rows, not a backlog.
        outcome = await binding.prepare(
            f"DELETE FROM {target.table} WHERE rowid IN ("
            f"SELECT rowid FROM {source} WHERE {where} LIMIT ?)"
        ).bind(cutoff, batch_size).run()
        changes = (outcome.get("meta") or {}).get("changes") if isinstance(outcome, dict) else None
        result[target.table] = int(changes) if changes is not None else 0
    return result


def _full_key_deleter(bucket: Any):
    """Delete stored full originals, tolerating an absent object.

    A non-missing delete error propagates so each retention pass can release
    its claim, count the failed keys and retry them on the next run.
    """

    from .project_files import original_object_missing

    async def delete(keys: list[str]) -> None:
        for key in keys:
            try:
                result = bucket.delete(key)
                if hasattr(result, "__await__"):
                    await result
            except Exception as exc:
                if not original_object_missing(exc):
                    raise

    return delete


def _cleanup_ports(environ: dict[str, str], objects_dir):
    """The external stores the timer can reach, composed from the host environment."""
    from .account_cleanup_pending import CleanupPorts
    from .local_r2 import ThreadedLocalDiskR2

    google = None
    origin = str(environ.get("PADIEM_CHAT_LOCAL_GOOGLE_OAUTH_ORIGIN", "") or "").strip()
    secret = str(environ.get("PADIEM_CHAT_LOCAL_GOOGLE_OAUTH_SECRET", "") or "").strip()
    if origin and secret:
        from .connector_workspace_truth import CloudflareGoogleOAuthWorkspaceTruth
        from .local_service_bridge import HttpRpcBinding

        google = CloudflareGoogleOAuthWorkspaceTruth(HttpRpcBinding(origin, secret))
    file_lane = None
    lane_origin = str(environ.get("PADIEM_CHAT_FILE_LANE_ORIGIN", "") or "").strip()
    lane_secret = str(environ.get("PADIEM_CHAT_FILE_LANE_TICKET_SECRET", "") or "").strip()
    if lane_origin and lane_secret:
        from .file_lane import FileLaneClient

        file_lane = FileLaneClient(lane_origin, lane_secret)
    # #7604: the shared-login finish retries prepare → complete over the same
    # signed internal RPC the withdrawal request used. Without the RPC secret
    # in this environment the lane stays None and those items wait for a run
    # whose environment names it.
    shared_account_finish = None
    shared_secret = str(environ.get("PADIEM_CHAT_ACCOUNT_DELETE_RPC_SECRET", "") or "").strip()
    if len(shared_secret) >= 32:
        from .account_deletion import shared_account_finish_for_secret

        shared_account_finish = shared_account_finish_for_secret(shared_secret)
    return CleanupPorts(
        bucket=ThreadedLocalDiskR2(objects_dir), google=google, file_lane=file_lane,
        shared_account_finish=shared_account_finish,
        # Without lane settings the timer cannot tell "no lane" from "not
        # configured here"; it leaves those items for the serving host.
        file_lane_absent_is_done=False,
    )


async def _drain_account_cleanup(binding: Any, environ: dict[str, str], objects_dir, *,
                                 dry_run: bool) -> dict[str, int]:
    from .account_cleanup_pending import TABLE, drain

    if not await _table_exists(binding, TABLE):
        return {"done": 0, "pending": 0}
    if dry_run:
        row = await binding.prepare(f"SELECT COUNT(*) AS n FROM {TABLE}").first()
        return {"done": 0, "pending": int((row or {}).get("n") or 0)}
    ports = _cleanup_ports(environ, objects_dir)
    try:
        result = await drain(
            binding, ports,
            deadline=_MONOTONIC() + _PURGE_DRAIN_DEADLINE_SECONDS,
            call_timeout=_PURGE_DRAIN_CALL_TIMEOUT_SECONDS,
            clock=_MONOTONIC,
        )
    finally:
        google_binding = getattr(getattr(ports.google, "_binding", None), "aclose", None)
        if callable(google_binding):
            await google_binding()
    return {"done": result["done"], "pending": result["pending"]}


async def _run_once_async(environ: dict[str, str], *, dry_run: bool) -> str:
    """One guarded run: entry flags, one SQLite binding, two bounded passes."""
    _entry_mode(environ)  # same entry contract as app.local_cron
    grace_days = grace_days_from_env(environ)
    batch_size = batch_size_from_env(environ)
    conversation_retention_days = conversation_retention_days_from_env(environ)

    from .d1_sqlite import SqliteD1, connect
    from .local_cpython import local_data_dir

    # The host run owns its data directory the same way app.local_cpython's
    # composition does: an absent directory is created, not an error.
    data_dir = local_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    connection = connect(str(data_dir / "chat.sqlite3"))
    try:
        binding = SqliteD1(connection)
        install_pc_store_guard(binding, environ)
        counts = await purge_expired_rows(
            binding,
            grace_days=grace_days,
            batch_size=batch_size,
            dry_run=dry_run,
        )
        # #7388 second pass: conversations whose marked window has closed. The
        # R2 originals live in the same data directory the serving process uses.
        from .conversation_purge import (
            DEFAULT_BATCH as CONVERSATION_BATCH,
            purge_deleted_conversations,
        )
        from .local_r2 import ThreadedLocalDiskR2

        purged = await purge_deleted_conversations(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
            delete_full_keys=_full_key_deleter(
                ThreadedLocalDiskR2(data_dir / "objects")
            ),
        )
        from .project_file_purge import (
            purge_expired_project_files,
            purge_expired_trashed_projects,
        )

        project_purged = await purge_expired_project_files(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
            delete_object_keys=_full_key_deleter(
                ThreadedLocalDiskR2(data_dir / "objects")
            ),
        )
        # #9911 keys: trashed custom keys whose 30-day window closed. Same
        # marker-and-claim shape as the project-file pass above; a failure
        # here never stops the other passes.
        try:
            from .credential_trash_purge import purge_expired_credentials

            credential_purged = await purge_expired_credentials(
                binding,
                retention_days=conversation_retention_days,
                batch_size=CONVERSATION_BATCH,
                dry_run=dry_run,
            )
        except Exception:
            credential_purged = {"credentials": 0}
        # #9911: expired trashed projects go with everything inside them.
        project_trash_purged = await purge_expired_trashed_projects(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
            delete_object_keys=_full_key_deleter(
                ThreadedLocalDiskR2(data_dir / "objects")
            ),
        )
        # #9911: expired trashed approved memories go last in the same pass.
        from .approved_memory_purge import purge_expired_approved_memories

        memory_trash_purged = await purge_expired_approved_memories(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
        )
        # 북AI 30일 휴지통: deleted=1 이고 updated_at이 30일 지난 북AI 기록을
        # 실제로 지운다. 실패해도 다른 정기 비우기 작업을 막지 않는다.
        try:
            from .bookai_records import purge_expired_bookai_records

            bookai_trash_purged = await purge_expired_bookai_records(
                binding,
                retention_days=conversation_retention_days,
                batch_size=CONVERSATION_BATCH,
                dry_run=dry_run,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="expired_purge", stage="purge_expired_bookai_records", exc=exc)
            bookai_trash_purged = {"records": 0}
        # #9911: expired trashed calendar items go in the same pass.
        from .calendar_trash_purge import purge_expired_calendar_items

        calendar_trash_purged = await purge_expired_calendar_items(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
        )
        # #9911: expired trashed meeting records go actions -> artifacts ->
        # meetings; Google Drive files are never touched.
        from .meeting_trash_purge import purge_expired_meetings

        meeting_trash_purged = await purge_expired_meetings(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
        )
        # #9911: expired trashed account skills go usage -> proposals ->
        # versions -> skill; no other pass reads this table.
        from .account_skill_trash_purge import purge_expired_account_skills

        skill_trash_purged = await purge_expired_account_skills(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
        )
        from .document_convert_store import D1DocumentConvertStore

        pdfmd_purged = await D1DocumentConvertStore(binding).trash.expire(
            ThreadedLocalDiskR2(data_dir / "objects"), batch_size=batch_size, dry_run=dry_run,
        )
        # #9911: trashed saved outputs past their 30-day window. The body is
        # the row itself, so there is no external object to remove.
        from .saved_output_purge import purge_expired_saved_outputs

        output_trash_purged = await purge_expired_saved_outputs(
            binding,
            retention_days=conversation_retention_days,
            batch_size=CONVERSATION_BATCH,
            dry_run=dry_run,
        )
        # #10018 (다): chat attachments no conversation links, past their
        # grace window. Off unless PADIEM_CHAT_ORPHAN_ATTACHMENT_PURGE names
        # count or delete; a dry run only counts. A failure here never stops
        # the other passes.
        from .orphan_attachment_purge import (
            grace_days_from_env as orphan_grace_days_from_env,
            mode_from_env as orphan_mode_from_env,
            purge_orphan_attachments,
        )

        orphan_mode = orphan_mode_from_env(environ)
        try:
            orphan_purged = await purge_orphan_attachments(
                binding,
                mode="count" if dry_run and orphan_mode == "delete" else orphan_mode,
                grace_days=orphan_grace_days_from_env(environ),
                batch_size=CONVERSATION_BATCH,
                delete_object_keys=_full_key_deleter(
                    ThreadedLocalDiskR2(data_dir / "objects")
                ),
            )
        except Exception:
            orphan_purged = {}
        # #10034 31차: a failed first turn whose row cleanup failed is marked
        # deleted and removed here on the next daily pass. A failure never
        # stops the other passes.
        from .empty_conversation_cleanup import purge_empty_conversations

        try:
            empty_purged = await purge_empty_conversations(
                binding, batch_size=CONVERSATION_BATCH, dry_run=dry_run,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="expired_purge",
                stage="purge_empty_conversations", exc=exc)
            empty_purged = {}
        # What the conversations deleted above, or by a member, had a PC do is in the
        # queue service. A run it could not empty stays marked for the next day.
        pc_records: dict[str, int] = {}
        if not dry_run:
            try:
                from .purged_conversation_pc_records import run_daily

                pc_records = await run_daily(binding)
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="expired_purge", stage="purged_pc_records", exc=exc)
                pc_records = {"unreachable": 1}
        # #7631 fourth pass: PC confirmation cards nobody answered keep
        # reading as waiting_approval until someone opens the run history;
        # the daily run retires every owner's expired cards with the same
        # rule the read paths use (one shared statement), bounded by this
        # run's batch size. A failure here never stops the other passes and
        # the summary carries the retired-row count only — no row material,
        # no owner ids.
        counts["pc_cards_timed_out"] = 0
        if not dry_run:
            try:
                from .history import expire_stale_confirmation_cards_for_all_owners

                counts["pc_cards_timed_out"] = (
                    await expire_stale_confirmation_cards_for_all_owners(
                        binding, limit=batch_size,
                    )
                )
            except Exception:
                counts["pc_cards_timed_out"] = 0
        # #7557 third pass: account-deletion work left over from a request
        # (an external store was down). Same data directory, plus the Google
        # OAuth and file-lane lanes when this host's environment names them.
        cleanup = await _drain_account_cleanup(
            binding, environ, data_dir / "objects", dry_run=dry_run,
        )
    finally:
        connection.close()
    counts["account_cleanup_done"] = cleanup["done"]
    counts["account_cleanup_pending"] = cleanup["pending"]
    counts["cleared_pc_runs"] = pc_records.get("cleared", 0)
    counts["waiting_pc_runs"] = pc_records.get("waiting", 0)
    counts["pc_queue_unreachable"] = pc_records.get("unreachable", 0)
    counts["deleted_conversations"] = purged["conversations"]
    counts["deleted_messages"] = purged["messages"]
    counts["deleted_r2_keys"] = purged["r2_keys"]
    counts["failed_conversation_purge_keys"] = purged.get("failed_keys", 0)
    counts["deleted_project_files"] = project_purged["project_files"]
    counts["deleted_project_r2_keys"] = project_purged["r2_keys"]
    counts["failed_project_r2_keys"] = project_purged.get("failed_keys", 0)
    counts["deleted_credentials"] = credential_purged.get("credentials", 0)
    counts["deleted_trashed_projects"] = project_trash_purged["projects"]
    counts["deleted_project_conversations"] = project_trash_purged["conversations"]
    counts["failed_project_purge_keys"] = project_trash_purged.get("failed_keys", 0)
    counts["deleted_trashed_memories"] = memory_trash_purged["memories"]
    counts["failed_memory_purge_keys"] = memory_trash_purged.get("failed_keys", 0)
    counts["deleted_bookai_records"] = bookai_trash_purged.get("records", 0)
    counts["deleted_trashed_calendar_items"] = calendar_trash_purged["calendar_items"]
    counts["failed_calendar_purge_keys"] = calendar_trash_purged.get("failed_keys", 0)
    counts["deleted_trashed_meetings"] = meeting_trash_purged["meetings"]
    counts["deleted_meeting_actions"] = meeting_trash_purged["actions"]
    counts["deleted_meeting_artifacts"] = meeting_trash_purged["artifacts"]
    counts["failed_meeting_purge_keys"] = meeting_trash_purged.get("failed_keys", 0)
    counts["deleted_trashed_account_skills"] = skill_trash_purged["skills"]
    counts["deleted_account_skill_versions"] = skill_trash_purged["versions"]
    counts["deleted_account_skill_usage"] = skill_trash_purged["usage"]
    counts["deleted_account_skill_proposals"] = skill_trash_purged["proposals"]
    counts["failed_account_skill_purge_keys"] = skill_trash_purged.get("failed_keys", 0)
    counts["deleted_pdfmd_jobs"] = pdfmd_purged["jobs"]
    counts["deleted_pdfmd_items"] = pdfmd_purged["items"]
    counts["failed_pdfmd_purges"] = pdfmd_purged["failed"]
    counts["deleted_trashed_outputs"] = output_trash_purged["outputs"]
    counts["failed_output_purge_keys"] = output_trash_purged.get("failed_keys", 0)
    counts["orphan_attachments_found"] = orphan_purged.get("found", 0)
    counts["orphan_attachment_bytes_found"] = orphan_purged.get("found_bytes", 0)
    counts["deleted_orphan_attachments"] = orphan_purged.get("deleted", 0)
    counts["deleted_orphan_attachment_bytes"] = orphan_purged.get("deleted_bytes", 0)
    counts["failed_orphan_attachment_keys"] = orphan_purged.get("failed_keys", 0)
    counts["deleted_empty_conversations"] = empty_purged.get("conversations", 0)
    detail = json.dumps(counts, sort_keys=True, separators=(",", ":"))
    mode = "dry_run" if dry_run else "ok"
    return f"{STATUS_PREFIX}{mode} detail={detail}"


def run_once(environ: dict[str, str] | None = None, *, dry_run: bool = False) -> str:
    """Evaluate one purge pass and return the stable status line.

    The entry condition matches ``app.local_cron`` exactly: this is a host
    timer command, so it refuses to run outside an explicit CPython host entry
    and states the reason instead of pretending to have run.
    """
    env = os.environ if environ is None else environ
    try:
        _entry_mode(env)
    except Exception as exc:
        # A missing host flag is a bounded state, not a traceback on the
        # timer's stdout and never a claimed purge.
        log_swallowed_failure(
            _LOG, event="expired_purge", stage="run_once", exc=exc)
        return STATUS_PREFIX + "SKIPPED reason=cpython_host_entry_required"
    try:
        return asyncio.run(_run_once_async(env, dry_run=dry_run))
    except sqlite3.OperationalError:
        return STATUS_PREFIX + "STORAGE_ERROR reason=database_unavailable"
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="expired_purge", stage="run_once", exc=exc)
        return STATUS_PREFIX + "ERROR reason=purge_failed"


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    dry_run = "--dry-run" in args
    remaining = [item for item in args if item != "--dry-run"]
    if remaining not in ([], ["--once"]):
        print(STATUS_PREFIX + "INVALID_ARGUMENT", flush=True)
        return 2
    status = run_once(dry_run=dry_run)
    print(status, flush=True)
    # The timer reads the exit status, not the line: 11-03 a pass that failed
    # left the oneshot Result=success because this always returned 0.
    if status.startswith(STATUS_PREFIX + "ok ") or status.startswith(
        STATUS_PREFIX + "dry_run "
    ):
        return 0
    if status.startswith(STATUS_PREFIX + "ERROR") or status.startswith(
        STATUS_PREFIX + "STORAGE_ERROR"
    ):
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
