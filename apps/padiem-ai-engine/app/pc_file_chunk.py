"""PC chunked range read handler."""
from __future__ import annotations

import json
import os
from typing import Mapping

from padiem_ai_core.pc_chunk_result import pc_chunk_projection as _pc_chunk_projection
from padiem_ai_core.pc_tool_limits import ADMIN_LIMITS, MEMBER_LIMITS
from padiem_ai_core.tool_runtime import ToolHandlerError
from kagent.pc_query_adapter import PC_QUERY_RUN_SCOPE, PC_READ_CHUNK_TOOL_ID

from .pc_file_refusal import _validate_pc_file_arguments
from .pc_file_result import _pc_file_call_ref
from .pc_file_transport import (
    _PC_CALL_PROGRESS,
    _PC_QUERY_OWNER,
    _bounded_pc_file_response,
    _file_receipt_mode,
    _pc_files_queued,
    _pc_progress_emitter,
    _signed_files_call,
)

#: One range read: the Engine's own setting, bounded by what one answer can
#: carry. A model that omits the length gets exactly this many units.
PC_CHUNK_DEFAULT_BYTES = 65_536
PC_CHUNK_MIN_BYTES = 4_096
PC_CHUNK_MAX_BYTES = 1_000_000


def pc_chunk_bytes() -> int:
    """The chunk setting, or the default when it is absent or unusable."""
    raw = os.environ.get("PADIEM_ENGINE_PC_CHUNK_BYTES")
    if raw is None:
        return PC_CHUNK_DEFAULT_BYTES
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return PC_CHUNK_DEFAULT_BYTES
    if value < PC_CHUNK_MIN_BYTES or value > PC_CHUNK_MAX_BYTES:
        return PC_CHUNK_DEFAULT_BYTES
    return value





def _make_pc_read_chunk_handler(*, service, request_factory, secret):
    """One range of one approved file; the file itself is never sent whole."""

    async def handler(arguments):
        owner = _PC_QUERY_OWNER.get()
        if (
            not isinstance(owner, tuple) or len(owner) != 4
            or not all(isinstance(v, str) and v for v in owner[:3])
            or (owner[3] is not None and not isinstance(owner[3], str))
        ):
            raise ToolHandlerError(
                "pc_files_admission_required", "Verified owner run is required",
            )
        if not isinstance(arguments, Mapping):
            raise ToolHandlerError("pc_chunk_arguments_invalid", "Invalid range arguments")
        scope = PC_QUERY_RUN_SCOPE.get()
        # Only the server-authored MCP gateway sets unbounded_wait from its
        # verified grade. Missing or non-True state keeps member selectors.
        limits = (ADMIN_LIMITS if isinstance(scope, dict) and scope.get("unbounded_wait") is True
                  else MEMBER_LIMITS)
        line_mode = "start_line" in arguments or "line_count" in arguments
        pdf_mode = "page" in arguments or "page_count" in arguments
        xlsx_mode = "sheet" in arguments or "range" in arguments
        xlsx_list_mode = "xlsx_list" in arguments
        keys = set(arguments)
        if sum((line_mode, pdf_mode, xlsx_mode, xlsx_list_mode)) > 1:
            raise ToolHandlerError("pc_chunk_arguments_invalid", "Mixed range selectors")
        if (line_mode and keys != {"path", "start_line", "line_count"}) or (
                pdf_mode and keys != {"path", "page", "page_count"}) or (
                xlsx_mode and keys != {"path", "sheet", "range"}) or (
                xlsx_list_mode and (keys != {"path", "xlsx_list"} or arguments["xlsx_list"] is not True)) or (
                not any((line_mode, pdf_mode, xlsx_mode, xlsx_list_mode))
                and keys not in ({"path", "offset"}, {"path", "offset", "length"})):
            raise ToolHandlerError("pc_chunk_arguments_invalid", "Mixed or incomplete ranges")
        path = _validate_pc_file_arguments({"path": arguments.get("path")})
        if xlsx_list_mode:
            if not path.lower().endswith(".xlsx"):
                raise ToolHandlerError("pc_chunk_arguments_invalid", "XLSX metadata requires an XLSX path")
            offset = length = start_line = line_count = page = page_count = sheet = cell_range = None
            reference = "%s\nxlsx_list" % path
            payload_range = {"xlsx_list": True}
        elif pdf_mode:
            from padiem_ai_core.pc_document_selectors import valid_pdf_selection
            page, page_count = arguments["page"], arguments["page_count"]
            # Grammar only. Chat authorizes the actual grade before the PC
            # command; the signed result states whether it was admin.
            if not valid_pdf_selection(page, page_count, max_page_count=limits.read_pdf_max_pages):
                raise ToolHandlerError("pc_chunk_arguments_invalid", "Invalid PDF page range")
            offset = length = start_line = line_count = sheet = cell_range = None
            reference = "%s\npdf\n%d\n%d" % (path, page, page_count)
            payload_range = {"page": page, "page_count": page_count}
        elif xlsx_mode:
            from padiem_ai_core.pc_document_selectors import valid_xlsx_selection
            sheet, cell_range = arguments["sheet"], arguments["range"]
            if not valid_xlsx_selection(sheet, cell_range, max_cells=limits.read_xlsx_max_cells):
                raise ToolHandlerError("pc_chunk_arguments_invalid", "Invalid XLSX sheet and cell range")
            offset = length = start_line = line_count = page = page_count = None
            reference = "%s\nxlsx\n%s\n%s" % (path, sheet, cell_range)
            payload_range = {"sheet": sheet, "range": cell_range}
        elif line_mode:
            page = page_count = sheet = cell_range = None
            start_line, line_count = arguments["start_line"], arguments["line_count"]
            if (type(start_line) is not int or not 1 <= start_line <= (1 << 40)
                    or type(line_count) is not int or not 1 <= line_count <= 1000):
                raise ToolHandlerError("pc_chunk_arguments_invalid", "Invalid line bounds")
            offset, length = None, None
            reference = "%s\nlines\n%d\n%d" % (path, start_line, line_count)
            payload_range = {"start_line": start_line, "line_count": line_count}
        else:
            offset = arguments["offset"]
            length = arguments.get("length", pc_chunk_bytes())
            start_line = line_count = page = page_count = sheet = cell_range = None
            if (type(offset) is not int or not 0 <= offset <= (1 << 40)
                    or type(length) is not int or not 0 < length <= PC_CHUNK_MAX_BYTES):
                raise ToolHandlerError("pc_chunk_arguments_invalid", "Invalid byte bounds")
            reference = "%s\n%d\n%d" % (path, offset, length)
            payload_range = {"offset": offset, "length": length}
        tool_call_ref = _pc_file_call_ref(owner[1], PC_READ_CHUNK_TOOL_ID, reference)
        dispatched = await _signed_files_call(
            service=service, request_factory=request_factory, secret=secret,
            owner=owner, mode="dispatch",
            payload={"op": "read_chunk", "path": path,
                     **payload_range, "tool_call_ref": tool_call_ref},
        )
        dispatch = dispatched.get("dispatch")
        if (
            not isinstance(dispatch, dict)
            or dispatch.get("run_id") != owner[1]
            or dispatch.get("kind") != "command"
        ):
            raise ToolHandlerError(
                "pc_files_dispatch_mismatch",
                "PC range dispatch correlation failed",
            )
        dispatch_id = dispatch.get("dispatch_id")
        if not isinstance(dispatch_id, str) or not dispatch_id:
            raise ToolHandlerError(
                "pc_files_dispatch_missing",
                "PC range dispatch identifier unavailable",
            )
        emit_progress = _pc_progress_emitter(owner, dispatch_id, "command")
        _PC_CALL_PROGRESS.set(emit_progress)
        emit_progress("accepted")
        if _file_receipt_mode():
            return _pc_files_queued(dispatch_id, PC_READ_CHUNK_TOOL_ID)
        import asyncio

        while True:
            await asyncio.sleep(2)
            observed = await _signed_files_call(
                service=service, request_factory=request_factory,
                secret=secret, owner=owner, mode="command_status",
                payload={"dispatch_id": dispatch_id},
            )
            row = observed.get("dispatch")
            if (
                not isinstance(row, dict)
                or row.get("dispatch_id") != dispatch_id
                or row.get("run_id") != owner[1]
                or row.get("kind") != "command"
            ):
                raise ToolHandlerError(
                    "pc_files_result_mismatch",
                    "PC range result correlation failed; do not replay",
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
                        "pc_chunk_output_missing",
                        "Verified PC range output is unavailable",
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
                            "pc_chunk_output_missing",
                            "Verified PC outcome is incomplete",
                        )
                elif isinstance(exit_code, bool) or not isinstance(exit_code, int):
                    raise ToolHandlerError(
                        "pc_chunk_output_missing",
                        "Verified PC outcome is incomplete",
                    )
                projection = _pc_chunk_projection(
                    final["output"], offset=offset, length=length,
                    start_line=start_line, line_count=line_count,
                    page=page, page_count=page_count, sheet=sheet, cell_range=cell_range,
                    xlsx_list=xlsx_list_mode, limits=(ADMIN_LIMITS if final.get("read_unbounded") is True else MEMBER_LIMITS),
                )
                emit_progress("result")
                return {
                    "dispatch_id": dispatch_id,
                    "output": json.dumps(
                        projection, ensure_ascii=False, separators=(",", ":"),
                    ),
                    "unit": projection["unit"],
                    "size_bytes": projection["size_bytes"],
                    "next_offset": projection.get("next_offset"),
                    "eof": projection["eof"],
                    "truncated": projection["truncated"],
                    "truncation_reason": projection["truncation_reason"],
                    "has_more": projection["has_more"],
                    "next_cursor": projection["next_cursor"],
                    "source_complete": projection["source_complete"],
                    **({"start_line": projection["start_line"],
                        "line_count": projection["line_count"]}
                       if line_mode else {}),
                    **({"partial": projection["partial"]} if "partial" in projection else {}),
                    # Page/cell records live in bounded output JSON, not a
                    # second copy in structured fields (which would double
                    # the 256 KiB document selection response).
                    **({key: projection[key] for key in (
                        "page", "page_count", "total_pages", "sheet",
                        "range", "cell_count") if key in projection}
                       if pdf_mode or xlsx_mode else {}),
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

    return _bounded_pc_file_response(handler, PC_READ_CHUNK_TOOL_ID)
