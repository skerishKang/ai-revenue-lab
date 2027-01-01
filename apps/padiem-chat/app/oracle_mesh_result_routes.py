"""Oracle Mesh result receipt, persistence and original retrieval."""
from __future__ import annotations

import base64
import hashlib
from datetime import datetime, timezone
from typing import Any
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from padiem_ai_core.pc_detached_page import (
    PAGE_COMMAND_TEXT, DetachedPageError, parse_detached_output_page,
)
from padiem_ai_core.pc_file_result import PC_ORIGINAL_FILE_MEDIA

from .chat_attachment_pc_result import is_chat_save_part, settle_attachment_result
from .auth_routes import current_user_id
from .claw_local_task_result_projection import result_message_id
from .history import (
    HistoryError, HistoryForbidden, validate_conversation_id,
)
from .history_pc_run_state import MULTI_COMMAND_PC_RUN_ACTIONS, settle_open_pc_run
from .history_errors import HistoryRunTerminal
from .history_append_reason import (
    APPEND_REASON_SAME_MESSAGE, APPEND_REASON_SUMMARY_GUARD, APPEND_REASON_SUMMARY_SAME,
    last_append_reason, note_append_reason,
)
from .oracle_mesh_contract import (
    _DESKTOP_SCREENSHOT_MAGIC, _DESKTOP_SCREENSHOT_MEDIA_TYPE,
    _MAX_COMMAND_MESSAGE_PARTS,
)
from .oracle_mesh_http import _NO_STORE, _error, _ref
from .oracle_mesh_log import (
    _RESULT_LOG, _PC_RESULT_ACTION_WORDS, _PC_RESULT_STATUS_WORDS, _pc_result_word,
    ensure_result_log_host_visible, log_pc_result_store_stage,
)
from .oracle_mesh_result_receipt import (
    park_result, pin_legacy_result, receive_result_attempt,
    result_receipt, store_result_attempt,
)
from .oracle_mesh_result_projection import (
    _command_head, _command_natural_content, _command_natural_messages,
    _command_original_stored_content, _command_output_parts,
    _pc_natural_query_dispatch,
    _command_output_withheld_content, _command_part_budget, _command_part_messages,
    _desktop_act_content, _desktop_capture_content, _desktop_failed_content,
    _file_read_part_messages, _file_read_stored_content,
    PC_SHARE_UNAVAILABLE_CODE, _claimed_result, _oracle_mesh_read_result_outcome,
    _oracle_mesh_read_result_verify, _pc_share_unavailable_output, _shaped_result,
)
from .swallowed_failure_log import log_swallowed_failure
from .pc_display_name import pc_display_name_for_dispatch


#: #9124 A2: the queue's own markers for a direct-migration handoff dispatch.  A PC-sent
#: field never decides this; only the dispatch row the queue stored names the handoff.
_DIRECT_HANDOFF_ROOT_REF = "padiem-helper"
_DIRECT_HANDOFF_FOLDER = r"C:\ProgramData\Padiem"
_HEX_DIGITS = frozenset("0123456789abcdef")


def _direct_handoff_command_head(dispatch_id: Any) -> str | None:
    """The first words of the queue's handoff command; they carry this dispatch's own id.

    The command starts the windowless helper and reads one result file named after the dispatch
    (``pc_direct_handoff.command_head`` builds the same text). Another dispatch's command, a command
    of the old shape or anything else the queue stored never starts with this dispatch's own head.
    """
    if (not isinstance(dispatch_id, str) or len(dispatch_id) != 36
            or not dispatch_id.startswith("dsp_") or not _HEX_DIGITS.issuperset(dispatch_id[4:])):
        return None
    return f"$d='{_DIRECT_HANDOFF_FOLDER}';$n='helper-direct-result-{dispatch_id[4:]}.txt';"


def _is_direct_handoff_dispatch(dispatch: dict[str, Any]) -> bool:
    command = dispatch.get("command_text")
    head = _direct_handoff_command_head(dispatch.get("dispatch_id"))
    return (
        dispatch.get("kind") == "command"
        and dispatch.get("root_ref") == _DIRECT_HANDOFF_ROOT_REF
        and head is not None
        and isinstance(command, str)
        and command.startswith(head)
        and bool(dispatch.get("node_ref"))
    )


async def _finish_unavailable_run_result(
    history_store: Any, dispatch: dict[str, Any], wire: dict[str, Any], *,
    durable: bool, outcome: str, status: str, claim: str, audit: tuple[Any, str, str],
) -> JSONResponse:
    """#10169/#9124: a result no conversation run can take is closed once, not retried."""
    result_log, result_run_hash, result_dispatch_id = audit
    if durable:
        log_pc_result_store_stage(
            result_log, stage="not_appended", run_hash=result_run_hash,
            dispatch_id=result_dispatch_id, reason="run_missing",
        )
        return await _acknowledge_result(
            history_store, dispatch, outcome=outcome, message_id=None,
            status=status, appended=False, claim=claim, audit=audit,
        )
    try:
        await history_store.finish_oracle_mesh_dispatch(
            dispatch_id=wire["dispatch_id"], outcome="failed",
        )
    except Exception:
        pass
    return _error(404, "oracle_mesh_run_unavailable")


async def _direct_handoff_result(
    request: Request, history_store: Any, dispatch: dict[str, Any], raw: bytes, *,
    outcome: str, status: str, claim: str, audit: tuple[Any, str, str],
) -> JSONResponse:
    """#9124 A2: a handoff round has no conversation run; the queue's handoff owns it."""
    result_log, result_run_hash, result_dispatch_id = audit
    pairing_store = getattr(request.app.state, "pc_device_pairing_store", None)
    advance = getattr(pairing_store, "direct_handoff_output", None)
    if callable(advance):
        try:
            output = (
                raw.decode("utf-8", "replace")
                if isinstance(raw, (bytes, bytearray)) else raw
            )
            await advance(
                dispatch_id=dispatch["dispatch_id"], output=output,
                node=dispatch.get("node_ref"), now=datetime.now(timezone.utc),
            )
        except Exception:
            log_pc_result_store_stage(
                result_log, stage="not_appended", run_hash=result_run_hash,
                dispatch_id=result_dispatch_id, reason="handoff_error",
            )
            await park_result(history_store, dispatch["dispatch_id"])
            return _error(503, "oracle_mesh_dispatch_unavailable")
        reason = "handoff"
    else:
        reason = "handoff_unwired"
    log_pc_result_store_stage(
        result_log, stage="not_appended", run_hash=result_run_hash,
        dispatch_id=result_dispatch_id, reason=reason,
    )
    return await _acknowledge_result(
        history_store, dispatch, outcome=outcome, message_id=None,
        status=status, appended=False, claim=claim, audit=audit,
    )


async def _store_oracle_mesh_read_original(
    history_store: Any, *, dispatch: dict[str, Any],
    conversation_id: str, message_id: str, raw: str | bytes,
    expected_sha256: str, expected_bytes: int,
    media_type: str = "text/plain; charset=utf-8",
) -> None:
    """Store one verified read body through the existing command-result store.

    The raw bytes (file text or a bounded ``PADIEM_PC_FILE_ERROR`` marker) are
    keyed by the same deterministic result message id the command result mode
    already uses. No new store or DB row is introduced. The small-output method
    is preferred because the over-budget method skips short texts; both apply
    the same owner and dispatch-pin checks.
    """
    store = getattr(history_store, "store_oracle_mesh_command_result", None)
    if not callable(store):
        store = getattr(history_store, "store_oracle_mesh_original", None)
    if not callable(store):
        raise HistoryError("oracle mesh result store is unavailable")
    kwargs = {"media_type": media_type} if media_type != "text/plain; charset=utf-8" else {}
    await store(
        user_id=dispatch["user_id"], dispatch_id=dispatch["dispatch_id"],
        conversation_id=conversation_id, message_id=message_id,
        raw=raw, expected_sha256=expected_sha256,
        expected_bytes=expected_bytes, **kwargs,
    )


async def _store_result_streams(
    history_store, *, dispatch, conversation_id, message_id,
    stream_stdout, stream_stderr, streams_dropped, result_log, result_dispatch_id,
):
    """#9124-10: keep the verified raw streams beside the display original.

    The streams are a bonus and must never fail or delay the result itself:
    a store failure of any kind (size, storage or otherwise) leaves one
    bounded warning (error type and dispatch hash, never content) and the
    receipt proceeds. Only a foreign dispatch (HistoryForbidden) refuses,
    as before. Dropped streams are likewise only recorded here.
    """
    if streams_dropped:
        result_log.warning(
            "pc_result stage=streams_dropped reason=%s dispatch_id=%s",
            streams_dropped, result_dispatch_id,
        )
    try:
        for stream_name, stream_raw in (("stdout", stream_stdout), ("stderr", stream_stderr)):
            if not stream_raw:
                continue
            try:
                await history_store.store_oracle_mesh_stream_bytes(
                    user_id=dispatch["user_id"], dispatch_id=dispatch["dispatch_id"],
                    conversation_id=conversation_id, message_id=message_id,
                    stream=stream_name, raw=stream_raw,
                    expected_sha256=hashlib.sha256(stream_raw).hexdigest(),
                    expected_bytes=len(stream_raw),
                )
            except HistoryForbidden:
                raise
            except Exception as exc:
                result_log.warning(
                    "pc_result stage=stream_store_failed error=%s dispatch_id=%s",
                    type(exc).__name__, result_dispatch_id,
                )
    except HistoryForbidden:
        return _error(403, "oracle_mesh_conversation_forbidden")
    return None


async def oracle_mesh_read_result(request: Request) -> JSONResponse:
    """Verify an executor result and acknowledge durable delivery once."""
    ensure_result_log_host_visible()
    resp, bundle = await _oracle_mesh_read_result_verify(request)
    if resp is not None:
        return resp
    return await _store_verified_result(request, bundle)


async def store_helper_result(request: Any, history_store: Any, wire: dict, blob: bytes | None) -> JSONResponse:
    """#9124: one finished helper job this host read from the queue itself, stored by the same steps.

    The caller took it over the service door, so no channel secret is asked for; every other check, the
    receipt and the end are the ones an executor's result goes through. ``request`` lends its ``app`` only.
    """
    ensure_result_log_host_visible()
    resp, wire = _shaped_result(wire)
    if resp is None:
        resp, bundle = await _claimed_result(history_store, wire, blob)
    return resp if resp is not None else await _store_verified_result(request, bundle)


async def _with_pc_display_name(request: Any, dispatch: Any) -> Any:
    """The dispatch row with the name of the PC it ran on, for the result header.

    The name comes from the link of the dispatch's own device id, never from the
    PC selected now: the selection can change after the command ran. A missing
    name leaves the header with no PC name at all.
    """
    if not isinstance(dispatch, dict):
        return dispatch
    name = await pc_display_name_for_dispatch(request, dispatch)
    return {**dispatch, "_pc_display_name": name}


async def _pc_natural_question(history_store: Any, dispatch: dict[str, Any], run_row: Any) -> str | None:
    """The stored question that confirms a Chat natural-language PC query."""
    if not isinstance(run_row, dict) or run_row.get("action") != "pc_command":
        return None
    reader = getattr(history_store, "_chat_stream_turn", None)
    if not callable(reader):
        return None
    try:
        turn = await reader(dispatch["user_id"], dispatch["run_id"])
    except Exception as exc:
        log_swallowed_failure(
            _RESULT_LOG, event="oracle_mesh_result_routes",
            stage="natural_question", exc=exc,
        )
        return None
    if isinstance(turn, dict) and isinstance(turn.get("content"), str):
        return turn["content"]
    return None


async def _store_verified_result(request: Any, bundle: dict[str, Any]) -> JSONResponse:
    wire = bundle["wire"]
    result_blob_raw = bundle["result_blob_raw"]
    result_log = bundle["result_log"]
    result_run_hash = bundle["result_run_hash"]
    result_dispatch_id = bundle["result_dispatch_id"]
    audit = result_log, result_run_hash, result_dispatch_id
    history_store = bundle["history_store"]
    dispatch = bundle["dispatch"]
    dispatch = await _with_pc_display_name(request, dispatch)
    claim = bundle["claim"]
    page = await _page_request_of(history_store, dispatch)
    if page is not None:
        return await _page_result(history_store, dispatch, wire, result_blob_raw, claim, page)

    resp, bundle = await _oracle_mesh_read_result_outcome(
        dispatch, result_blob_raw, wire,
    )
    if resp is not None:
        return resp
    outcome = bundle["outcome"]
    content = bundle["content"]
    summary = bundle["summary"]
    status = bundle["status"]
    command_output = bundle["command_output"]
    read_output = bundle["read_output"]
    read_stored_output = bundle["read_stored_output"]
    read_blob = bundle.get("read_blob")
    desktop_note = bundle["desktop_note"]
    desktop_blob = bundle["desktop_blob"]
    desktop_op = bundle["desktop_op"]
    desktop_arg = bundle["desktop_arg"]
    stream_stdout, stream_stderr = bundle.get("stream_stdout"), bundle.get("stream_stderr")
    streams_dropped = bundle.get("streams_dropped")
    result_digest = bundle["result_digest"]
    result_size = bundle["result_size"]
    durable = claim == "preview"
    if durable:
        resp, dispatch, raw = await receive_result_attempt(history_store, wire, bundle)
        if resp is not None:
            return resp
        dispatch = await _with_pc_display_name(request, dispatch)
        # #106: a search answer that names next_cursor links that cursor to its recorded call.
        from .pc_search_cursor import attach_search_cursor, dispatched_search_ref
        await attach_search_cursor(history_store, uid=dispatch.get("user_id"),
                                   tool_call_ref=dispatched_search_ref(dispatch), raw=raw)
        claim = dispatch["claim"]
        if dispatch["finished_at"]:
            if dispatch["disposition"] != "history":
                # The host may have stopped between the end and what follows it.
                await _finish_what_follows(
                    history_store, dispatch, outcome=outcome, summary=summary, output=command_output)
            return result_receipt(dispatch, status=status, appended=False, claim=claim)
    else:
        resp = await pin_legacy_result(history_store, wire, result_digest, result_size)
        if resp is not None:
            return resp

    if _is_direct_handoff_dispatch(dispatch):
        return await _direct_handoff_result(
            request, history_store, dispatch, raw,
            outcome=outcome, status=status, claim=claim, audit=audit,
        )

    run_row = None
    try:
        run_row = await history_store.get_claw_run(
            dispatch["user_id"], dispatch["run_id"],
        )
    except Exception:
        run_row = None
    conversation_id = (
        validate_conversation_id((run_row or {}).get("conversation_id"))
        if isinstance(run_row, dict) else None
    )
    if not conversation_id:
        return await _finish_unavailable_run_result(
            history_store, dispatch, wire, durable=durable, outcome=outcome,
            status=status, claim=claim, audit=audit,
        )

    base_message_id = result_message_id(
        conversation_id=conversation_id,
        command_id=dispatch["command_id"],
        revision_ref=dispatch["revision_ref"],
    )
    if durable:
        historical = dispatch["disposition"] == "history"
        if historical:
            base_message_id = result_message_id(
                conversation_id=conversation_id, command_id=dispatch["command_id"],
                revision_ref=dispatch["revision_ref"] + ":" + dispatch["receipt_ref"],
            )
        try:
            media_type = (
                _DESKTOP_SCREENSHOT_MEDIA_TYPE if desktop_blob is not None
                else PC_ORIGINAL_FILE_MEDIA if read_blob is not None
                else "text/plain; charset=utf-8"
            )
            await store_result_attempt(
                history_store, dispatch, conversation_id, base_message_id, raw,
                media_type,
            )
        except HistoryForbidden:
            return _error(403, "oracle_mesh_conversation_forbidden")
        except Exception:
            if not historical:
                await park_result(history_store, wire["dispatch_id"])
            return _error(503, "oracle_mesh_original_unavailable")
        if historical:
            return await _acknowledge_result(
                history_store, dispatch, outcome=outcome, message_id=base_message_id,
                status=status, appended=False, claim=claim, audit=audit,
            )
    stream_error = await _store_result_streams(
        history_store, dispatch=dispatch, conversation_id=conversation_id,
        message_id=base_message_id, stream_stdout=stream_stdout,
        stream_stderr=stream_stderr, streams_dropped=streams_dropped,
        result_log=result_log, result_dispatch_id=result_dispatch_id,
    )
    if stream_error is not None:
        return stream_error
    from .chat_pc_session import project_history_result
    session_messages = project_history_result(run_row, dispatch, command_output)
    if (read_blob is not None or read_stored_output is not None) and not durable:
        # #5015: the Engine read lane retrieves the exact verified body from
        # this existing store. Storing before the conversation projection
        # keeps a store failure retryable with the same bytes; the executor
        # is never asked to read the PC file again.
        try:
            await _store_oracle_mesh_read_original(
                history_store, dispatch=dispatch,
                conversation_id=conversation_id, message_id=base_message_id,
                raw=read_blob if read_blob is not None else read_stored_output,
                expected_sha256=result_digest,
                expected_bytes=result_size,
                media_type=PC_ORIGINAL_FILE_MEDIA if read_blob is not None else "text/plain; charset=utf-8",
            )
        except HistoryForbidden:
            try:
                await history_store.finish_oracle_mesh_dispatch(
                    dispatch_id=wire["dispatch_id"], outcome="failed",
                )
            except Exception:
                pass
            return _error(403, "oracle_mesh_conversation_forbidden")
        except Exception:
            try:
                await history_store.mark_oracle_mesh_store_failed(
                    dispatch_id=wire["dispatch_id"],
                )
            except Exception:
                pass
            return _error(503, "oracle_mesh_original_unavailable")
    question = await _pc_natural_question(history_store, dispatch, run_row)
    resp, bundle = await _oracle_mesh_read_result_store(
        base_message_id=base_message_id,
        command_output=command_output,
        content=content,
        conversation_id=conversation_id,
        desktop_arg=desktop_arg,
        desktop_blob=desktop_blob,
        desktop_note=desktop_note,
        desktop_op=desktop_op,
        dispatch=_pc_natural_query_dispatch(dispatch, run_row, question),
        history_store=history_store,
        read_output=read_output,
        result_digest=result_digest,
        result_size=result_size,
        summary=summary,
        wire=wire,
        original_stored=durable or read_blob is not None,
    )
    if resp is not None:
        return resp
    messages = bundle["messages"]
    if session_messages is not None:
        messages = session_messages
    if is_chat_save_part(dispatch):
        messages = []
    appended = False
    # #5015: a run that may hold more than one PC tool call stores each
    # command's own result beside the others and never seals the run row, so
    # one command's completion is never read as the whole work's completion.
    command_scope = None
    if (run_row or {}).get("action") in MULTI_COMMAND_PC_RUN_ACTIONS:
        command_scope = dispatch.get("command_id")
    # #6460 step 3: a model-driven desktop loop stages one dispatch per step.
    # Each step's message is evidence of that step alone, so it never writes
    # the run's terminal result; the verified final answer owns that.
    step_message_only = (
        command_scope is None
        and dispatch.get("kind") == "desktop"
        and isinstance(dispatch.get("tool_call_ref"), str)
        and bool(dispatch["tool_call_ref"])
        and len(messages) == 1
    )
    append_step = getattr(history_store, "append_step_result_message", None)
    if step_message_only and not callable(append_step):
        step_message_only = False
    try:
        for index, part in enumerate(messages):
            message_id = base_message_id if len(messages) == 1 else (
                base_message_id + "_p" + str(index)
            )
            if step_message_only:
                stored = await _append_result_part(
                    append_step, durable,
                    user_id=dispatch["user_id"],
                    run_id=dispatch["run_id"],
                    message_id=message_id,
                    content=part,
                )
                appended = stored or appended
                continue
            stored = await _append_result_part(
                history_store.append_local_task_result, durable,
                user_id=dispatch["user_id"],
                run_id=dispatch["run_id"],
                message_id=message_id,
                summary=summary,
                content=part,
                status=("failed" if command_scope is not None and outcome == "failed" else status),
                # A terminal result is the only caller that opts out of the
                # shared edge trim; every other message keeps today's behavior.
                preserve_edges=(dispatch.get("kind") == "command"),
                command_scope=command_scope,
            )
            appended = stored or appended
    except HistoryForbidden:
        if durable:
            return _error(403, "oracle_mesh_conversation_forbidden")
        # Ownership refusal is final: retrying cannot change it.
        try:
            await history_store.finish_oracle_mesh_dispatch(
                dispatch_id=wire["dispatch_id"], outcome="failed",
            )
        except Exception:
            pass
        return _error(403, "oracle_mesh_conversation_forbidden")
    except HistoryRunTerminal:
        # The run already carries a different terminal result — for example the
        # PC turn's own window-expiry notice written before this dispatch was
        # created. No resend of these verified bytes can ever land, so the
        # dispatch is closed and acknowledged as not appended instead of being
        # parked for a 503 retry loop the PC would repeat forever.
        log_pc_result_store_stage(
            result_log, stage="not_appended", run_hash=result_run_hash,
            dispatch_id=result_dispatch_id, reason="run_terminal",
            run_action=_pc_result_word(
                (run_row or {}).get("action"), _PC_RESULT_ACTION_WORDS,
            ),
            run_status_before=_pc_result_word(
                (run_row or {}).get("status"), _PC_RESULT_STATUS_WORDS,
            ),
            scoped=command_scope is not None,
        )
        return await _acknowledge_result(
            history_store, dispatch, outcome=outcome, message_id=base_message_id,
            status=status, appended=False, claim=claim, audit=audit,
        )
    except Exception:
        # Transient conversation-store failure. The verified result is parked
        # (claim and expiry intact) so the executor can resend the SAME result
        # — the PC file is not read again, and the stable message id keeps the
        # eventual append exactly-once.
        try:
            await history_store.mark_oracle_mesh_store_failed(
                dispatch_id=wire["dispatch_id"],
            )
        except Exception:
            pass
        return _error(503, "oracle_mesh_append_unavailable")
    store_stage = "stored" if appended else "not_appended"
    # #7841 instrumentation: a refused append names the guard that refused it
    # and the run row it saw before the write. Values only; the stored line is
    # unchanged, and nothing here changes a return value or a write.
    log_pc_result_store_stage(
        result_log, stage=store_stage, run_hash=result_run_hash,
        dispatch_id=result_dispatch_id,
        reason=last_append_reason() if not appended else None,
        run_action=_pc_result_word(
            (run_row or {}).get("action"), _PC_RESULT_ACTION_WORDS,
        ),
        run_status_before=_pc_result_word(
            (run_row or {}).get("status"), _PC_RESULT_STATUS_WORDS,
        ),
        scoped=command_scope is not None,
    )
    receipt = await _acknowledge_result(
        history_store, dispatch, outcome=outcome, message_id=base_message_id,
        status=status, appended=appended, claim=claim, audit=audit,
    )
    if command_scope is not None and receipt.status_code == 200:
        await _after_result(history_store, dispatch, outcome=outcome, summary=summary, output=command_output)
        await settle_open_pc_run(
            history_store, user_id=dispatch["user_id"], run_id=dispatch["run_id"],
        )
    return receipt


async def _after_result(history_store, dispatch, *, outcome, summary, output) -> None:
    """What follows the end of one command: its connector run, and the attachment save it was part of."""
    await _close_connector_run(history_store, dispatch, summary, outcome=outcome)
    await settle_attachment_result(history_store, dispatch, outcome=outcome, output=output)


async def _finish_what_follows(history_store, dispatch, *, outcome, summary, output) -> None:
    """The same for a result that was stored before, only while its run still waits for it.

    Both steps keep what they already did, so doing them again beside the host that is just doing them
    changes nothing.
    """
    try:
        run = await history_store.get_claw_run(dispatch["user_id"], dispatch["run_id"])
    except Exception as exc:
        log_swallowed_failure(_RESULT_LOG, event="oracle_mesh_result_routes", stage="follow_up_run", exc=exc)
        return
    if (isinstance(run, dict) and run.get("action") in MULTI_COMMAND_PC_RUN_ACTIONS
            and run.get("status") in ("pending", "running")):
        await _after_result(history_store, dispatch, outcome=outcome, summary=summary, output=output)
        await settle_open_pc_run(
            history_store, user_id=dispatch["user_id"], run_id=dispatch["run_id"],
        )


async def follow_stored_result(history_store: Any, *, user_id: str, dispatch_id: str, tool_call_ref: Any) -> None:
    """A helper heard that its result is stored: do what follows it, when nobody did."""
    dispatch = await history_store.get_oracle_mesh_dispatch_for_owner(user_id=user_id, dispatch_id=dispatch_id)
    if (not isinstance(dispatch, dict) or dispatch.get("kind") not in ("command", "read")
            or dispatch.get("state") not in ("done", "failed") or dispatch.get("termination") == "cancelled"):
        return
    run = await history_store.get_claw_run(user_id, dispatch["run_id"])
    if (not isinstance(run, dict) or run.get("action") not in MULTI_COMMAND_PC_RUN_ACTIONS
            or run.get("status") not in ("pending", "running")):
        return
    conversation_id = validate_conversation_id(run.get("conversation_id"))
    stored = await history_store.read_oracle_mesh_original(
        user_id=user_id, dispatch_id=dispatch_id, conversation_id=conversation_id,
        message_id=result_message_id(conversation_id=conversation_id, command_id=dispatch["command_id"],
                                     revision_ref=dispatch["revision_ref"])) if conversation_id else None
    if stored is None:
        return
    output = stored[0].decode("utf-8")
    code = dispatch["exit_code"]
    summary = PC_SHARE_UNAVAILABLE_CODE if _pc_share_unavailable_output(output) else (
        str(dispatch["termination"]) if code is None else f"{dispatch['termination']}/{code}")
    await _after_result(history_store, {**dispatch, "tool_call_ref": tool_call_ref},
                        outcome=dispatch["state"], summary=summary, output=output)
    await settle_open_pc_run(
        history_store, user_id=user_id, run_id=run["run_id"],
    )


async def _page_request_of(history, dispatch):
    """The page request this result answers, or None for every other dispatch (#9124 item 11).

    Only a command that carries the page command text is looked up; any other dispatch is
    left to the normal result path without a lookup.
    """
    if dispatch.get("kind") != "command" or dispatch.get("command_text") != PAGE_COMMAND_TEXT:
        return None
    reader = getattr(history, "get_pc_output_dispatch_for_owner", None)
    if not callable(reader):
        return None
    row = await reader(user_id=dispatch["user_id"], dispatch_id=dispatch["dispatch_id"])
    operation = row.get("job_operation") if isinstance(row, dict) else None
    if isinstance(operation, dict) and operation.get("op") == "output_page":
        return operation
    return None


def _is_page_frame(raw, offset) -> bool:
    try:
        parse_detached_output_page(raw, offset)
    except DetachedPageError:
        return False
    return True


#: The queue's word for a page request that has already ended (padiem-mesh-queue page_expiry).
PAGE_GONE = "page_gone"


def _page_refused(dispatch, status, code):
    """One line in the journal for a refused page reply (status and code only), then the answer."""
    from .pc_correlation import dispatch_id as _dispatch_id

    _RESULT_LOG.warning("pc_result stage=page_refused status=%s code=%s dispatch_id=%s",
                        status, code, _dispatch_id(dispatch.get("dispatch_id")) or "none")
    return _error(status, code)


async def _page_result(history, dispatch, wire, raw, claim, page):
    """#9124 item 11 part 2: the PC's reply to one page request is held for its waiting read.

    It never becomes a conversation message, so it takes the legacy result pin (no attempt
    row) whatever the claim type. The frame is kept only when it is the frame of this page;
    any other reply finishes the request as failed, and the waiting read gives its own answer.
    """
    if raw is None:
        # The JSON result shape carries its text in content_utf8, as the normal path reads it.
        try:
            raw = wire["content_utf8"].encode("utf-8")
        except (KeyError, AttributeError, UnicodeEncodeError):
            return _error(400, "oracle_mesh_result_untrusted")
    digest = hashlib.sha256(raw).hexdigest()
    if (type(wire.get("content_bytes")) is not int or wire["content_bytes"] != len(raw)
            or wire.get("content_sha256") != digest):
        return _error(400, "oracle_mesh_result_untrusted")
    pinned = await pin_legacy_result(history, wire, digest, len(raw))
    if pinned is not None:
        return pinned
    keep = wire.get("termination") == "exited" and _is_page_frame(raw, page["offset"])
    if keep:
        try:
            await history.store_oracle_mesh_page_result(
                dispatch_id=dispatch["dispatch_id"],
                frame_base64=base64.b64encode(raw).decode("ascii"),
            )
        except Exception:
            return _page_refused(dispatch, 503, "oracle_mesh_dispatch_unavailable")
    outcome = "done" if keep else "failed"
    try:
        finished = await history.finish_oracle_mesh_dispatch(
            dispatch_id=dispatch["dispatch_id"], outcome=outcome,
        )
    except Exception:
        finished = False
    if finished == PAGE_GONE:
        # The page request has ended (answered, failed or out of time): no resend can ever be taken,
        # so the PC is told for good and drops what it holds, instead of a 503 it would retry.
        return _page_refused(dispatch, 410, "oracle_mesh_page_gone")
    if finished is not True:
        return _page_refused(dispatch, 503, "oracle_mesh_dispatch_unavailable")
    return result_receipt(dispatch, status="completed" if keep else "failed",
                          appended=False, claim=claim)


async def _close_connector_run(history_store, dispatch, summary, *, outcome="done") -> None:
    """The command of a connector run ended, so the run has ended.

    This is where the PC's work is known to be over, whether or not the caller
    that started it is still there to read it. The store closes only a run the
    connector gateway staged, and only once every command of it has a terminal
    result — which is why this runs after the dispatch itself is closed. A
    failed command ends the connector run as failed. A refusal changes nothing
    here: the result is stored and acknowledged, and a command still open
    closes the run when its own result arrives.
    """
    seal = getattr(history_store, "seal_connector_run", None)
    if not callable(seal):
        return
    try:
        await seal(user_id=dispatch["user_id"], run_id=dispatch["run_id"],
                   summary=summary,
                   status="failed" if outcome == "failed" else "completed")
    except Exception as exc:
        log_swallowed_failure(
            _RESULT_LOG, event="oracle_mesh_result_routes", stage="close_connector_run", exc=exc)
        return



async def _acknowledge_result(history, dispatch, *, outcome, message_id, status, appended, claim, audit):
    result_log, result_run_hash, result_dispatch_id = audit
    receipt = {}
    if dispatch.get("receipt_ref"):
        receipt = {"receipt_ref": dispatch["receipt_ref"], "original_message_id": message_id}
    try:
        finished = await history.finish_oracle_mesh_dispatch(
            dispatch_id=dispatch["dispatch_id"], outcome=outcome, **receipt,
        )
    except Exception:
        finished = False
        result_log.info("pc_result stage=queue_finish_error run_hash=%s dispatch_id=%s",
                        result_run_hash, result_dispatch_id)
    else:
        stage = "queue_finished" if finished else "queue_not_finished"
        result_log.info("pc_result stage=%s run_hash=%s dispatch_id=%s",
                        stage, result_run_hash, result_dispatch_id)
    if finished is not True:
        if dispatch.get("disposition") != "history":
            await park_result(history, dispatch["dispatch_id"])
        return _error(503, "oracle_mesh_dispatch_unavailable")
    return result_receipt(dispatch, status=status, appended=appended, claim=claim)


async def _append_result_part(append, durable, **arguments):
    if durable:
        note_append_reason("none")
    stored = await append(**arguments)
    if durable and not stored and last_append_reason() == APPEND_REASON_SUMMARY_GUARD:
        # Another delivery may have won the insert between the read and the batch.
        stored = await append(**arguments)
    if durable and not stored and last_append_reason() not in (
        APPEND_REASON_SAME_MESSAGE, APPEND_REASON_SUMMARY_SAME,
    ):
        raise HistoryError("mesh result projection did not land")
    return stored


async def _oracle_mesh_read_result_store(
    *, base_message_id, command_output, content, conversation_id,
    desktop_arg,
    desktop_blob,
    desktop_note,
    desktop_op,
    dispatch,
    history_store,
    read_output,
    result_digest,
    result_size,
    summary,
    wire,
    original_stored=False,
) -> tuple[JSONResponse | None, dict[str, object]]:
    """메시지 조립·원본 저장 구간 (본문 글자 그대로)."""
    if command_output is not None:
        if wire["termination"] == "output_too_large" and not command_output:
            # The executor withheld the body. The exit code still travels with
            # an explicit non-delivery notice.
            messages = [_command_output_withheld_content(dispatch, wire)]
        else:
            head = _command_head(dispatch, wire)
            output_parts = _command_output_parts(
                command_output, _command_part_budget(head),
            )
            over_message_budget = len(output_parts) > _MAX_COMMAND_MESSAGE_PARTS
            if command_output and not original_stored:
                # Job reads use the verified original, including split output
                # and diagnostics from an unsuccessful command.
                store_original = history_store.store_oracle_mesh_original
                if not over_message_budget:
                    store_result = getattr(history_store, "store_oracle_mesh_command_result", None)
                    if callable(store_result):
                        store_original = store_result
                try:
                    await store_original(
                        user_id=dispatch["user_id"], dispatch_id=wire["dispatch_id"],
                        conversation_id=conversation_id, message_id=base_message_id,
                        raw=command_output, expected_sha256=result_digest,
                        expected_bytes=result_size,
                    )
                except HistoryForbidden:
                    try:
                        await history_store.finish_oracle_mesh_dispatch(
                            dispatch_id=wire["dispatch_id"], outcome="failed",
                        )
                    except Exception:
                        pass
                    return _error(403, "oracle_mesh_conversation_forbidden"), {}
                except Exception:
                    # Keep the verified bytes retryable without re-running the PC command.
                    try:
                        await history_store.mark_oracle_mesh_store_failed(
                            dispatch_id=wire["dispatch_id"],
                        )
                    except Exception:
                        pass
                    return _error(503, "oracle_mesh_original_unavailable"), {}
            natural = (
                None if over_message_budget
                else _command_natural_content(dispatch, wire, command_output)
            )
            if natural is not None:
                messages = _command_natural_messages(natural)
            elif over_message_budget:
                messages = [_command_original_stored_content(
                    dispatch, wire, command_output,
                )]
            else:
                messages = _command_part_messages(head, output_parts)
    elif dispatch.get("kind") == "read" and wire.get("content_is_image") is True and summary == "exited/0":
        # The verified original was stored before projection; never copy an
        # image envelope (including malformed ones) into conversation history.
        messages = ["PC 파일 읽기 결과: 이미지 원문이 보관되었습니다."]
    elif read_output is not None:
        head = ["PC 파일 읽기 결과"]
        output_parts = _command_output_parts(
            read_output, _command_part_budget(head),
        )
        if len(output_parts) > _MAX_COMMAND_MESSAGE_PARTS:
            # The read lane carries the same guard as the command lane. The
            # verified file body is stored whole first, so a large document
            # becomes a preview plus a retrieval reference instead of either
            # hundreds of messages or a silent refusal.
            if not original_stored:
                try:
                    await history_store.store_oracle_mesh_original(
                        user_id=dispatch["user_id"],
                        dispatch_id=wire["dispatch_id"],
                        conversation_id=conversation_id,
                        message_id=base_message_id,
                        raw=read_output,
                        expected_sha256=result_digest,
                        expected_bytes=result_size,
                    )
                except HistoryForbidden:
                    try:
                        await history_store.finish_oracle_mesh_dispatch(
                            dispatch_id=wire["dispatch_id"], outcome="failed",
                        )
                    except Exception:
                        pass
                    return _error(403, "oracle_mesh_conversation_forbidden"), {}
                except Exception:
                    try:
                        await history_store.mark_oracle_mesh_store_failed(
                            dispatch_id=wire["dispatch_id"],
                        )
                    except Exception:
                        pass
                    return _error(503, "oracle_mesh_original_unavailable"), {}
            messages = [_file_read_stored_content(dispatch, wire, read_output)]
        else:
            messages = _file_read_part_messages(output_parts)
    elif desktop_note is not None and desktop_op is not None:
        # #4139 desktop lane. A capture stores its screenshot bytes first:
        # "stored" is claimed only after the put succeeds, never before. An
        # input or failed turn carries its note directly; notes are short by
        # construction (executor observations, never file bodies).
        if desktop_blob is not None and not original_stored:
            if not callable(getattr(
                history_store, "store_oracle_mesh_original_bytes", None
            )):
                return _error(503, "oracle_mesh_unconfigured"), {}
            try:
                await history_store.store_oracle_mesh_original_bytes(
                    user_id=dispatch["user_id"],
                    dispatch_id=wire["dispatch_id"],
                    conversation_id=conversation_id,
                    message_id=base_message_id,
                    raw=desktop_blob,
                    media_type=_DESKTOP_SCREENSHOT_MEDIA_TYPE,
                    expected_sha256=result_digest,
                    expected_bytes=result_size,
                )
            except HistoryForbidden:
                try:
                    await history_store.finish_oracle_mesh_dispatch(
                        dispatch_id=wire["dispatch_id"], outcome="failed",
                    )
                except Exception:
                    pass
                return _error(403, "oracle_mesh_conversation_forbidden"), {}
            except Exception:
                try:
                    await history_store.mark_oracle_mesh_store_failed(
                        dispatch_id=wire["dispatch_id"],
                    )
                except Exception:
                    pass
                return _error(503, "oracle_mesh_original_unavailable"), {}
        if desktop_blob is not None:
            messages = [_desktop_capture_content(
                dispatch, wire, desktop_op, desktop_arg,
                desktop_note, result_digest,
            )]
        elif summary in ("acted",):
            messages = [_desktop_act_content(
                dispatch, wire, desktop_op, desktop_arg, desktop_note,
            )]
        else:
            messages = [_desktop_failed_content(
                dispatch, wire, desktop_op, desktop_arg, desktop_note,
            )]
    else:
        messages = [content]
    return None, {"messages": messages}


async def oracle_mesh_read_original(request: Request) -> Response:
    """Owner-scoped read of one stored over-budget command original.

    Only the dispatch id comes from the browser. The dispatch row (owner,
    run, correlation), the originating conversation and the deterministic
    result id are all re-derived server-side, so no browser-chosen object
    key or foreign-account result is addressable. Unknown ids, foreign
    accounts and missing objects all answer 404 without disclosing which
    part failed; a stored object that disagrees with the dispatch pin is a
    503, never served bytes.
    """
    uid = current_user_id(request)
    if not isinstance(uid, str) or not uid:
        return _error(401, "canonical_session_required")
    params = getattr(request, "path_params", None) or {}
    dispatch_id = _ref(params.get("dispatch_id"), 128)
    if dispatch_id is None:
        return _error(404, "oracle_mesh_original_unavailable")
    history_store = getattr(request.app.state, "history_store", None)
    for method in ("get_oracle_mesh_dispatch_for_owner", "get_claw_run",
                   "read_oracle_mesh_original"):
        if not callable(getattr(history_store, method, None)):
            return _error(503, "oracle_mesh_unconfigured")
    try:
        dispatch = await history_store.get_oracle_mesh_dispatch_for_owner(
            user_id=uid, dispatch_id=dispatch_id,
        )
    except Exception:
        return _error(503, "oracle_mesh_unconfigured")
    if not isinstance(dispatch, dict):
        return _error(404, "oracle_mesh_original_unavailable")
    try:
        run_row = await history_store.get_claw_run(uid, dispatch.get("run_id"))
    except Exception:
        run_row = None
    conversation_id = (
        validate_conversation_id((run_row or {}).get("conversation_id"))
        if isinstance(run_row, dict) else None
    )
    if not conversation_id:
        return _error(404, "oracle_mesh_original_unavailable")
    try:
        message_id = result_message_id(
            conversation_id=conversation_id,
            command_id=dispatch.get("command_id"),
            revision_ref=dispatch.get("revision_ref"),
        )
    except Exception:
        return _error(404, "oracle_mesh_original_unavailable")
    try:
        stored = await history_store.read_oracle_mesh_original(
            user_id=uid, dispatch_id=dispatch_id,
            conversation_id=conversation_id, message_id=message_id,
        )
    except HistoryError:
        return _error(503, "oracle_mesh_original_unavailable")
    except Exception:
        return _error(503, "oracle_mesh_unconfigured")
    if stored is None:
        return _error(404, "oracle_mesh_original_unavailable")
    payload, pinned_sha = stored
    if dispatch.get("kind") == "desktop":
        # A desktop capture serves its screenshot bytes. The pin already
        # binds these exact bytes; the magic is rechecked so a non-image can
        # never leave through the image path.
        if not payload.startswith(_DESKTOP_SCREENSHOT_MAGIC):
            return _error(503, "oracle_mesh_original_unavailable")
        return Response(
            payload, media_type="image/jpeg",
            headers={**_NO_STORE, "X-Oracle-Mesh-Content-SHA256": pinned_sha},
        )
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        return _error(503, "oracle_mesh_original_unavailable")
    return Response(
        text, media_type="text/plain; charset=utf-8",
        headers={**_NO_STORE, "X-Oracle-Mesh-Content-SHA256": pinned_sha},
    )
