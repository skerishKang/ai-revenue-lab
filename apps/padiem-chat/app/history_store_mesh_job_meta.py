"""#9098 — D1 background/job-tracking metadata for mesh dispatch.

The queue store keeps this beside the dispatch row in `queue_background_dispatch`
and reads it back through `get_pc_output_dispatch_for_owner`. The D1 store had no
equivalent, so a job-tracked read/command that forwards `background`/
`job_operation` failed with a `TypeError` that surfaced as
`oracle_mesh_dispatch_unavailable`. This mixin keeps the same shape on D1:
`create_oracle_mesh_dispatch` stores the operation in `dispatch_job_meta`
(migration 146) and `get_pc_output_dispatch_for_owner` reads it back, so a
`job_id` continuation reconstructs the exact request. It adds no second
execution authority — the dispatch row itself is still the sole one.

Kept out of `history_store_mesh.py` on purpose: that module is held under its own
file-size cap and a fixed own-method count by 7813 guards.
"""
from __future__ import annotations

import json
import logging
from typing import Any

from .history_errors import HistoryError
from .history_mesh_in_flight import owner_in_flight
from .history_rows import _tagged
from .pc_run_dispatch_guard import (
    closed_dispatch_row, discard_closed_dispatch, retained_receipt_exists, run_ended,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)


#: The server-built job operations a dispatch may carry. Only a known shape is
#: serialized so a later continuation reconstructs exactly what was started.
_JOB_OPERATION_OPS = frozenset({
    "read", "list", "read_chunk", "search", "session",
    "write", "edit", "move", "delete", "mkdir", "browser_act", "shell",
})
_JOB_OPERATION_JSON_MAX = 4_000  # tier-limit-keep: 4 one job-operation JSON stays a small row-sized value


def _job_operation_json(operation: dict[str, Any] | None) -> str | None:
    if operation is None:
        return None
    if not isinstance(operation, dict):
        raise HistoryError("job operation must be an object")
    if operation.get("op") not in _JOB_OPERATION_OPS:
        raise HistoryError("job operation kind is not allowed")
    if "path" in operation:
        path = operation["path"]
        if not isinstance(path, str) or not path or any(ord(ch) < 32 for ch in path):
            raise HistoryError("job operation path is invalid")
    encoded = json.dumps(operation, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    if len(encoded) > _JOB_OPERATION_JSON_MAX:
        raise HistoryError("job operation is too large")
    return encoded


class JobMetaStore:
    """D1 job/background metadata, mirroring the queue store's separate table."""

    async def create_oracle_mesh_dispatch(
        self, *, background: bool = False,
        job_operation: dict[str, Any] | None = None, **arguments: Any,
    ) -> dict[str, Any]:
        if type(background) is not bool:
            raise HistoryError("background must be a boolean")
        operation_json = _job_operation_json(job_operation)
        guarded = getattr(self, "run_ownership", None) is None
        ended = guarded and await self._run_is_ended(
            arguments.get("user_id"), arguments.get("run_id"))
        if ended and not await retained_receipt_exists(self, arguments):
            return closed_dispatch_row(arguments, background=background)
        row = await super().create_oracle_mesh_dispatch(**arguments)
        if guarded and await self._run_is_ended(arguments.get("user_id"), arguments.get("run_id")):
            if await discard_closed_dispatch(
                    self, row, user_id=arguments.get("user_id"), run_id=arguments.get("run_id")):
                return closed_dispatch_row(
                    arguments, dispatch_id=row["dispatch_id"], background=background)
            if arguments.get("retain_shell_receipt") is True or arguments.get("retain_file_receipt") is True:
                if background:
                    return {**row, "background": True}
                return row
            if row.get("state") == "pending" and row.get("nonce_sha256") is None:
                return closed_dispatch_row(
                    arguments, dispatch_id=row.get("dispatch_id"), background=background)
        await self._stage_job_meta(row["dispatch_id"], background, operation_json)
        if background:
            return {**row, "background": True}
        return row

    async def _run_is_ended(self, user_id: Any, run_id: Any) -> bool:
        if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
            return False
        try:
            row = await self._first(
                "SELECT status FROM claw_run_history WHERE run_id=? AND user_id=?",
                run_id, user_id,
            )
        except Exception as exc:
            log_swallowed_failure(
                _LOG, event="history_store_mesh_job_meta",
                stage="run_is_ended", exc=exc)
            return False
        return run_ended(row)

    async def _stage_job_meta(
        self, dispatch_id: str, background: bool, operation_json: str | None
    ) -> None:
        if not background and operation_json is None:
            return
        await self._run(
            "INSERT OR REPLACE INTO dispatch_job_meta(dispatch_id, background, job_operation_json) "
            "VALUES (?, ?, ?)",
            dispatch_id, 1 if background else 0, operation_json,
        )

    async def get_pc_output_dispatch_for_owner(
        self, *, user_id: str, dispatch_id: str
    ) -> dict[str, Any] | None:
        """One job/background dispatch for its owner, with its operation.

        A row without metadata (legacy, or a plain non-job dispatch) reads as no
        job operation, exactly like the queue store's projection.
        """
        if not isinstance(user_id, str) or not user_id:
            return None
        if not isinstance(dispatch_id, str) or not dispatch_id:
            return None
        row = await self._first(
            "SELECT d.dispatch_id, d.user_id, d.run_id, d.kind, d.device_id, "
            "d.tool_request_ref, d.state, d.termination, d.exit_code, d.claimed_until, "
            "COALESCE(m.background, 0) AS background, m.job_operation_json AS job_operation_json "
            "FROM oracle_mesh_dispatch AS d "
            "LEFT JOIN dispatch_job_meta AS m ON m.dispatch_id = d.dispatch_id "
            "WHERE d.dispatch_id=? AND d.user_id=?",
            dispatch_id, user_id,
        )
        if row is None:
            return None
        data = dict(row)
        raw = data.pop("job_operation_json", None)
        data["background"] = bool(data.get("background"))
        try:
            data["job_operation"] = json.loads(raw) if raw else None
        except (TypeError, ValueError):
            data["job_operation"] = None
        return _tagged(data)

    async def oracle_mesh_owner_in_flight(self, *, user_id: str) -> dict[str, Any]:
        """One owner's unfinished dispatches, by the lane's own columns (SELECT only)."""
        return await owner_in_flight(self._all, user_id)
