"""An ended conversation run never starts PC work.

A Chat run that has already ended must not create a new PC dispatch, and a
dispatch that is still waiting in the queue when its run ends must not be
handed to a PC.  This module owns the shared shape of that closed row, the
D1-side store guard and the terminal-run hook that notifies the queue.

The row shape is the one the Engine already understands for work that was not
started: ``state='failed'`` with ``termination='skipped_turn_ended'``.  It is
not a refusal error and it carries no command result, because nothing ran.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
import uuid

from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

RUN_ENDED_STATUSES = frozenset({"completed", "failed", "cancelled", "timed_out"})
SKIPPED_TURN_ENDED = "skipped_turn_ended"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def run_ended(run_row: Any) -> bool:
    """True when the conversation run behind a dispatch is already terminal."""
    return isinstance(run_row, dict) and run_row.get("status") in RUN_ENDED_STATUSES


def closed_expiry() -> str:
    from .oracle_mesh_contract import _DISPATCH_TTL

    return (datetime.now(timezone.utc) + _DISPATCH_TTL).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def closed_dispatch_row(arguments: dict[str, Any], *, dispatch_id: str | None = None,
                        background: bool = False) -> dict[str, Any]:
    """The closed-row answer in the normal dispatch projection shape."""
    now = _now()
    row = {
        "dispatch_id": dispatch_id or ("dsp_" + uuid.uuid4().hex),
        "user_id": arguments.get("user_id"),
        "run_id": arguments.get("run_id"),
        "command_id": arguments.get("command_id"),
        "tool_request_ref": arguments.get("tool_request_ref"),
        "request_id": arguments.get("request_id"),
        "revision_ref": arguments.get("revision_ref"),
        "evidence_ref": arguments.get("evidence_ref"),
        "request_fingerprint": arguments.get("request_fingerprint"),
        "account_ref": arguments.get("account_ref"),
        "workspace_ref": arguments.get("workspace_ref"),
        "device_id": arguments.get("device_id"),
        "binding_ref": arguments.get("binding_ref"),
        "node_ref": arguments.get("node_ref"),
        "root_ref": arguments.get("root_ref"),
        "path_relative": arguments.get("path_relative"),
        "file_path": arguments.get("file_path"),
        "kind": arguments.get("kind", "read"),
        "command_text": arguments.get("command_text"),
        "nonce_sha256": None,
        "state": "failed",
        "termination": SKIPPED_TURN_ENDED,
        "exit_code": None,
        "result_sha256": None,
        "result_bytes": None,
        "expires_at": arguments.get("expires_at") or closed_expiry(),
        "created_at": now,
        "user_mode": 1 if arguments.get("user_mode") is True else 0,
    }
    if arguments.get("share_roots"):
        row["share_roots"] = list(arguments["share_roots"])
    if background:
        row["background"] = True
        row["owner_ref"] = arguments.get("user_id")
    return row


async def run_ended_in(store: Any, *, user_id: Any, run_id: Any) -> bool:
    """Read the run row where conversation rows live, without raising."""
    reader = getattr(store, "get_claw_run", None)
    if not callable(reader) or not user_id or not run_id:
        return False
    try:
        row = await reader(user_id, run_id)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_run_dispatch_guard", stage="run_ended_in", exc=exc)
        return False
    return run_ended(row)


async def retained_receipt_exists(store: Any, arguments: dict[str, Any]) -> bool:
    """True when a keyed retry already has its retained dispatch row to return."""
    if (arguments.get("retain_shell_receipt") is not True
            and arguments.get("retain_file_receipt") is not True):
        return False
    user_id = arguments.get("user_id")
    run_id = arguments.get("run_id")
    if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
        return False
    first = getattr(store, "_first", None)
    if not callable(first):
        return False
    try:
        row = await first(
            "SELECT dispatch_id FROM oracle_mesh_dispatch "
            "WHERE user_id=? AND run_id=? AND tool_call_ref IS NULL",
            user_id, run_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_run_dispatch_guard",
            stage="retained_receipt_exists", exc=exc)
        return False
    return row is not None


async def settle_d1_ended_run(store: Any, *, user_id: Any, run_id: Any) -> int:
    """Close the unclaimed D1 dispatch rows of an ended run (none were sent)."""
    if not isinstance(user_id, str) or not user_id or not isinstance(run_id, str) or not run_id:
        return 0
    try:
        result = await store._run(
            "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
            "WHERE user_id=? AND run_id=? AND state='pending' AND nonce_sha256 IS NULL",
            SKIPPED_TURN_ENDED, user_id, run_id,
        )
    except Exception:
        logging.getLogger(__name__).warning("pc_run_end_d1_settle_deferred")
        return 0
    from .history_rows import _changed_rows
    return _changed_rows(result)


async def settle_if_run_ended(store: Any, *, user_id: Any, run_id: Any) -> int:
    """Read the run row after a store change and close waiting work only if it ended."""
    if not await run_ended_in(store, user_id=user_id, run_id=run_id):
        return 0
    return await settle_d1_ended_run(store, user_id=user_id, run_id=run_id)


async def discard_closed_dispatch(store: Any, row: dict[str, Any], *, user_id: str,
                                  run_id: str) -> bool:
    """Close a row only if it is still unclaimed; a claimed row is left untouched."""
    if row.get("state") != "pending" or row.get("nonce_sha256") is not None:
        return False
    try:
        result = await store._run(
            "UPDATE oracle_mesh_dispatch SET state='failed', termination=? "
            "WHERE dispatch_id=? AND user_id=? AND run_id=? "
            "AND state='pending' AND nonce_sha256 IS NULL",
            SKIPPED_TURN_ENDED, row["dispatch_id"], user_id, run_id,
        )
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="pc_run_dispatch_guard",
            stage="discard_closed_dispatch", exc=exc)
        return False
    from .history_rows import _changed_rows
    return _changed_rows(result) == 1


async def notify_queue_run_ended(client: Any, *, user_id: Any, run_id: Any) -> None:
    """Tell the queue that this run ended; a failed notice is deferred, not fatal."""
    call = getattr(client, "call", None)
    if not callable(call) or not user_id or not run_id:
        return
    try:
        await call(
            "settle_oracle_mesh_dispatches_for_ended_run",
            user_id=user_id, run_id=run_id,
        )
    except Exception:
        logging.getLogger(__name__).warning("pc_run_end_queue_settle_deferred")


async def notify_queue_if_run_ended(store: Any, client: Any, *, user_id: Any, run_id: Any) -> None:
    """Read the run row after a store change; tell the queue only if it ended."""
    if not await run_ended_in(store, user_id=user_id, run_id=run_id):
        return
    await notify_queue_run_ended(client, user_id=user_id, run_id=run_id)


def _positional_argument(args: tuple[Any, ...], index: int) -> Any:
    try:
        return args[index]
    except IndexError:
        return None


def run_update_identity(args: tuple[Any, ...], kwargs: dict[str, Any]):
    user_id = kwargs["user_id"] if "user_id" in kwargs else _positional_argument(args, 0)
    run_id = kwargs["run_id"] if "run_id" in kwargs else _positional_argument(args, 1)
    status = kwargs["status"] if "status" in kwargs else _positional_argument(args, 2)
    return user_id, run_id, status
