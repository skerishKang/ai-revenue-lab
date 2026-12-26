"""Ask the PC queue to let go of what a permanently deleted conversation had a PC do.

The command text, paths and results of PC work live in the queue service. Deleting the
conversation does not wait for that service: the delete commits here first and leaves a
mark on each run (``PC_RECORDS_PENDING``). This pass asks the queue about the marked runs
and takes the mark off the ones it emptied.

It runs right after a member's delete and again in the daily purge. A queue that is down,
or one from before this call existed, changes nothing here: the mark stays and the next
daily pass asks again. So does work still open on the PC. Asking twice is harmless.

A run nobody marked is never asked about, so what earlier deletions left stays as it is.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from .conversation_purge import DEFAULT_BATCH
from .history_run_summary import PC_RECORDS_PENDING
from .history_text import _iso
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

#: A run that says it is working may still send the PC another command. One that has said
#: so for a day without a change was abandoned.
_QUIET = timedelta(days=1)

_SELECT = (
    "SELECT id, user_id, run_id FROM claw_run_history WHERE " + PC_RECORDS_PENDING
    + " AND id>? AND (?='' OR user_id=?) "
    "AND (status NOT IN ('pending','running','waiting_approval') OR updated_at<?) "
    "ORDER BY id LIMIT ?"
)
_DONE = (
    "UPDATE claw_run_history SET title=substr(title,1,length(title)-1) "
    "WHERE user_id=? AND " + PC_RECORDS_PENDING
    + " AND run_id IN (SELECT value FROM json_each(?))"
)


async def clear_purged_pc_records(
    binding: Any, client: Any, *, user_id: str = "", now: datetime | None = None,
) -> dict[str, int]:
    """One pass over the marked runs, of one owner or of all. Never raises for the queue."""

    counts = {"cleared": 0, "waiting": 0, "unreachable": 0}
    quiet_before = _iso((now or datetime.now(timezone.utc)) - _QUIET)
    after = ""
    while True:
        result = await binding.prepare(_SELECT).bind(
            after, user_id, user_id, quiet_before, DEFAULT_BATCH).run()
        rows = list(result.get("results") or [])
        owners: dict[str, list[str]] = {}
        for row in rows:
            owners.setdefault(row["user_id"], []).append(row["run_id"])
        for owner, run_ids in owners.items():
            try:
                answer = await client.call("forget_run_records", user_id=owner, run_ids=run_ids)
                cleared = [run for run in answer["cleared"] if run in run_ids]
            except Exception as exc:
                log_swallowed_failure(
                    _LOG, event="purged_conversation_pc_records", stage="forget_run_records", exc=exc)
                counts["unreachable"] = 1
                return counts
            if cleared:
                await binding.prepare(_DONE).bind(owner, json.dumps(cleared)).run()
            counts["cleared"] += len(cleared)
            counts["waiting"] += len(run_ids) - len(cleared)
        if len(rows) < DEFAULT_BATCH:
            return counts
        after = rows[-1]["id"]


def clear_after_delete(store: Any, user_id: str) -> Any:
    """What a delete route runs once its answer is sent, or None without a queue."""

    clear = getattr(store, "clear_purged_pc_records", None)
    if not callable(clear):
        return None
    from starlette.background import BackgroundTask

    return BackgroundTask(clear, user_id=user_id)


async def run_daily(binding: Any) -> dict[str, int]:
    """The daily purge's pass, with the queue client this host is set up with."""

    from .local_cpython import _queue_env
    from .queue_store_proxy import build_queue_client

    client = build_queue_client(_queue_env())
    if client is None:
        return {}
    try:
        return await clear_purged_pc_records(binding, client)
    finally:
        await client.aclose()


__all__ = ["clear_after_delete", "clear_purged_pc_records", "run_daily"]
