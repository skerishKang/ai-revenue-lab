"""Cursor and cancel on the Engine's real step handlers and gateway answer."""
from __future__ import annotations

import asyncio
import json

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_file_handler, pc_file_result, pc_file_search
from app.pc_gateway_action import PcGatewayAction


CURSOR = "walk_" + "a" * 32
SESSION = "walk_" + "b" * 32
OWNER = ("subject", "run", driver.CHAT_APP_ID, "device")


def _gateway(tool, arguments, search_query=None):
    data = {
        "version": 1, "source": "mcp", "token_id": "token-fixture", "request_id": "request-fixture",
        "tool_id": tool, "arguments": arguments, "unbounded_wait": True,
    }
    if search_query:
        data["search_query"] = search_query
    return PcGatewayAction(data)


class _Callback:
    def __init__(self, output):
        self.output = output
        self.dispatches = []

    async def __call__(self, *, owner, mode, payload, **kwargs):
        if mode == "dispatch":
            self.dispatches.append(payload)
            dispatch_id = "dsp_" + f"{len(self.dispatches):032x}"
        else:
            assert mode in {"command_status", "result"}
            dispatch_id = payload["dispatch_id"]
        return {"dispatch": {
            "dispatch_id": dispatch_id, "run_id": owner[1], "kind": "command",
            "state": "done", "termination": "no_exit_code", "exit_code": None,
            "output": json.dumps(self.output),
        }}


async def _invoke(action, handler, arguments):
    scope = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    owner = driver._PC_QUERY_OWNER.set(OWNER)
    try:
        decision = action.decision([])
        assert decision["arguments"] == arguments
        result = await asyncio.wait_for(handler(arguments), timeout=4)
        answer = action.decision([{"tool_id": action.value["tool_id"], "output": result}])
        return json.loads(answer["answer"])
    finally:
        driver._PC_QUERY_OWNER.reset(owner)
        driver.PC_QUERY_RUN_SCOPE.reset(scope)


def test_content_search_projects_empty_progress_page_and_cancels(monkeypatch):
    tool = driver.PC_SEARCH_CONTENT_TOOL_ID
    cb = _Callback({
        "ok": True, "engine": "bounded-stream", "office": "none", "count": 0, "entries": [],
        "status": "running", "truncation_reason": "scan_page_limit", "search_id": SESSION,
        "has_more": True, "next_cursor": CURSOR, "continuation_allowed": True,
    })
    monkeypatch.setattr(pc_file_search, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_search_handler(
        tool_id=tool, search_mode="content", service=None, request_factory=None, secret="",
    )
    first_args = {"path": "."}
    first = asyncio.run(_invoke(_gateway(tool, first_args, "needle"), handler, {
        **first_args, "query": "needle",
    }))
    assert first["status"] == "completed" and "더 있습니다" in first["answer"]
    assert first["output"]["entries"] == [] and first["output"]["has_more"] is True
    assert first["output"]["search_id"] == SESSION and first["output"]["next_cursor"] == CURSOR
    assert cb.dispatches[0]["path"] == "." and cb.dispatches[0]["search_mode"] == "content"

    cb.output = {"ok": True, "status": "cancellation_requested"}
    cancel_args = {"path": ".", "cursor": SESSION, "cancel": True}
    cancelled = asyncio.run(_invoke(_gateway(tool, cancel_args, "needle"), handler, {
        **cancel_args, "query": "needle",
    }))
    assert cancelled["status"] == "completed"
    assert cancelled["output"]["status"] == "cancellation_requested"
    assert cancelled["output"]["has_more"] is False
    assert cb.dispatches[1]["cursor"] == SESSION and cb.dispatches[1]["cancel"] is True
    assert cb.dispatches[0]["tool_call_ref"] != cb.dispatches[1]["tool_call_ref"]


def test_a_stopped_name_search_hands_back_its_resume_cursor(monkeypatch):
    """#106: a stop says how the remaining rows are still received."""
    tool = driver.PC_SEARCH_FILES_TOOL_ID
    resume = "walk_" + "c" * 32
    cb = _Callback({
        "ok": True, "status": "cancellation_requested",
        "search_id": resume, "next_cursor": resume, "continuation_allowed": True,
    })
    monkeypatch.setattr(pc_file_search, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_search_handler(
        tool_id=tool, search_mode="name", service=None, request_factory=None, secret="",
    )
    cancel_args = {"path": ".", "cursor": SESSION, "cancel": True}
    stopped = asyncio.run(_invoke(_gateway(tool, cancel_args, "needle"), handler, {
        **cancel_args, "query": "needle",
    }))
    assert stopped["status"] == "completed"
    assert "멈췄습니다" in stopped["answer"] and "next_cursor" in stopped["answer"]
    output = stopped["output"]
    assert output["status"] == "cancellation_requested"
    assert output["next_cursor"] == resume and output["search_id"] == resume
    assert output["continuation_allowed"] is True and output["has_more"] is True
    assert output["entries"] == [] and cb.dispatches[0]["cancel"] is True

    # The resume cursor is an ordinary page cursor: the remaining rows come
    # back from it, so the stop did not strand the search.
    cb.output = {
        "ok": True, "engine": "bounded-stream", "office": "none", "status": "running",
        "truncation_reason": "page_full", "entries": [], "count": 0, "has_more": True,
        "next_cursor": CURSOR, "continuation_allowed": True, "search_id": resume,
    }
    page_args = {"path": ".", "cursor": resume}
    page = asyncio.run(_invoke(_gateway(tool, page_args, "needle"), handler, {
        **page_args, "query": "needle",
    }))
    assert page["output"]["status"] == "running"
    assert cb.dispatches[1]["cursor"] == resume and "cancel" not in cb.dispatches[1]


def test_list_keeps_cursor_and_final_total_in_the_gateway_response(monkeypatch):
    tool = driver.PC_LIST_FILES_TOOL_ID
    args = {"path": "docs", "depth": 4}
    row = {"Name": "note.txt", "Length": 12, "relative_path": "a\\b\\c\\note.txt", "depth": 4}
    cb = _Callback({"ok": True, "offset": 200, "has_more": True, "next_cursor": CURSOR, "items": [row]})
    monkeypatch.setattr(pc_file_handler, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_file_handler(
        tool_id=tool, op="list", service=None, request_factory=None, secret="",
    )
    current = asyncio.run(_invoke(_gateway(tool, args), handler, args))
    assert current["status"] == "completed" and "더 있습니다" in current["answer"]
    page = current["output"]
    assert page["items"][0]["depth"] == 4 and page["items"][0]["path"] == row["relative_path"]
    assert page["next_cursor"] == CURSOR and page["has_more"] is True and "total" not in page

    cb.output = {"ok": True, "offset": 201, "has_more": False, "next_cursor": None, "items": [row]}
    next_args = {**args, "cursor": CURSOR}
    last = asyncio.run(_invoke(_gateway(tool, next_args), handler, next_args))["output"]
    assert last["total"] == 202 and last["has_more"] is False and "next_cursor" not in last
    assert cb.dispatches[1]["cursor"] == CURSOR and cb.dispatches[1]["depth"] == 4
    assert cb.dispatches[0]["tool_call_ref"] != cb.dispatches[1]["tool_call_ref"]


def test_member_list_still_denies_the_admin_depth_and_resume_cursor():
    with pytest.raises(driver.ToolHandlerError) as refused:
        driver._validate_pc_step_arguments("list", {"path": "docs", "depth": 4})
    assert refused.value.code == "pc_list_depth_invalid"
    with pytest.raises(driver.ToolHandlerError) as refused:
        driver._validate_pc_step_arguments("list", {"path": "docs", "depth": 3, "cursor": CURSOR})
    assert refused.value.code == "pc_list_cursor_invalid"


# -- folders the helper may not open and left out (#10273) -----------------------------------------
def _name_page(**extra):
    row = {"path": "문서\견적서.xlsx", "size_bytes": 10,
           "modified_utc": "2026-12-22T00:00:00.0000000Z", "content_state": "name_only",
           "line": None, "snippet": "", "reason": ""}
    return {"ok": True, "status": "completed", "truncation_reason": "none", "mode": "name",
            "query": "견적", "engine": "bounded-stream", "office": "none", "search_id": CURSOR,
            "next_cursor": None, "continuation_allowed": False, "has_more": False, "truncated": False,
            "scan_truncated": False, "time_truncated": False, "count": 1, "entries": [row], **extra}


def test_a_name_search_that_left_folders_out_says_so_in_its_answer(monkeypatch):
    tool = driver.PC_SEARCH_FILES_TOOL_ID
    cb = _Callback(_name_page(skipped_folders=2))
    monkeypatch.setattr(pc_file_search, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_search_handler(
        tool_id=tool, search_mode="name", service=None, request_factory=None, secret="",
    )
    args = {"path": "."}
    answer = asyncio.run(_invoke(_gateway(tool, args, "견적"), handler, {**args, "query": "견적"}))
    assert "열 수 없어 건너뛴 폴더 2개" in answer["answer"]
    assert answer["output"]["skipped_folders"] == 2
    assert "열 수 없어 건너뛴 폴더 2개" in answer["output"]["skipped_note"]
    assert "전부 찾아본 것처럼 말하지 마세요" in answer["output"]["skipped_note"]

    # The PowerShell command's own page carries no such count and gains nothing.
    cb.output = _name_page()
    plain = asyncio.run(_invoke(_gateway(tool, args, "견적"), handler, {**args, "query": "견적"}))
    assert "건너뛴 폴더" not in plain["answer"]
    assert "skipped_folders" not in plain["output"] and "skipped_note" not in plain["output"]


def test_a_stopped_search_that_left_folders_out_still_says_so(monkeypatch):
    tool = driver.PC_SEARCH_FILES_TOOL_ID
    cb = _Callback(_name_page(status="cancelled", skipped_folders=1, truncation_reason="cancelled"))
    monkeypatch.setattr(pc_file_search, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_search_handler(
        tool_id=tool, search_mode="name", service=None, request_factory=None, secret="",
    )
    args = {"path": "."}
    answer = asyncio.run(_invoke(_gateway(tool, args, "견적"), handler, {**args, "query": "견적"}))
    assert "검색을 중지했습니다" in answer["answer"]
    assert "열 수 없어 건너뛴 폴더 1개" in answer["answer"]
    assert answer["output"]["skipped_folders"] == 1


def test_a_deep_listing_page_that_left_folders_out_says_so(monkeypatch):
    tool = driver.PC_LIST_FILES_TOOL_ID
    args = {"path": "docs", "depth": 4}
    row = {"Name": "note.txt", "Length": 12, "relative_path": "a\b\note.txt", "depth": 4}
    cb = _Callback({"ok": True, "offset": 3, "has_more": False, "next_cursor": None, "truncated": False,
                    "skipped_folders": 1, "items": [row]})
    monkeypatch.setattr(pc_file_handler, "_signed_files_call", cb)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", cb)
    handler = driver._make_pc_file_handler(
        tool_id=tool, op="list", service=None, request_factory=None, secret="",
    )
    answer = asyncio.run(_invoke(_gateway(tool, args), handler, args))
    assert answer["output"]["skipped_folders"] == 1
    assert "열 수 없어 건너뛴 폴더 1개" in answer["answer"]
    assert "열 수 없어 건너뛴 폴더 1개" in answer["output"]["skipped_note"]


@pytest.mark.parametrize("bad", ["2", -1, True, 1.5])
def test_a_skipped_folder_count_that_is_not_a_count_is_refused(bad):
    with pytest.raises(driver.ToolHandlerError):
        driver._pc_search_projection(json.dumps(_name_page(skipped_folders=bad)), query="견적", mode="name")
    with pytest.raises(driver.ToolHandlerError):
        driver._pc_skipped_folders({"skipped_folders": bad})
