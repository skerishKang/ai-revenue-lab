"""PC file name and content search tools."""
from __future__ import annotations

import json
import time
from typing import Any, Mapping

from padiem_ai_core.pc_walk_arguments import SEARCH_CURSOR, SEARCH_PAGE_ROWS, valid_search_page
from padiem_ai_core.tool_runtime import ToolHandlerError
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE

from .pc_skipped_folders_note import SKIPPED_FOLDERS_KEY, skipped_folders_note
from .pc_file_result import (
    _check_pc_share_unavailable,
    _check_pc_walk_error,
    _pc_file_call_ref,
    _pc_list_folder_prefix,
    _pc_normalize_path,
    _pc_skipped_folders,
    _pc_structured_output,
)
from .pc_file_transport import (
    PC_FILES_WAIT_SECONDS,
    _PC_CALL_PROGRESS,
    _PC_FILES_POLL_SECONDS_CAP,
    _PC_QUERY_OWNER,
    _bounded_pc_file_response,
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

PC_SEARCH_ENGINES = frozenset({"everything", "ripgrep", "select-string", "list", "bounded-stream"})
PC_SEARCH_STATUSES = frozenset({"running", "completed", "truncated", "cancelled"})
PC_SEARCH_REASONS = frozenset({
    "none", "page_full", "page_time_limit", "scan_page_limit", "office_page_limit", "scan_total_limit",
    "session_time_limit", "result_limit", "directory_changed", "content_deferred",
    "cancelled",
})
PC_SEARCH_CONTENT_STATES = frozenset(
    {"matched", "name_only", "deferred", "not_downloaded", "partial"}
)
PC_SEARCH_OFFICE_READERS = frozenset({"none", "parser", "unavailable"})
#: One line the model may relay when the name search used the slow fallback.
PC_SEARCH_INSTALL_HINT = (
    "Everything(es.exe)를 설치하면 파일명 검색이 훨씬 빨라집니다."
)
PC_SEARCH_MAX_ROWS = SEARCH_PAGE_ROWS


def _pc_search_query(arguments) -> tuple[str, str, str | None, int | None]:
    """The search text, the folder ("" for every approved root), and paging.

    ``cursor`` continues an earlier page of the same folder (#8953 4B);
    ``page_size`` bounds one page. Both are absent on a plain search.
    """
    if (
        not isinstance(arguments, Mapping)
        or set(arguments) - {"query", "path", "cursor", "page_size", "cancel"}
        or "query" not in arguments
    ):
        raise ToolHandlerError(
            "pc_search_arguments_invalid", "A search text is required",
        )
    query = arguments.get("query")
    if (
        not isinstance(query, str) or any(ord(ch) < 32 for ch in query)
        or not 0 < len(query.strip()) <= 200
    ):
        raise ToolHandlerError(
            "pc_search_arguments_invalid", "A search text is required",
        )
    path = arguments.get("path", "")
    if (
        not isinstance(path, str) or len(path) > 2048
        or any(ord(ch) < 32 for ch in path)
    ):
        raise ToolHandlerError(
            "pc_search_arguments_invalid", "A search folder is invalid",
        )
    if not valid_search_page(arguments):
        raise ToolHandlerError(
            "pc_search_arguments_invalid", "A search page or cancellation is invalid",
        )
    path = path.strip()
    if path in ("", "."):
        path = ""
    return query.strip(), path, arguments.get("cursor"), arguments.get("page_size")




def _pc_search_projection(output: str, *, query: str, mode: str) -> dict[str, Any]:
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError) as exc:
        raise ToolHandlerError(
            "pc_search_output_invalid", "PC search result is not valid JSON",
        ) from exc
    _check_pc_share_unavailable(parsed)
    return _pc_search_fields(parsed, query=query, mode=mode)


def _pc_search_fields(parsed, *, query: str, mode: str) -> dict[str, Any]:
    """Bound the PC's search answer to the rows the model may see.

    The PC already caps itself at 50 rows; a larger or malformed answer is a
    refused result, never something to trim silently. Only the closed fields
    below cross this boundary — no absolute path, engine error text or file
    contents beyond one match line.
    """
    _check_pc_walk_error(parsed)
    if parsed == {"ok": True, "status": "cancellation_requested"}:
        return {"ok": True, "query": query, "mode": mode, "engine": "list",
                "status": "cancellation_requested", "has_more": False, "continuation_allowed": False,
                "count": 0, "entries": [], "truncated": False, "scan_truncated": False}
    if parsed.get("status") == "cancellation_requested" and parsed.get("ok") is True:
        # #106: a stopped walk hands back a resume cursor for the rows it had
        # not sent yet. The caller continues with it exactly like a page cursor;
        # without that cursor the search really did have nothing left.
        next_cursor = parsed.get("next_cursor")
        search_id = parsed.get("search_id")
        if (
            (next_cursor is not None and (
                not isinstance(next_cursor, str) or not SEARCH_CURSOR.fullmatch(next_cursor)))
            or (search_id is not None and (
                not isinstance(search_id, str) or not SEARCH_CURSOR.fullmatch(search_id)))
        ):
            raise ToolHandlerError(
                "pc_search_output_invalid", "PC search paging shape is invalid",
            )
        stopped = {
            "ok": True, "query": query, "mode": mode, "engine": "bounded-stream",
            "status": "cancellation_requested",
            "has_more": next_cursor is not None,
            "continuation_allowed": next_cursor is not None,
            "truncation_reason": "cancelled",
            "count": 0, "entries": [], "truncated": False, "scan_truncated": False,
        }
        if next_cursor is not None:
            stopped["next_cursor"] = next_cursor
        if isinstance(search_id, str):
            stopped["search_id"] = search_id
        return stopped
    entries = parsed.get("entries") if isinstance(parsed, dict) else None
    engine = parsed.get("engine") if isinstance(parsed, dict) else None
    office = parsed.get("office") if isinstance(parsed, dict) else None
    count = parsed.get("count") if isinstance(parsed, dict) else None
    if (
        not isinstance(parsed, dict) or parsed.get("ok") is not True
        or not isinstance(entries, list) or len(entries) > PC_SEARCH_MAX_ROWS
        or engine not in PC_SEARCH_ENGINES
        or office not in PC_SEARCH_OFFICE_READERS
        or type(count) is not int or count != len(entries)
    ):
        raise ToolHandlerError(
            "pc_search_output_invalid", "PC search result shape is invalid",
        )
    rows = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            raise ToolHandlerError(
                "pc_search_output_invalid", "PC search result shape is invalid",
            )
        path = entry.get("path")
        size = entry.get("size_bytes")
        modified = entry.get("modified_utc")
        state = entry.get("content_state")
        line = entry.get("line")
        snippet = entry.get("snippet")
        reason = entry.get("reason")
        byte_offset = entry.get("byte_offset")
        if (
            not isinstance(path, str) or not path
            or any(ord(ch) < 32 for ch in path)
            or type(size) is not int or size < 0
            or not isinstance(modified, str) or len(modified) > 64
            or state not in PC_SEARCH_CONTENT_STATES
            or (line is not None and (type(line) is not int or line < 0))
            or not isinstance(snippet, str) or len(snippet) > 200
            or (byte_offset is not None and (
                type(byte_offset) is not int or byte_offset < 0))
            or (
                reason not in (None, "")
                and (
                    not isinstance(reason, str) or len(reason) > 40
                    or not reason.isascii()
                    or any(ch not in "abcdefghijklmnopqrstuvwxyz0123456789_"
                           for ch in reason)
                )
            )
        ):
            raise ToolHandlerError(
                "pc_search_output_invalid", "PC search result shape is invalid",
            )
        row = {
            "path": path, "size_bytes": size, "modified_utc": modified,
            "content_state": state, "line": line, "snippet": snippet,
            "reason": reason or "",
        }
        if byte_offset is not None:
            # A text-file match start: the model can read that part directly.
            row["byte_offset"] = byte_offset
        rows.append(row)
    if not query:
        # A job-id continuation carries no query. The PC's own bounded result
        # echoes the original search text; use that echo instead of asking
        # the caller to repeat an argument the closed resume shape forbids.
        echoed = parsed.get("query")
        query = (echoed if isinstance(echoed, str) and 0 < len(echoed) <= 512
                 and not any(ord(ch) < 32 for ch in echoed) else "")
    # #8953 4B: a paged PC answer names its own state. A running page carries
    # next_cursor and continuation_allowed; a finished or cut search does not.
    status = parsed.get("status")
    paged = status is not None
    next_cursor = parsed.get("next_cursor")
    if paged and (
        status not in PC_SEARCH_STATUSES
        or parsed.get("truncation_reason") not in PC_SEARCH_REASONS
        or not isinstance(parsed.get("has_more"), bool)
        or not isinstance(parsed.get("continuation_allowed"), bool)
        or (next_cursor is not None and (
            not isinstance(next_cursor, str) or not SEARCH_CURSOR.fullmatch(next_cursor)))
        or parsed.get("continuation_allowed") != (next_cursor is not None)
    ):
        raise ToolHandlerError(
            "pc_search_output_invalid", "PC search paging shape is invalid",
        )
    result = {
        "ok": True, "query": query, "mode": mode, "engine": engine,
        "office": office,
        "count": len(rows),
        "truncated": parsed.get("truncated") is True,
        "scan_truncated": parsed.get("scan_truncated") is True,
        # The row or scan cut is the caller's has_more: more matching rows
        # exist on the PC than this bounded answer carried.
        "has_more": (parsed.get("has_more") is True if paged else (
            parsed.get("truncated") is True or parsed.get("scan_truncated") is True)),
        "entries": rows,
    }
    if paged:
        result["status"] = status
        result["truncation_reason"] = parsed.get("truncation_reason")
        result["continuation_allowed"] = parsed.get("continuation_allowed")
        if next_cursor is not None:
            result["next_cursor"] = next_cursor
        search_id = parsed.get("search_id")
        if isinstance(search_id, str) and SEARCH_CURSOR.fullmatch(search_id):
            result["search_id"] = search_id
    skipped = _pc_skipped_folders(parsed)
    if skipped is not None:
        result[SKIPPED_FOLDERS_KEY] = skipped
        note = skipped_folders_note(skipped)
        if note:
            # #10273: a page that left folders out must be told as such. The one
            # sentence the final answer has to pass on rides beside the count.
            result["skipped_note"] = note
    if mode == "name" and engine == "list":
        # Measured fallback: a full folder walk without Everything. The model
        # may relay this one line; nothing else about the PC changes.
        result["hint"] = PC_SEARCH_INSTALL_HINT
    return result


def _make_pc_search_handler(
    *, tool_id: str, search_mode: str, service, request_factory, secret,
):
    """One search step: the tool picks name or content, nothing else.

    The PC command is built by the Chat Worker from the approved root and the
    query only; this handler dispatches it, waits on the existing dispatch row
    and projects the bounded answer. It never re-sends a search.
    """

    async def handler(arguments):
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
                query, search_path, cursor, page_size = _pc_search_query(arguments)
            except ToolHandlerError:
                print("pc_files_chat_call mode=arguments stage=pc_search_arguments_invalid",
                      flush=True)
                raise
            # #8048: the external connector may name the search folder as an
            # absolute path inside an owner's registered drive. Fold it to the
            # same registered-relative spelling the list handler dispatches, so
            # both routes accept the same folder shapes. A path outside the
            # registered roots stays absolute and is refused by the prefix
            # check below — no widening of the owner's grant.
            search_path, search_granted = await _pc_normalize_path(
                search_path, owner=owner, service=service,
                request_factory=request_factory, secret=secret,
                context_box={}, granted=(),
            )
            if _pc_list_folder_prefix(search_path, search_granted) is None:
                print("pc_files_chat_call mode=arguments stage=pc_search_path_invalid",
                      flush=True)
                raise ToolHandlerError(
                    "pc_files_path_invalid", "이 경로는 연결된 PC에서 열어 둔 폴더 밖이거나 허용되지 않는 경로입니다. 승인 폴더 안의 절대 경로나 상대 경로를 사용하세요.",
                )
            # Each page is its own dispatch: the call ref keys the cursor and
            # size too, so a retry of one page replays it and the next page is new.
            call_key = search_mode + "\n" + query + "\n" + search_path
            payload = {
                "op": "search", "path": search_path or ".", "query": query,
                "search_mode": search_mode,
            }
            if cursor is not None or page_size is not None:
                call_key += "\n" + (cursor or "") + "\n" + str(page_size or "")
                if cursor is not None:
                    payload["cursor"] = cursor
                if page_size is not None:
                    payload["page_size"] = page_size
            if arguments.get("cancel") is True:
                call_key += "\ncancel"
                payload["cancel"] = True
            payload["tool_call_ref"] = _pc_file_call_ref(owner[1], tool_id, call_key)
            dispatched = await _signed_files_call(
                service=service, request_factory=request_factory, secret=secret,
                owner=owner, mode="dispatch", payload=payload,
            )
            dispatch = dispatched.get("dispatch")
            if (
                not isinstance(dispatch, dict)
                or dispatch.get("run_id") != owner[1]
                or dispatch.get("kind") != "command"
            ):
                raise ToolHandlerError(
                    "pc_files_dispatch_mismatch",
                    "PC search dispatch correlation failed",
                )
            dispatch_id = dispatch.get("dispatch_id")
            if not isinstance(dispatch_id, str) or not dispatch_id:
                raise ToolHandlerError(
                    "pc_files_dispatch_missing",
                    "PC search dispatch identifier unavailable",
                )
        else:
            # A continuation stages nothing. The dispatch id is the one the
            # first call handed back, and every ownership/result check below
            # still runs on it. The query is echoed by the PC result itself.
            dispatch_id, query, search_path = resume_dispatch, "", ""
            scope = PC_QUERY_RUN_SCOPE.get()
            if isinstance(scope, dict) and isinstance(scope.get("mcp_search_query"), str):
                query = scope["mcp_search_query"]
        emit_progress = _pc_progress_emitter(owner, dispatch_id, "command")
        _PC_CALL_PROGRESS.set(emit_progress)
        emit_progress("accepted")
        if resume_dispatch is None and _file_receipt_mode():
            return _pc_files_queued(dispatch_id, tool_id)
        # #8048: bound the first wait like every other read-only pc_* tool. The
        # search used to poll forever, holding one /api/mcp request for the whole
        # PC command (230 s → connector 502). After the budget, hand the dispatch
        # back as running with a job_id; the same tool resumes with that id.
        wait_limit = _pc_page_response_wait_seconds()
        wait_deadline = None if wait_limit is None else handler_started + wait_limit
        import asyncio

        first_round = resume_dispatch is not None and not _file_receipt_mode()
        wait_supported = False if first_round else _pc_wait_protocol_seen()
        wait_refused = False
        seen_state = "pending"
        poll_seconds = 0.5
        file_receipt = _file_receipt_mode()
        while True:
            asked_wait = False
            wait_requested = None
            wait_started = 0.0
            if first_round:
                first_round = False
                payload = {"dispatch_id": dispatch_id}
            elif not file_receipt and wait_supported:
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
                if not file_receipt:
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
                or row.get("kind") != "command"
            ):
                raise ToolHandlerError(
                    "pc_files_result_mismatch",
                    "PC search result correlation failed; do not replay",
                )
            if row.get("state") == "received":
                emit_progress("picked_up")
                emit_progress("executing")
            if row.get("state") == "failed":
                raise ToolHandlerError(
                    "pc_files_execution_failed",
                    "PC executor reported failure",
                )
            if row.get("state") == "done":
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
                    or final.get("kind") != "command"
                    or not isinstance(final.get("output"), str)
                ):
                    raise ToolHandlerError(
                        "pc_search_output_missing",
                        "Verified PC search output is unavailable",
                    )
                termination = final.get("termination")
                exit_code = final.get("exit_code")
                if termination not in (
                    "exited", "no_exit_code", "output_too_large",
                ):
                    raise ToolHandlerError(
                        "pc_files_execution_failed",
                        "PC executor reported failure",
                    )
                if exit_code is None:
                    if termination not in ("no_exit_code", "output_too_large"):
                        raise ToolHandlerError(
                            "pc_search_output_missing",
                            "Verified PC outcome is incomplete",
                        )
                elif isinstance(exit_code, bool) or not isinstance(exit_code, int):
                    raise ToolHandlerError(
                        "pc_search_output_missing",
                        "Verified PC outcome is incomplete",
                    )
                projection = _pc_search_fields(
                    await _pc_structured_output(
                        final=final, service=service,
                        request_factory=request_factory, secret=secret,
                        owner=owner, code="pc_search",
                    ),
                    query=query, mode=search_mode,
                )
                emit_progress("result")
                return {
                    "dispatch_id": dispatch_id,
                    "output": json.dumps(
                        projection, ensure_ascii=False, separators=(",", ":"),
                    ),
                    "count": projection["count"],
                    "truncated": projection["truncated"],
                    "scan_truncated": projection["scan_truncated"],
                    "engine": projection["engine"],
                    "result_sha256": final.get("result_sha256"),
                    "execution_confirmed": True,
                    "termination": termination,
                    "exit_code": exit_code,
                }
            if row.get("state") not in ("pending", "received", "store_failed"):
                raise ToolHandlerError(
                    "pc_files_result_unknown",
                    "PC file result state unknown; do not replay",
                )
            if file_receipt:
                return _pc_files_running(dispatch_id, search_path, tool_id)
            if wait_deadline is not None and time.monotonic() >= wait_deadline:
                # Each external request gets one wait window, even when resuming.
                state = PC_QUERY_RUN_SCOPE.get()
                if resume_dispatch is None or isinstance(state, dict) and "unbounded_wait" in state:
                    return _pc_files_running(dispatch_id, search_path, tool_id)
                wait_limit = _pc_files_wait_seconds()
                wait_deadline = None if wait_limit is None else time.monotonic() + wait_limit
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

    return _bounded_pc_file_response(handler, tool_id)
