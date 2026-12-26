"""Empty what the queue keeps about the PC work of a conversation that was deleted for good.

The Chat host names the runs of one owner. For each run whose work is over, the command
text, the paths and the results go; the dispatch row itself stays, because its presence
refuses a replay (the rule account deletion follows, see pc_account_data_cleanup). A file
on the member's PC is never touched.

A run with work still open is left exactly as it is and named in ``waiting``, so the Chat
host asks again later. Work is open while its result is not in and its deadline or its
lease has not passed, or while a finished job's result was not handed over yet. Files go
before rows: a stop halfway leaves the rows that find them, and asking again finishes it.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from app.history import _now_iso
from padiem_ai_core.pc_background import delete_finished_background_jobs

from pc_account_data_cleanup import _CONTENT_FREE_OPERATIONS
from pc_search_cursor_store import _SEARCH_ID_ROW

RUN_RECORD_METHODS = frozenset({"forget_run_records"})

_OPEN = (
    "state NOT IN ('done','failed') "
    "AND (expires_at>? OR (claimed_until IS NOT NULL AND claimed_until>?))"
)
_IDS = "dispatch_id IN (SELECT value FROM json_each(?))"


def _reference(value):
    return isinstance(value, str) and value != ""


class PcRunRecordsStore:
    def __init__(self, database, *, background_jobs_directory, pc_output_store, helper_report_store):
        self.db = database
        self.background_jobs_directory = (
            Path(background_jobs_directory) if background_jobs_directory else None)
        self.pc_output_store = pc_output_store
        self.helper_report_store = helper_report_store

    async def forget_run_records(self, *, user_id, run_ids):
        """``{"cleared": [run ids], "waiting": [run ids]}``; every named run is in one of them."""
        # The door's own request size is what bounds the list.
        if not _reference(user_id) or not isinstance(run_ids, list) or not all(map(_reference, run_ids)):
            raise ValueError("invalid run list")
        if self.background_jobs_directory is None:
            raise RuntimeError("shared background jobs directory is not configured")
        now = _now_iso()
        rows = await self.db.prepare(
            "SELECT dispatch_id, run_id, CASE WHEN " + _OPEN + " THEN 1 ELSE 0 END AS open "
            "FROM oracle_mesh_dispatch WHERE user_id=? AND run_id IN (SELECT value FROM json_each(?))"
        ).bind(now, now, user_id, json.dumps(run_ids)).all()
        jobs: dict[str, list[str]] = {}
        for row in rows:
            jobs.setdefault(row["run_id"], []).append(row["dispatch_id"])
        waiting = {row["run_id"] for row in rows if row["open"]}
        ended = [job for run, ids in jobs.items() if run not in waiting for job in ids]
        held = await asyncio.to_thread(
            delete_finished_background_jobs, self.background_jobs_directory, user_id, ended)
        waiting |= {run for run, ids in jobs.items() if held & set(ids)}
        ended_runs = [run for run in jobs if run not in waiting]
        ended = [job for run in ended_runs for job in jobs[run]]
        if ended:
            await asyncio.to_thread(self.pc_output_store.forget_runs, user_id, ended_runs)
            if self.helper_report_store is not None:
                await self.helper_report_store.forget(ended)
            await self.db.batch(self._statements(user_id, json.dumps(ended)))
        return {"cleared": [run for run in run_ids if run not in waiting], "waiting": sorted(waiting)}

    def _statements(self, user_id, ids):
        kinds = ",".join("?" * len(_CONTENT_FREE_OPERATIONS))
        # +user_id keeps the member guard but stops SQLite choosing the user_id index, so the lookup follows dispatch_id.
        calls = ("SELECT tool_call_ref FROM oracle_mesh_dispatch "
                 "WHERE tool_call_ref IS NOT NULL AND +user_id=? AND " + _IDS)
        return [
            self.db.prepare(sql).bind(*values) for sql, values in (
                ("DELETE FROM pc_search_cursor WHERE user_id=? AND tool_call_ref IN (" + calls
                 + " UNION ALL SELECT tool_call_ref || ? FROM (" + calls + "))",
                 (user_id, user_id, ids, _SEARCH_ID_ROW, user_id, ids)),
                ("DELETE FROM oracle_mesh_page_result WHERE " + _IDS, (ids,)),
                ("UPDATE queue_background_dispatch SET job_operation_json=NULL WHERE " + _IDS
                 + " AND job_operation_json IS NOT NULL"
                 " AND json_extract(job_operation_json,'$.op') NOT IN (" + kinds + ")",
                 (ids, *_CONTENT_FREE_OPERATIONS)),
                ("UPDATE oracle_mesh_result_attempts SET command_text=NULL WHERE " + _IDS, (ids,)),
                # Never handed out and past its deadline: it ends here, so no poll offers it.
                ("UPDATE oracle_mesh_dispatch SET state='failed', termination='cancelled' "
                 "WHERE user_id=? AND state='pending' AND nonce_sha256 IS NULL AND " + _IDS, (user_id, ids)),
                ("UPDATE oracle_mesh_dispatch SET command_text=NULL, path_relative='deleted', "
                 "file_path='deleted', evidence_ref=NULL WHERE +user_id=? AND " + _IDS, (user_id, ids)),
            )
        ]
