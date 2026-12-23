"""An HTTP handback releases only the waiter on the already-created PC job."""

import asyncio

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_file_chunk, pc_file_handler, pc_file_result, pc_file_search
from app import pc_mcp_response


JOB = "dsp_" + "a" * 32
RUN = "run_mcp_file_wait"


@pytest.mark.asyncio
async def test_dispatch_returns_its_id_when_admission_used_the_http_window():
    @pc_mcp_response.bounded_mcp_response
    async def observe(_args):
        pc_mcp_response.watch_mcp_dispatch({"status": "running", "job_id": JOB})
        await asyncio.Event().wait()

    scope = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True, "response_due_ms": 1})
    try:
        answer = await asyncio.wait_for(observe({}), timeout=1)
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(scope)
    assert answer == {"status": "running", "job_id": JOB}


def _handler(operation):
    wire = dict(service=object(), request_factory=object(), secret="test")
    if operation == "range":
        return driver._make_pc_read_chunk_handler(**wire)
    if operation == "search":
        return driver._make_pc_search_handler(
            tool_id=driver.PC_SEARCH_FILES_TOOL_ID, search_mode="name", **wire)
    tool_id = {"list": driver.PC_LIST_FILES_TOOL_ID, "read": driver.PC_READ_FILE_TOOL_ID,
               "edit": driver.PC_EDIT_FILE_TOOL_ID}[operation]
    handler = driver._make_pc_file_handler(tool_id=tool_id, op=operation, **wire)
    return driver._bounded_pc_file_response(handler, tool_id)


@pytest.mark.parametrize("operation,arguments,resume", [
    ("list", {"path": "."}, driver.PC_LIST_FILES_TOOL_ID),
    ("read", {"path": "notes.txt"}, driver.PC_READ_FILE_TOOL_ID),
    ("edit", {"path": "notes.txt", "old_text": "one", "new_text": "two"}, "pc_shell_read"),
    ("range", {"path": "notes.txt", "offset": 0, "length": 12}, "pc_shell_read"),
    ("search", {"query": "notes"}, driver.PC_SEARCH_FILES_TOOL_ID),
    ("search", {"job_id": JOB}, driver.PC_SEARCH_FILES_TOOL_ID),
])
@pytest.mark.asyncio
async def test_admin_receives_the_original_job_even_when_a_status_fetch_blocks(
        monkeypatch, operation, arguments, resume):
    loop = asyncio.get_running_loop()
    now = [loop.time()]
    start = now[0]
    job_finishes = start + 120
    real_sleep = asyncio.sleep
    calls = []
    kind = "read" if operation == "read" else "command"
    row = {"dispatch_id": JOB, "run_id": RUN, "kind": kind}

    async def no_delay(seconds):
        await real_sleep(0)

    async def call(*, mode, **kwargs):
        calls.append(mode)
        if mode == "dispatch":
            assert kwargs["payload"]["op"] in {"list", "read", "edit", "search", "read_chunk"}
            return {"dispatch": row}
        assert kwargs["payload"] == {"dispatch_id": JOB}
        if mode == "command_status":
            if now[0] < job_finishes:
                # A slow read-only HTTP lookup outlives the transport window.
                # Let the event loop deliver its timer before that lookup returns.
                now[0] = start + pc_mcp_response.MCP_RESPONSE_WAIT_SECONDS
                await real_sleep(0)
                await real_sleep(0)
                pytest.fail("the first response kept waiting on the PC")
            return {"dispatch": {**row, "state": "done", "file_path": "notes.txt"}}
        assert mode == "result"
        return {"dispatch": {**row, "output": "ready", "content_bytes": 5,
                             "result_sha256": "b" * 64, "content_sha256": "c" * 64,
                             "termination": "exited", "exit_code": 0}}

    monkeypatch.setattr(loop, "time", lambda: now[0])
    monkeypatch.setattr(asyncio, "sleep", no_delay)
    monkeypatch.setattr(pc_file_chunk, "_signed_files_call", call)
    monkeypatch.setattr(pc_file_handler, "_signed_files_call", call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", call)
    monkeypatch.setattr(pc_file_search, "_signed_files_call", call)
    owner = driver._PC_QUERY_OWNER.set(("subject", RUN, "padiem-chat", "device"))
    scope = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    try:
        result = await _handler(operation)(arguments)
        elapsed = now[0] - start
        assert elapsed == pytest.approx(pc_mcp_response.MCP_RESPONSE_WAIT_SECONDS, rel=0, abs=1e-6)
        assert elapsed < 80
        assert result["status"] == "running"
        assert result["job_id"] == JOB
        assert result["resume"] == {"tool": resume, "argument": "job_id", "job_id": JOB}
        assert calls == ([] if "job_id" in arguments else ["dispatch"]) + ["command_status"]
        if operation == "read":
            now[0] = job_finishes
            outcome = await _handler("read")({"job_id": JOB})
            assert outcome["execution_confirmed"] and outcome["content"] == "ready"
            assert calls.count("dispatch") == 1
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(scope)
        driver._PC_QUERY_OWNER.reset(owner)


@pytest.mark.asyncio
async def test_nested_range_submission_shares_the_first_window(monkeypatch):
    loop = asyncio.get_running_loop()
    start = loop.time()
    now = [start]
    monkeypatch.setattr(loop, "time", lambda: now[0])
    range_job = "dsp_" + "b" * 32

    @pc_mcp_response.bounded_mcp_response
    async def range_read(arguments):
        # The same call is still submitting the fallback as its window expires.
        now[0] = start + pc_mcp_response.MCP_RESPONSE_WAIT_SECONDS
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        pc_mcp_response.watch_mcp_dispatch({"status": "running", "job_id": range_job})
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        pytest.fail("the range poll started a new transport window")

    @pc_mcp_response.bounded_mcp_response
    async def whole_read(arguments):
        pc_mcp_response.watch_mcp_dispatch({"status": "running", "job_id": JOB})
        now[0] += 65
        return await range_read(arguments)

    scope = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    try:
        assert await whole_read({}) == {"status": "running", "job_id": range_job}
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(scope)
