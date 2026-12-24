"""Closed, server-authored external-PC intent on the existing signed P01 wire.

This is provenance, not another device/tool grant. Browser and MCP arguments
must never be copied into this object wholesale. Existing admission and the
owner/device/path checks still authorize the actual tool invocation.
"""
from collections.abc import Mapping
import re

from .pc_browser_url import normalize_pc_browser_url
from .pc_document_selectors import valid_pdf_selection, valid_xlsx_selection
from .pc_file_receipts import ENGINE_FILE_RECEIPT_TOOLS, valid_file_fingerprint
from .pc_tool_limits import limits_for_admin
from .pc_walk_arguments import valid_list_page, valid_search_page


# Leave time for the gateway to record the receipt and return it through the edge.
# This is an HTTP response window. It is never sent to a PC executor.
MCP_RESPONSE_WAIT_SECONDS = 70  # tier-limit-keep: 3 gateway edge reply window; the job continues by handback

#: Rows per queue RPC, independent of the caller's complete history length.
PC_JOBS_RECENT_PAGE_SIZE = 200

PC_GATEWAY_TOOLS = {
    "claw.pc.list_files": {"path", "depth", "offset", "cursor"},
    "claw.pc.read_file": {"path"},
    # The optional mode names overwrite (the only behavior before it existed)
    # or append. Absent mode is the old whole-file write, byte for byte.
    "claw.pc.write_file": {"path", "content", "mode"},
    # #7065: change part of an existing file. Same write authority; the two
    # text arguments and the optional replace_all flag are the whole input.
    "claw.pc.edit_file": {"path", "old_text", "new_text", "replace_all"},
    "claw.pc.move_file": {"path", "destination"},
    "claw.pc.delete_file": {"path"},
    # One folder, not one file: the same write authority, one path argument.
    "claw.pc.mkdir": {"path"},
    # Read-only additions: the Engine's content search and one byte range of one
    # file. Neither carries anything but what it names.
    "claw.pc.search_contents": {"path", "cursor", "page_size", "cancel"},
    "claw.pc.search_files": {"path", "cursor", "page_size", "cancel"},
    "claw.pc.read_file_chunk": {"path", "offset", "length", "start_line", "line_count", "page", "page_count", "sheet", "range", "xlsx_list"},
    "claw.pc.browser_open": {"url"},
    "claw.pc.browser_read": set(),
    "claw.pc.browser_screenshot": set(),
    "claw.pc.browser_act": {"action", "text", "role", "name", "value"},
}
#: 2026-11-04: a read-only file tool may answer later than one MCP request
#: waits. The same tool then continues the dispatch it started, and this is the
#: only other argument shape those tools accept: a job id and nothing else.
#: A name/content search can outlast one request too, so it resumes the same way.
PC_GATEWAY_RESUME_TOOLS = frozenset({
    "claw.pc.list_files", "claw.pc.read_file", "claw.pc.search_files",
    "claw.pc.search_contents",
})
#: The tools whose search text travels beside the tool id, never as an argument.
PC_GATEWAY_SEARCH_TOOLS = frozenset({"claw.pc.list_files", "claw.pc.search_contents",
                                     "claw.pc.search_files"})
_PAGED_SEARCH_TOOLS = PC_GATEWAY_SEARCH_TOOLS - {"claw.pc.list_files"}
PC_GATEWAY_BROWSER_TOOLS = frozenset(name for name in PC_GATEWAY_TOOLS if name.startswith("claw.pc.browser_"))
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")
_PC_GATEWAY_JOB_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")


def parse_pc_gateway(value):
    if value is None:
        return None
    required = {"version", "source", "token_id", "request_id", "tool_id", "arguments"}
    if (not isinstance(value, Mapping) or not required <= set(value)
            or set(value) - required - {"approval_id", "search_query", "browser_context", "confirm_writes",
                                        "unbounded_wait", "response_due_ms", "file_receipt", "file_retry_fingerprint"}
            or type(value["version"]) is not int or value["version"] != 1
            or value["source"] != "mcp"):
        raise ValueError("Invalid PC gateway provenance")
    if "confirm_writes" in value and type(value["confirm_writes"]) is not bool:
        raise ValueError("Invalid PC gateway write confirmation policy")
    if "unbounded_wait" in value and type(value["unbounded_wait"]) is not bool:
        raise ValueError("Invalid PC gateway wait policy")
    if "response_due_ms" in value and (
        value.get("unbounded_wait") is not True or type(value["response_due_ms"]) is not int
        or not 0 < value["response_due_ms"] < 2**53
    ):
        raise ValueError("Invalid PC gateway response deadline")
    for key in ("token_id", "request_id", "approval_id"):
        if key in value and (not isinstance(value[key], str) or not _ID.fullmatch(value[key])):
            raise ValueError("Invalid PC gateway reference")
    tool = value["tool_id"]
    args = value["arguments"]
    if (not isinstance(tool, str) or tool not in PC_GATEWAY_TOOLS
            or not isinstance(args, Mapping)
            or any(not isinstance(item, str)
                   and not (tool == "claw.pc.edit_file" and key == "replace_all"
                            and isinstance(item, bool))
                   and not (tool == "claw.pc.read_file_chunk" and key in {"offset", "length", "start_line", "line_count", "page", "page_count"}
                            and type(item) is int)
                   and not (tool == "claw.pc.read_file_chunk" and key == "xlsx_list" and item is True)
                   and not (tool == "claw.pc.list_files" and key in {"depth", "offset"}
                            and type(item) is int)
                   and not (tool in _PAGED_SEARCH_TOOLS and (
                       key == "page_size" and type(item) is int
                       or key == "cancel" and type(item) is bool))
                   for key, item in args.items())):
        raise ValueError("Invalid PC gateway tool arguments")
    if "file_receipt" in value and (
        value["file_receipt"] is not True or tool not in ENGINE_FILE_RECEIPT_TOOLS
    ):
        raise ValueError("Invalid PC file receipt policy")
    if "file_retry_fingerprint" in value and (
        value.get("file_receipt") is not True or "job_id" in args
        or not valid_file_fingerprint(value["file_retry_fingerprint"])
    ):
        raise ValueError("Invalid PC file retry fingerprint")
    browser = tool in PC_GATEWAY_BROWSER_TOOLS
    if tool == "claw.pc.browser_act":
        if (not set(args) <= PC_GATEWAY_TOOLS[tool] or args.get("action") not in {"click", "type"}
                or not (args.get("text", "").strip() or args.get("name", "").strip())
                or (args.get("action") == "type" and not args.get("value"))):
            raise ValueError("Invalid PC browser action")
    elif tool in PC_GATEWAY_RESUME_TOOLS and set(args) == {"job_id"}:
        if _PC_GATEWAY_JOB_ID.fullmatch(args["job_id"]) is None:
            raise ValueError("Invalid PC gateway job id")
    elif set(args) != PC_GATEWAY_TOOLS[tool] and not (
            tool == "claw.pc.edit_file"
            and set(args) == PC_GATEWAY_TOOLS[tool] - {"replace_all"}) and not (
            tool == "claw.pc.write_file"
            and set(args) == PC_GATEWAY_TOOLS[tool] - {"mode"}) and not (
            # A range read may leave out the length, and it may leave out both
            # numbers entirely, which is the whole-file read it always was. A
            # listing may carry its depth the same way: the key set only grows
            # toward the admitted keys, and every value is re-checked below.
            tool in _PAGED_SEARCH_TOOLS | {"claw.pc.read_file_chunk", "claw.pc.list_files"}
            and {"path"} <= set(args)
            and set(args) <= PC_GATEWAY_TOOLS[tool]):
        raise ValueError("Invalid PC gateway tool arguments")
    if tool == "claw.pc.read_file_chunk":
        line_mode = "start_line" in args or "line_count" in args
        pdf_mode = "page" in args or "page_count" in args
        xlsx_mode = "sheet" in args or "range" in args
        xlsx_list_mode = "xlsx_list" in args
        if sum((line_mode, pdf_mode, xlsx_mode, xlsx_list_mode)) > 1:
            raise ValueError("Mixed PC range arguments")
        if xlsx_list_mode:
            if (set(args) != {"path", "xlsx_list"} or args["xlsx_list"] is not True
                    or not args["path"].lower().endswith(".xlsx")):
                raise ValueError("Invalid PC gateway XLSX metadata request")
        elif pdf_mode:
            if (set(args) != {"path", "page", "page_count"}
                    # Syntax-only here; the Chat authority enforces the grade.
                    or not valid_pdf_selection(args["page"], args["page_count"], max_page_count=None)):
                raise ValueError("Invalid PC gateway PDF range")
        elif xlsx_mode:
            if (set(args) != {"path", "sheet", "range"}
                    or not valid_xlsx_selection(args["sheet"], args["range"], max_cells=None)):
                raise ValueError("Invalid PC gateway XLSX range")
        elif line_mode:
            if (set(args) != {"path", "start_line", "line_count"}
                    or type(args["start_line"]) is not int
                    or not 1 <= args["start_line"] <= (1 << 40)
                    or type(args["line_count"]) is not int
                    or not 1 <= args["line_count"] <= 1000):
                raise ValueError("Invalid PC gateway line range")
        elif any(key in args and (type(args[key]) is not int or args[key] < 0)
                 for key in ("offset", "length")):
            raise ValueError("Invalid PC gateway tool arguments")
    if tool == "claw.pc.list_files" and not valid_list_page(
            args, limits_for_admin(value.get("unbounded_wait") is True)):
        raise ValueError("Invalid PC gateway tool arguments")
    if tool in _PAGED_SEARCH_TOOLS and not valid_search_page(args):
        raise ValueError("Invalid PC gateway tool arguments")
    # The optional write mode is one of two spellings; anything else is a
    # caller mistake, not a mode to guess.
    if tool == "claw.pc.write_file" and args.get("mode", "overwrite") not in (
            "overwrite", "append"):
        raise ValueError("Invalid PC gateway write mode")
    if browser:
        if "approval_id" in value or "search_query" in value:
            raise ValueError("Browser confirmation must use ordinary first-party conversation")
        if tool == "claw.pc.browser_open":
            normalize_pc_browser_url(args["url"])
    elif "path" in args and (not args["path"].strip()
                             or ("destination" in args and not args["destination"].strip())):
        raise ValueError("Invalid PC gateway path")
    if "browser_context" in value:
        context = value["browser_context"]
        if not browser or not isinstance(context, Mapping) or set(context) != {"url"}:
            raise ValueError("Invalid PC browser context")
        normalize_pc_browser_url(context["url"])
    if "search_query" in value and (tool not in PC_GATEWAY_SEARCH_TOOLS
            or not isinstance(value["search_query"], str) or not value["search_query"].strip()):
        raise ValueError("Invalid PC gateway search")
    result = {**dict(value), "arguments": dict(args)}
    if "browser_context" in result:
        result["browser_context"] = {"url": normalize_pc_browser_url(result["browser_context"]["url"])}
    return result


def is_pc_shell_job_operation(operation: object) -> bool:
    return (
        isinstance(operation, dict)
        and set(operation) == {"op", "detached"}
        and operation["op"] == "shell"
        and type(operation["detached"]) is bool
    )
