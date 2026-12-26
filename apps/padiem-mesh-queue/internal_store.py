"""#5881 follow-on — the one internal call the 컴2 queue answers for the Chat Worker.

The Chat Worker keeps owning sessions, auth, the conversation rows and R2. What it must
stop owning is the PC-lane state — `oracle_mesh_dispatch`, `mesh_device_presence` and the
pairing directory — because those are the tables the executor claims against, and the
Cloudflare Python runtime cannot serve them reliably (measured: 9 `NoGilError` exceptions
and 3 CPU-limit kills in a 180-second window, all of it on the poll).

One endpoint instead of thirty: a name from the allowlist below is looked up on the REAL
store object and awaited with the arguments as keyword values. No rule is re-implemented
on the Chat side, which was the condition for moving this at all. Names outside the
list are refused before anything is read, and neither the arguments nor their contents
ever reach a log or an error body.
"""
from __future__ import annotations

import hashlib
from datetime import date, datetime
import re
import json
import time
from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse

from app.held_request import CallerGone, answer_while_connected

INTERNAL_STORE_PATH = "/internal/store"
QUEUE_SERVICE_SECRET_HEADER = "X-Padiem-Queue-Secret"
# 2026-11-02 한도 감사 "바로 바꿔도 되는 것" 2번: 21MB PC 출력 = 21파트 → 3파트.
# 큐가 큰 본문을 "받을 수 있게" 되는 것뿐 — 기존 1MB 파트 발신자는 그대로 동작(하위호환).
MAX_INTERNAL_BODY_BYTES = 8_000_000
MAX_METHOD_NAME_CHARS = 64

#: Arguments the store takes as a real instant. JSON has no datetime, and every one of
#: these already arrives as the same ISO `...Z` text the stores write into their columns,
#: so the boundary parses it and nothing else changes.
#:
#: This set is complete only while it names every datetime-typed argument of every
#: allowlisted method, and that is a rule a name can silently stop satisfying: on the
#: 2026-10-30 cutover attempt `received_at` was missing, so the presence beat arrived as
#: text, `_stamp()` refused it as "trusted aware receipt time required", and every write
#: answered 502 in 0 ms — reads and the secret kept working, which is exactly what made it
#: look like a broken database. `test_queue_store_boundary` derives this list from the
#: stores' own signatures, so the next argument added without a name here fails CI.
MOMENT_ARGUMENTS = frozenset({"now", "issued_at", "received_at"})

#: The dispatch rows the queue owns. Result *content* is deliberately absent: the
#: over-budget original lives in private R2 and the delivered answer lives in the
#: conversation, both of which stay with the Chat Worker.
DISPATCH_METHODS = frozenset({
    "get_pc_output_dispatch_for_owner",
    "list_recent_pc_command_dispatches",
    "page_recent_pc_command_dispatches",
    "claim_oracle_mesh_dispatch",
    "cancel_oracle_mesh_dispatches_for_run",
    "consume_oracle_mesh_dispatch",
    "supports_oracle_mesh_image_receipts",
    "consume_oracle_mesh_image_receipt",
    "create_oracle_mesh_dispatch",
    "finish_oracle_mesh_dispatch",
    "fail_unconfirmed_pending_dispatch",
    "get_oracle_mesh_dispatch_for_owner",
    "wait_oracle_mesh_dispatch_for_owner",
    "mark_oracle_mesh_store_failed",
    "oldest_pending_oracle_mesh_dispatch",
    "oracle_mesh_dispatch_cancellation",
    "oracle_mesh_node_live_claims",
    "record_oracle_mesh_first_result",
    "renew_oracle_mesh_claim",
    # Reads the conversation side needs when the dispatch rows live here: the pin an
    # original store checks, the terminal receipt of a run, and the run's open commands.
    # They read only the tables the queue owns, and they answer for one named owner.
    "get_oracle_mesh_dispatch_pin",
    "get_oracle_mesh_run_correlation",
    "get_oracle_mesh_run_command",
    "get_oracle_mesh_run_open_state",
    "oracle_mesh_lane_status",
    # One owner's command line on one PC, for the job status the owner reads. SELECT only.
    "oracle_mesh_device_line",
    "oracle_mesh_run_line",
    # One owner's unfinished dispatches, for the Chat host's retention pass. SELECT only.
    "oracle_mesh_owner_in_flight",
})

#: The whole pairing directory, so every browser path reads one authority (#5573).
PAIRING_METHODS = frozenset({
    # #7563: the claim's durable failure meter travels the same proxy path.
    "claim_failure_counts",
    "record_claim_failure",
    "adopt_link",
    "approve_root",
    "approve_share_candidate",
    "seed_share_candidates",
    "seed_reported_share_candidates",
    "claim",
    "complete_claim_from_observation",
    "delete_account_pc_data",
    "consume",
    "device_scope",
    "drive_roots_for_node",
    "issue_code",
    "link_for",
    "list_codes",
    "list_links",
    "links_for_owner",
    "pause_link",
    "peek_pairing_code",
    "seal_install_ticket",
    "open_install_ticket",
    "seal_direct_migration_ticket",
    "claim_direct_migration",
    "start_direct_handoff",
    "direct_handoff_output",
    "direct_handoff_finish",
    "redeem_code",
    "reissue_install_token",
    "resolve_account_ref",
    "resume_link",
    "revoke_install_token",
    "revoke_link",
    "revoke_root",
    "set_link_label",
    # #7147/#7153: the managed(contract) mark — mirrors the chat-side proxy
    # allowlist so the queue path carries the whole pairing surface.
    "is_managed_link",
    "list_active_device_ids",
    "load_helper_rollout",
    "save_helper_rollout",
    "list_managed_device_ids",
    "managed_owner_for_device",
    "resolve_helper_rollout_device",
    "list_helper_update_preferences",
    "set_helper_update_preference",
    "managed_state",
    "set_managed",
})

PRESENCE_METHODS = frozenset({"upsert", "load"})
#: The owners the presence beat marked for the Chat host to ensure (#261201).
CONTEXT_MARK_METHODS = frozenset({"take_connector_context_owners"})
#: #6460 step 2 — typed text travels once and is never written to the row.
DESKTOP_TEXT_METHODS = frozenset({"deposit_desktop_text", "take_desktop_text"})
DRIVE_METHODS = frozenset({
    "upsert_drives", "load_drives",
    # A person asked for a PC's drives; the executor reads the list of asked-for PCs.
    "request_drive_refresh", "requested_drive_devices",
    # A reader needs a PC's helper report; the executor reads the list of PCs waited on.
    "request_helper_refresh", "requested_helper_devices",
    # #7987: the helper readiness kept beside the drive snapshot.
    "upsert_helper_ready", "load_helper_ready", "load_rollout_outcomes",
    "load_updater_registration", "reserve_updater_registration", "record_updater_registration",
})

_NO_STORE = {"Cache-Control": "no-store"}

#: Whether one line is printed per call on this door. The 2026-10-30 cutover attempt
#: could not say whether the Chat Worker's calls reached this process at all: uvicorn is
#: deliberately quiet, the refusal path is a normal response, and nothing in the queue
#: wrote a row - so "blocked at the edge", "refused here" and "answered 200 and disliked"
#: left exactly the same trace, which is none. `refusals` prints the non-2xx answers only
#: (a healthy lane prints nothing), `all` is for a bounded window during a switch.
#: Default `off` is the behaviour every deployment has run with.
LOG_OFF = "off"
LOG_REFUSALS = "refusals"
LOG_ALL = "all"
LOG_MODES = frozenset({LOG_OFF, LOG_REFUSALS, LOG_ALL})

#: #9588: the read lane's steps always leave one line. A pc_shell_read walks
#: pairing -> dispatch rows -> helper page -> stored output -> finish on this
#: door; when the switch above is off (the deployment default) none of that
#: arrival was visible queue-side, so a read that never arrived and a read the
#: door itself stalled looked identical from Chat. These names print even
#: under LOG_OFF; every other name keeps the switch's behaviour exactly.
READ_PATH_METHODS = frozenset({
    "link_for",
    "get_pc_output_dispatch_for_owner",
    "get_oracle_mesh_dispatch_for_owner",
    "wait_oracle_mesh_dispatch_for_owner",
    "get_oracle_mesh_dispatch_pin",
    "get_oracle_mesh_run_command",
    "consume_oracle_mesh_dispatch",
    "finish_oracle_mesh_dispatch",
    "oracle_mesh_device_line",
    "read_helper_shell_page",
    "read_pc_output",
    "begin_pc_output",
    "append_pc_output",
    "append_pc_output_parts",
    "finish_pc_output",
})


def log_mode(value: Any) -> str:
    """The switch, read the way every other queue switch is read: unknown is `off`."""

    text = value.strip().lower() if isinstance(value, str) else ""
    return text if text in LOG_MODES else LOG_OFF


def log_line(path: str, rpc: str, status: int, elapsed_ms: int, proof: str, run_hash: str = "none", dispatch_id: str = "none") -> str:
    """One line with fixed bounded fields, no spaces inside a value.

    This is the whole surface. The secret, raw headers, the body, every argument (one of
    which can name a customer's path), the caller's address and the method name when it
    was not ours are all absent by construction: `rpc` is only ever filled from the
    allowlist, and an unknown name stays `none`.
    """
    return "MESH_QUEUE_REQUEST path=%s rpc=%s status=%d ms=%d proof=%s run_hash=%s dispatch_id=%s" % (
        path, rpc, status, elapsed_ms, proof, run_hash, dispatch_id)

__all__ = [
    "CONTEXT_MARK_METHODS", "DESKTOP_TEXT_METHODS", "DISPATCH_METHODS", "DRIVE_METHODS", "MOMENT_ARGUMENTS",
    "INTERNAL_STORE_PATH", "PAIRING_METHODS", "READ_PATH_METHODS",
    "PRESENCE_METHODS", "QUEUE_SERVICE_SECRET_HEADER", "STORE_FAILURE_CLASSES",
    "STORE_FAILURE_PREFIX", "TXN_RECOVERY_PREFIX", "make_internal_handler",
]


#: The door's other two line kinds. Each has a fixed shape and each appears only when the
#: door had to do something it should not have had to do, so `grep -c` on either name is a
#: count of surprises. Neither touches the five-field request line.
TXN_RECOVERY_PREFIX = "MESH_QUEUE_TXN_RECOVERED"
STORE_FAILURE_PREFIX = "MESH_QUEUE_STORE_FAILURE"

#: A store exception's *class name* is ours to print; its text is not — that text can carry
#: the customer path or the value that was rejected. Anything outside this list is printed
#: as `other`, so the label can never become a channel for caller-controlled content.
STORE_FAILURE_CLASSES = frozenset({
    "HistoryError", "MeshDevicePresenceStoreError", "MeshDeviceDriveStoreError", "PcPairingError",
    "IntegrityError", "OperationalError", "ProgrammingError", "DataError",
})


def _error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"ok": False, "error": {"code": code}},
                        status_code=status, headers=_NO_STORE)


def _failure_label(exc: BaseException) -> str:
    return type(exc).__name__ if type(exc).__name__ in STORE_FAILURE_CLASSES else "other"


def _release_transaction(state: Any, facts: dict[str, str]) -> None:
    """Close a transaction the door did not open, before serving a call.

    One connection serves the whole process, so anything that leaves a `BEGIN` open poisons
    every later write for the life of the process - a call cancelled inside `batch()` was
    the route by which that happens. `batch()` no longer leaks it; this is the net under the
    door. It gets its own line kind because a queue that had to clean up after itself should
    not look ordinary in the request log.
    """

    database = getattr(state, "queue_database", None)
    connection = getattr(database, "connection", None)
    if connection is None or not getattr(connection, "in_transaction", False):
        return
    facts["txn"] = "rolled_back"
    try:
        connection.rollback()
    except Exception:
        facts["txn"] = "stuck"


def _json_safe(value: Any) -> tuple[bool, Any]:
    """Return a JSON-serializable copy of the store's answer.

    Instants become the ISO text the client's ``_wire`` parses back — the same
    boundary conversion in the other direction (#7133 후속: ``set_managed``
    returns the mark's moment, which JSON cannot carry as a datetime).
    """

    if isinstance(value, datetime):
        return True, value.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    if isinstance(value, date):
        return True, value.isoformat()
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            safe, decoded = _json_safe(item)
            if not safe:
                return False, None
            out[key] = decoded
        return True, out
    if isinstance(value, (list, tuple)):
        out = []
        for item in value:
            safe, decoded = _json_safe(item)
            if not safe:
                return False, None
            out.append(decoded)
        return True, out
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False, None
    return True, value


def make_internal_handler(*, state: Any, service_secret: str,
                          resolvers: dict[str, Callable[[Any], Any]],
                          request_log: str = LOG_OFF) -> Callable:
    """Build the handler bound to one assembled app state.

    `resolvers` maps an allowlisted method name to the function that finds its object on
    the app state, so a name can never reach an object the queue did not declare.
    `request_log` decides whether the door says it was knocked on (see `LOG_MODES`).
    """

    if not isinstance(service_secret, str) or not 16 <= len(service_secret) <= 256:
        raise ValueError("the queue service secret is required")
    mode = log_mode(request_log)

    async def handle(request: Request) -> JSONResponse:
        started = time.monotonic()
        facts = {"rpc": "none", "proof": "absent", "fail": "none", "txn": "none"}
        response = await _answered(request, facts)
        # Accept bounded correlation only from the authenticated internal caller.
        run_hash = dispatch_id = "none"
        if facts["proof"] == "ok":
            candidate = request.headers.get("X-Padiem-PC-Run-Hash", "")
            if re.fullmatch(r"[0-9a-f]{16}", candidate):
                run_hash = candidate
            candidate = request.headers.get("X-Padiem-PC-Dispatch-ID", "")
            if re.fullmatch(r"dsp_[0-9a-f]{32}", candidate):
                dispatch_id = candidate
        if facts["rpc"] in READ_PATH_METHODS or (
                mode != LOG_OFF and (mode == LOG_ALL or response.status_code >= 400)):
            print(log_line(INTERNAL_STORE_PATH, facts["rpc"], response.status_code,
                           int((time.monotonic() - started) * 1000), facts["proof"], run_hash, dispatch_id),
                  flush=True)
            if facts["fail"] != "none":
                print("%s path=%s rpc=%s fail=%s run_hash=%s dispatch_id=%s" % (
                    STORE_FAILURE_PREFIX, INTERNAL_STORE_PATH, facts["rpc"], facts["fail"], run_hash, dispatch_id),
                    flush=True)
        if mode != LOG_OFF and facts["txn"] != "none":
            # Printed even when the call answered 200: the door had to repair the
            # connection to get there, and a success that needed that is not a normal lane.
            print("%s path=%s rpc=%s run_hash=%s dispatch_id=%s" % (
                TXN_RECOVERY_PREFIX, INTERNAL_STORE_PATH, facts["rpc"], run_hash, dispatch_id), flush=True)
        return response

    async def _answered(request: Request, facts: dict[str, str]) -> JSONResponse:
        presented = request.headers.get(QUEUE_SERVICE_SECRET_HEADER, "")
        if not presented:
            facts["proof"] = "absent"
        else:
            facts["proof"] = "ok" if _proof_ok(presented, service_secret) else "bad"
        if facts["proof"] != "ok":
            return _error(403, "queue_channel_rejected")
        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdecimal()
                                     or int(declared) > MAX_INTERNAL_BODY_BYTES):
            return _error(413, "queue_body_too_large")
        try:
            raw = await request.body()
        except Exception:
            return _error(400, "queue_invalid_body")
        if len(raw) > MAX_INTERNAL_BODY_BYTES:
            return _error(413, "queue_body_too_large")
        try:
            wire = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return _error(400, "queue_invalid_body")
        if not isinstance(wire, dict) or set(wire) != {"method", "arguments"}:
            return _error(400, "queue_invalid_body")
        name = wire.get("method")
        arguments = wire.get("arguments")
        if not isinstance(name, str) or len(name) > MAX_METHOD_NAME_CHARS:
            return _error(400, "queue_invalid_body")
        if name not in resolvers:
            # The name itself is not repeated: it is caller-supplied text.
            return _error(400, "queue_method_not_allowed")
        # Only a name from this list can ever reach the log line.
        facts["rpc"] = name
        if not isinstance(arguments, dict):
            return _error(400, "queue_invalid_body")
        try:
            arguments = _coerce(arguments)
        except Exception:
            return _error(400, "queue_invalid_body")
        bound = resolvers[name](state)
        if name in ("supports_oracle_mesh_image_receipts", "consume_oracle_mesh_image_receipt"):
            # Preserve the distinct, downgrade-safe RPCs without expanding the
            # public history-store method surface or reaching through wrappers.
            method = getattr(bound, "consume_oracle_mesh_dispatch", None)
            if name == "supports_oracle_mesh_image_receipts":
                if arguments:
                    return _error(400, "queue_invalid_body")
                arguments = {"dispatch_id": "", "nonce": "", "image_receipt_mode": "probe"}
            else:
                if "image_receipt_mode" in arguments:
                    return _error(400, "queue_invalid_body")
                arguments = {**arguments, "image_receipt_mode": "consume"}
        else:
            method = getattr(bound, name, None)
        if not callable(method):
            return _error(503, "queue_store_unavailable")
        _release_transaction(state, facts)
        try:
            result = method(**arguments)
            if ((name == "take_pc_helper_job" and arguments.get("wait"))
                    or (name == "wait_oracle_mesh_dispatch_for_owner" and arguments.get("wait"))):
                # #9124/#261226: these calls may wait; nothing is done for a caller who left.
                result = await answer_while_connected(request, result, watch_stop=False)
            elif hasattr(result, "__await__"):
                result = await result
        except CallerGone:
            return _error(499, "queue_caller_gone")
        except Exception as exc:
            # The arguments are never echoed: they can name a customer's path, and neither
            # is the exception's own text. The class name, from a fixed list, is enough to
            # tell a refused argument from a broken database - which on 2026-10-30 was the
            # difference between an hour of guessing and one line.
            facts["fail"] = _failure_label(exc)
            return _error(502, "queue_store_failed")
        safe, decoded = _json_safe(result)
        if not safe:
            return _error(502, "queue_result_not_serializable")
        body: dict[str, Any] = {"ok": True, "result": decoded}
        # #261202: tell the Chat host that marks wait, on the answer it already gets, so
        # it asks for them only then. The field is absent when nothing waits, which keeps
        # an ordinary answer unchanged; the take itself always carries it, so a host can
        # tell a queue that reports waiting marks from one that does not.
        marks = getattr(state, "connector_context_marks", None)
        counter = getattr(marks, "pending_count", None)
        pending = counter() if callable(counter) else 0
        if pending or name in CONTEXT_MARK_METHODS:
            body["pending_context_marks"] = pending
        return JSONResponse(body, headers=_NO_STORE)

    return handle


def _coerce(arguments: dict[str, Any]) -> dict[str, Any]:
    """Turn the ISO text at the boundary back into the instant the store expects."""

    from datetime import datetime

    out = dict(arguments)
    for key in MOMENT_ARGUMENTS:
        value = out.get(key)
        if isinstance(value, str) and value:
            out[key] = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return out


def _proof_ok(presented: str, expected: str) -> bool:
    if not isinstance(presented, str) or len(presented) > 512:
        return False
    return hashlib.sha256(presented.encode("utf-8")).digest() == hashlib.sha256(
        expected.encode("utf-8")).digest()
