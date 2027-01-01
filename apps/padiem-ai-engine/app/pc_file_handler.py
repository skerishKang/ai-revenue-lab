"""PC file list/read/write/edit/move/delete handler."""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.tool_runtime import ToolHandlerError
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE

from .pc_file_common import _pc_image_path
from .pc_file_refusal import _validate_pc_step_arguments
from .pc_file_result import (
    _pc_file_call_ref,
    _pc_list_folder_prefix,
    _pc_normalize_path,
    _pc_read_marker,
    _pc_write_result,
    _project_pc_file_result,
    _raise_pc_read_failure,
)
from .pc_file_transport import (
    PC_FILES_WAIT_SECONDS,
    _PC_ACTION_ATTEMPT,
    _PC_CALL_PROGRESS,
    _PC_FILES_POLL_SECONDS_CAP,
    _PC_QUERY_OWNER,
    _file_receipt_mode,
    _pc_files_queued,
    _pc_files_resume_dispatch,
    _pc_files_running,
    _pc_files_wait_pause,
    _pc_files_wait_seconds,
    _pc_page_response_wait_seconds,
    _pc_progress_emitter,
    _pc_status_wait_honored,
    _pc_status_wait_payload,
    _pc_wait_protocol_seen,
    _reset_pc_wait_state,
    _signed_files_call,
)

def _phone_action_observation(op: str, path: str, extra: dict, output: str, dispatch_id: str):
    """Read the phone connector's structured move/copy result, or None for a PC result."""
    if op not in ("move", "copy"):
        return None
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError):
        return None
    expected = "claw.pc." + ("move_file" if op == "move" else "copy_file")
    if not isinstance(parsed, dict) or parsed.get("op") != expected:
        return None

    def _same(first, second):
        return (isinstance(first, str) and isinstance(second, str)
                and first.replace("\\", "/").rstrip("/").casefold()
                == second.replace("\\", "/").rstrip("/").casefold())

    destination = extra.get("destination")
    verified = _same(parsed.get("from"), path) and _same(parsed.get("to"), destination)
    if op == "move":
        verified = verified and isinstance(parsed.get("record_id"), str) and bool(parsed["record_id"])
    else:
        digest = parsed.get("sha256")
        verified = (verified and type(parsed.get("size")) is int and parsed["size"] >= 0
                    and isinstance(digest, str) and len(digest) == 64
                    and all(ch in "0123456789abcdef" for ch in digest.lower()))
    from app.pc_action_verification import mutation_observation

    verification = {
        "status": "verified" if verified else "failed",
        "reason": "phone_connector_reported" if verified else "content_mismatch",
        "operation": op, "path": path, "destination": destination,
        "label": "검증됨" if verified else "검증 실패",
    }
    account = {"op": op, "ok": verified, "target": destination,
               "bytes": parsed.get("size") if op == "copy" else None}
    return mutation_observation(verification=verification, account=account,
                                final={"output": output}, dispatch_id=dispatch_id)


def _make_pc_file_handler(*, tool_id: str, op: str, service, request_factory, secret,
                          first_chunk=None):
    async def handler(arguments):
        # #6919: the first-answer budget starts here, before the context read
        # and the dispatch, so the whole call stays under the gateway's cut.
        handler_started = time.monotonic()
        _reset_pc_wait_state()
        owner = _PC_QUERY_OWNER.get()
        if (
            not isinstance(owner, tuple) or len(owner) != 4
            or not all(isinstance(v, str) and v for v in owner[:3])
            or (owner[3] is not None and not isinstance(owner[3], str))
        ):
            raise ToolHandlerError(
                "pc_files_admission_required", "Verified owner run is required",
            )
        resume_dispatch = _pc_files_resume_dispatch(arguments)
        if resume_dispatch is None:
            try:
                scope = PC_QUERY_RUN_SCOPE.get()
                # A first-party call gets its authoritative grade at Chat.
                limits = MEMBER_LIMITS if isinstance(scope, dict) and scope.get("unbounded_wait") is False else ADMIN_LIMITS
                path, extra = _validate_pc_step_arguments(op, arguments, limits=limits)
            except ToolHandlerError:
                print("pc_files_chat_call mode=arguments stage=pc_file_arguments_invalid", flush=True)
                raise
        else:
            # A continuation stages nothing: only the read-only tools answer
            # later, and a mutation must report its own verification.
            if op not in ("list", "read"):
                raise ToolHandlerError(
                    "pc_file_arguments_invalid",
                    "Only a read-only PC file tool continues a job",
                )
            path, extra = "", {}
        granted: tuple[str, ...] = ()
        context_box: dict[str, dict] = {}

        async def _resolve(value: str) -> tuple[str, tuple[str, ...]]:
            # One context read per step, shared by the path and the destination:
            # two granted-drive lookups would let a move address a drive the
            # first lookup never saw. The folder prefix check below still
            # refuses anything outside the owner's registered roots.
            return await _pc_normalize_path(
                value, owner=owner, service=service, request_factory=request_factory,
                secret=secret, context_box=context_box, granted=granted,
            )

        if resume_dispatch is None:
            path, granted = await _resolve(path)
            if "destination" in extra:
                extra["destination"], _ = await _resolve(extra["destination"])
            if _pc_list_folder_prefix(path, granted) is None:
                print("pc_files_chat_call mode=arguments stage=pc_file_arguments_invalid", flush=True)
                raise ToolHandlerError("pc_files_path_invalid", "이 경로는 연결된 PC에서 열어 둔 폴더 밖이거나 허용되지 않는 경로입니다. 승인 폴더 안의 절대 경로나 상대 경로를 사용하세요.")
        expected_kind = "read" if op == "read" else "command"
        # The reference is what makes a repeated identical step the same call.
        # A move or a write is only identical when its destination or bytes match,
        # so those are folded into the digest and never sent again as data.
        identity = path
        if "destination" in extra:
            identity = path + "\n" + extra["destination"]
        if "content" in extra:
            identity = (identity + "\n" + hashlib.sha256(
                extra["content"].encode("utf-8")).hexdigest())
        if op == "edit":
            # The call receipt is for the exact approved replacement, not just
            # the path. Distinct edits on one run cannot share an old receipt.
            edit_fingerprint = "\n".join((extra["old_text"], extra["new_text"],
                                           str(extra["replace_all"])))
            identity += "\n" + hashlib.sha256(edit_fingerprint.encode("utf-8")).hexdigest()
        if extra.get("append") is True:
            # An append of the same bytes to the same path is not the call an
            # overwrite of those bytes is; the two must never share a ref.
            identity = identity + "\nappend"
        run_scope = PC_QUERY_RUN_SCOPE.get()
        if (op == "write" and extra.get("append") is not True
                and isinstance(run_scope, dict)
                and run_scope.get("write_overwrite_check") is True):
            extra["no_overwrite"] = True
            identity = identity + "\nno_overwrite"
            run_scope["write_overwrite_check"] = False
        if op == "list" and extra:
            identity += "\n" + json.dumps(extra, sort_keys=True, separators=(",", ":"))
        tool_call_ref = _pc_file_call_ref(owner[1], tool_id, identity)
        if op in ("write", "edit", "move", "delete", "mkdir"):
            _PC_ACTION_ATTEMPT.set({"operation": op, "path": path,
                                    "destination": extra.get("destination")})
        dispatch_id = resume_dispatch
        if dispatch_id is None:
            try:
                dispatched = await _signed_files_call(
                    service=service, request_factory=request_factory, secret=secret,
                    owner=owner, mode="dispatch",
                    payload={"op": op, "path": path, "tool_call_ref": tool_call_ref, **extra},
                )
            except ToolHandlerError as exc:
                if exc.code != "pc_run_stopped":
                    raise
                return {"ok": False, "event": "pc_run_stopped", "stage": "pc_run_stopped",
                        "stopped_by_owner": True, "tool_dispatched": False}
            dispatch = dispatched.get("dispatch")
            if (
                not isinstance(dispatch, dict)
                or dispatch.get("run_id") != owner[1]
                or dispatch.get("kind") != expected_kind
            ):
                raise ToolHandlerError(
                    "pc_files_dispatch_mismatch",
                    "PC file dispatch correlation failed",
                )
            dispatch_id = dispatch.get("dispatch_id")
            if not isinstance(dispatch_id, str) or not dispatch_id:
                raise ToolHandlerError(
                    "pc_files_dispatch_missing",
                    "PC file dispatch identifier unavailable",
                )
        emit_progress = _pc_progress_emitter(owner, dispatch_id, expected_kind)
        _PC_CALL_PROGRESS.set(emit_progress)
        emit_progress("accepted")
        if resume_dispatch is None and _file_receipt_mode():
            return _pc_files_queued(dispatch_id, tool_id)
        import asyncio

        async def _final_result():
            result = await _signed_files_call(
                service=service, request_factory=request_factory,
                secret=secret, owner=owner, mode="result",
                payload={"dispatch_id": dispatch_id},
            )
            final = result.get("dispatch")
            if (
                not isinstance(final, dict)
                or final.get("dispatch_id") != dispatch_id
                or final.get("run_id") != owner[1]
                or final.get("kind") != expected_kind
                or not isinstance(final.get("output"), str)
            ):
                raise ToolHandlerError(
                    "pc_files_output_missing",
                    "Verified PC file output is unavailable",
                )
            return final

        async def _first_chunk_fallback(admin_read: bool) -> dict[str, Any]:
            if _pc_image_path(path):
                # A picture over the single-read cap must not be answered by
                # the text range reader: it refuses the bytes and reports only
                # a size, which looks like a successful metadata reply.
                if admin_read:
                    # The administrator lane has no 20 MB image cap of ours.
                    # What is left is the transport's own refusal, and that is
                    # reported as itself — never as our cap.
                    raise ToolHandlerError(
                        "pc_file_too_large",
                        "PC transport refused the whole image read",
                    )
                raise ToolHandlerError(
                    "pc_image_too_large",
                    "Image is over the single-read cap; read a smaller capture",
                )
            # #6541의 첫 구간 경로를 그대로 쓴다: 첫 구간 + 전체 크기 +
            # next_offset. 새 읽기 방식을 만들지 않는다.
            chunk = await first_chunk({"path": path, "offset": 0})
            chunk["continued"] = True
            chunk["why"] = "file_over_single_read_cap"
            return chunk

        # 2026-11-04: the first answer waits a bounded time and then hands the
        # dispatch id back, so one MCP request is never held for the whole PC
        # command. A continuation asks at once; a fresh call polls every 2 s.
        # #6919: the deadline is anchored at the handler's entry (see
        # PC_FILES_WAIT_SECONDS); at least one status poll still happens.
        wait_limit = _pc_page_response_wait_seconds() if op == "list" else _pc_files_wait_seconds()
        wait_deadline = None if wait_limit is None else handler_started + wait_limit
        first_round = resume_dispatch is not None
        wait_supported = False if first_round else _pc_wait_protocol_seen()
        wait_refused = False
        seen_state = "pending"
        poll_seconds = 0.5
        while True:
            asked_wait = False
            wait_requested = None
            wait_started = 0.0
            if first_round:
                first_round = False
                payload = {"dispatch_id": dispatch_id}
            elif wait_supported:
                remaining = None if wait_deadline is None else wait_deadline - time.monotonic()
                wait_for = float(PC_FILES_WAIT_SECONDS) if remaining is None else remaining
                payload = _pc_status_wait_payload(dispatch_id, wait_for, seen_state)
                asked_wait = "wait" in payload
                if asked_wait:
                    wait_requested = float(payload["wait"])
                    wait_started = time.monotonic()
                else:
                    wait_supported = False
            else:
                # #6919: never sleep past the deadline. The idle gap before
                # the handback used to add up to 2 s on top of the budget;
                # now the last poll happens as soon as the budget is spent.
                # 대표 결정(2026-11-07): the status polls start fast and grow
                # (0.5 → 1 → 2 → …, capped at 5 s) so a waiting caller stops
                # hammering the host while the PC keeps running.
                await asyncio.sleep(max(0.0, poll_seconds if wait_deadline is None else min(poll_seconds, wait_deadline - time.monotonic())))
                poll_seconds = min(poll_seconds * 2, _PC_FILES_POLL_SECONDS_CAP)
                payload = {"dispatch_id": dispatch_id}
            observed = await _signed_files_call(
                service=service, request_factory=request_factory,
                secret=secret, owner=owner, mode="command_status",
                payload=payload,
            )
            if not wait_supported and not wait_refused and _pc_wait_protocol_seen():
                wait_supported = True
            honored = asked_wait and _pc_status_wait_honored()
            if asked_wait and not honored:
                wait_supported = False
                wait_refused = True
            row = observed.get("dispatch")
            if (
                not isinstance(row, dict)
                or row.get("dispatch_id") != dispatch_id
                or row.get("run_id") != owner[1]
                or row.get("kind") != expected_kind
            ):
                raise ToolHandlerError(
                    "pc_files_result_mismatch",
                    "PC file result correlation failed; do not replay",
                )
            if resume_dispatch is not None:
                # The dispatch names the folder it listed, so the continuation
                # projects the same way the first call would have.
                reported_path = row.get("file_path")
                if isinstance(reported_path, str) and reported_path:
                    path = reported_path
            if row.get("state") == "received":
                emit_progress("picked_up")
                # Owner-approved presentation: received means PC processing
                # in flight, not independently verified OS process creation.
                emit_progress("executing")
            if row.get("state") in ("done", "failed") and op in ("write", "edit", "move", "delete", "mkdir"):
                if row.get("termination") == "cancelled":
                    emit_progress("result")
                    return {
                        "ok": False, "event": "pc_run_stopped", "stage": "pc_run_stopped",
                        "stopped_by_owner": True, "execution_confirmed": False,
                    }
                from app.pc_action_verification import mutation_observation, verify_pc_action

                final = await _final_result()
                phone_observation = _phone_action_observation(
                    op, path, extra, final["output"], dispatch_id)
                if phone_observation is not None:
                    emit_progress("result")
                    return phone_observation
                account = _pc_write_result(final["output"])
                expected_content = None
                if op == "write" and isinstance(final.get("operation"), dict):
                    expected_content = final["operation"]
                verification = verify_pc_action(
                    operation=op, path=path, extra=extra, account=account,
                    expected_content=expected_content,
                    state=row["state"], termination=final.get("termination"),
                    exit_code=final.get("exit_code"),
                )
                # The postcondition result is tool data even when it failed.
                # The common driver sees it before producing the final answer.
                emit_progress("result")
                return mutation_observation(verification=verification, account=account,
                                            final=final, dispatch_id=dispatch_id)
            if row.get("state") == "failed":
                if op == "read":
                    # A failed read keeps its verified marker body in the same
                    # result store, so the model lane sees too_large/read_failed
                    # instead of an empty collapse. A missing body is still a
                    # bounded execution failure, never a completion.
                    try:
                        final = await _final_result()
                    except Exception:
                        raise ToolHandlerError(
                            "pc_files_execution_failed",
                            "PC executor reported failure",
                        ) from None
                    admin_read = final.get("read_unbounded") is True
                    if _pc_read_marker(final["output"]) == "too_large" and first_chunk is not None:
                        emit_progress("result")
                        return await _first_chunk_fallback(admin_read)
                    _raise_pc_read_failure(final["output"], path)
                raise ToolHandlerError(
                    "pc_files_execution_failed",
                    "PC executor reported failure",
                )
            if row.get("state") == "done":
                try:
                    final = await _final_result()
                    return await _project_pc_file_result(
                        op=op, path=path, final=final, dispatch_id=dispatch_id, granted=granted,
                        service=service, request_factory=request_factory, secret=secret, owner=owner,
                        emit_progress=emit_progress, first_chunk=first_chunk,
                        first_chunk_fallback=_first_chunk_fallback,
                    )
                except ToolHandlerError as exc:
                    if (op == "read" and first_chunk is not None
                            and exc.code == "pc_files_output_missing"):
                        emit_progress("result")
                        return await _first_chunk_fallback(False)
                    raise
            if row.get("state") not in ("pending", "received", "store_failed"):
                raise ToolHandlerError(
                    "pc_files_result_unknown",
                    "PC file result state unknown; do not replay",
                )
            if _file_receipt_mode():
                return _pc_files_running(dispatch_id, path, tool_id)
            if wait_deadline is not None and time.monotonic() >= wait_deadline:
                return _pc_files_running(dispatch_id, path, tool_id)
            if honored and row.get("state") in ("pending", "received"):
                state_now = row["state"]
                poll_seconds = await _pc_files_wait_pause(
                    honored=honored, seen_state=seen_state, row_state=state_now,
                    requested_wait=wait_requested, started_at=wait_started,
                    wait_deadline=wait_deadline, poll_seconds=poll_seconds,
                    clock=time.monotonic, sleep=asyncio.sleep,
                )
                seen_state = state_now
                continue
            if honored and row.get("state") == "store_failed":
                wait_supported = False
                wait_refused = True
                continue
            if wait_supported:
                seen_state = row["state"] if row.get("state") in ("pending", "received") else seen_state

    return handler
