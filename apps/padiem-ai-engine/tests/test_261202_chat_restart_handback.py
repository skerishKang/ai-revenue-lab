"""#261202: a job the PC queue already holds is handed back when Chat stops answering.

Chat restarts while an administrator's connector call waits in the Engine. The Engine reaches
Chat for every step of a PC file tool, so its next status read fails. That turned the tool call
into a refusal although the job was running, and left the caller nothing to read it by. The call
now ends with the handback a due response gives - the job id and how to read it - and the read
after the restart continues that job: the work is dispatched once.

Before the queue accepted anything there is no job to hand back, an answer that refuses is still
a refusal, and a member's call, which has no response window, is unchanged.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_mcp_response
from padiem_ai_core.tool_runtime import ToolHandlerError

JOB = "dsp_" + "a" * 32
RUN = "run_chat_restart"


class _Chat:
    """Chat as the Engine reaches it: it can stop answering, as it does while it restarts."""

    def __init__(self, kind, *, stops_after_accepting=False):
        self.kind = kind
        self.answering = True
        self.stops_after_accepting = stops_after_accepting
        self.refuses_status = False
        self.asked = []

    async def fetch(self, request):
        mode = json.loads(request["body"])["mode"]
        self.asked.append(mode)
        if not self.answering:
            raise ConnectionRefusedError("nothing listens on the port")
        row = {"dispatch_id": JOB, "run_id": RUN, "kind": self.kind}
        if mode == "dispatch":
            self.answering = not self.stops_after_accepting
            return _answer(200, {"ok": True, "dispatch": row})
        if mode == "command_status":
            if self.refuses_status:
                return _answer(403, {"ok": False, "error": {"code": "pc_scope_denied"}})
            return _answer(200, {"ok": True, "dispatch": {**row, "state": "done", "file_path": "notes.txt"}})
        assert mode == "result"
        return _answer(200, {"ok": True, "dispatch": {
            **row, "output": "ready", "content_bytes": 5, "result_sha256": "b" * 64,
            "content_sha256": "c" * 64, "termination": "exited", "exit_code": 0}})


def _answer(status, body):
    async def text():
        return json.dumps(body)

    return SimpleNamespace(status=status, text=text)


def _handler(operation, chat):
    wire = dict(service=chat, secret="s" * 32,
                request_factory=lambda url, **kwargs: SimpleNamespace(js_object={"body": kwargs["body"]}))
    if operation == "range":
        return driver._make_pc_read_chunk_handler(**wire)
    if operation == "search":
        return driver._make_pc_search_handler(
            tool_id=driver.PC_SEARCH_FILES_TOOL_ID, search_mode="name", **wire)
    tool_id = {"list": driver.PC_LIST_FILES_TOOL_ID, "read": driver.PC_READ_FILE_TOOL_ID,
               "edit": driver.PC_EDIT_FILE_TOOL_ID}[operation]
    handler = driver._make_pc_file_handler(tool_id=tool_id, op=operation, **wire)
    return driver._bounded_pc_file_response(handler, tool_id)


@pytest.fixture
def administrator_call(monkeypatch):
    """One administrator's connector call inside the Engine; the status polls do not sleep."""
    real_sleep = asyncio.sleep

    async def no_delay(seconds):
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", no_delay)
    owner = driver._PC_QUERY_OWNER.set(("subject", RUN, "padiem-chat", "device"))
    scope = driver.PC_QUERY_RUN_SCOPE.set({"unbounded_wait": True})
    yield
    driver.PC_QUERY_RUN_SCOPE.reset(scope)
    driver._PC_QUERY_OWNER.reset(owner)


@pytest.mark.parametrize("operation,arguments,resume", [
    ("list", {"path": "."}, driver.PC_LIST_FILES_TOOL_ID),
    ("read", {"path": "notes.txt"}, driver.PC_READ_FILE_TOOL_ID),
    ("edit", {"path": "notes.txt", "old_text": "one", "new_text": "two"}, "pc_shell_read"),
    ("range", {"path": "notes.txt", "offset": 0, "length": 12}, "pc_shell_read"),
    ("search", {"query": "notes"}, driver.PC_SEARCH_FILES_TOOL_ID),
])
async def test_an_accepted_job_is_handed_back_when_chat_stops_answering(
        administrator_call, operation, arguments, resume):
    chat = _Chat("read" if operation == "read" else "command", stops_after_accepting=True)
    result = await _handler(operation, chat)(arguments)
    assert result["status"] == "running"
    assert result["job_id"] == JOB
    assert result["resume"] == {"tool": resume, "argument": "job_id", "job_id": JOB}
    assert chat.asked == ["dispatch", "command_status"]


async def test_the_read_after_the_restart_continues_the_job_and_dispatches_nothing(administrator_call):
    chat = _Chat("read", stops_after_accepting=True)
    cut = await _handler("read", chat)({"path": "notes.txt"})
    chat.answering = True
    outcome = await _handler("read", chat)({cut["resume"]["argument"]: cut["resume"]["job_id"]})
    assert outcome["execution_confirmed"] and outcome["content"] == "ready"
    assert chat.asked.count("dispatch") == 1
    assert chat.asked == ["dispatch", "command_status", "command_status", "result"]


async def test_nothing_is_handed_back_before_a_job_was_accepted(administrator_call):
    chat = _Chat("read")
    chat.answering = False
    with pytest.raises(ToolHandlerError) as refused:
        await _handler("read", chat)({"path": "notes.txt"})
    assert refused.value.code == "pc_files_unavailable"
    assert chat.asked == ["dispatch"]


async def test_an_answer_that_refuses_is_still_a_refusal(administrator_call):
    chat = _Chat("read")
    chat.refuses_status = True
    with pytest.raises(ToolHandlerError) as refused:
        await _handler("read", chat)({"path": "notes.txt"})
    assert refused.value.code != "pc_files_unavailable"
    assert chat.asked == ["dispatch", "command_status"]


async def test_a_member_call_has_no_response_window_and_is_unchanged(administrator_call):
    scope = driver.PC_QUERY_RUN_SCOPE.set({})
    try:
        chat = _Chat("read", stops_after_accepting=True)
        with pytest.raises(ToolHandlerError) as refused:
            await _handler("read", chat)({"path": "notes.txt"})
    finally:
        driver.PC_QUERY_RUN_SCOPE.reset(scope)
    assert refused.value.code == "pc_files_unavailable"


def _not_answered(exc):
    return isinstance(exc, ConnectionError)


async def test_a_fallback_job_is_handed_back_only_once_it_was_accepted(administrator_call):
    """A whole read that falls back to a range read: the first job is over, the second is the one."""
    range_job = "dsp_" + "b" * 32
    accepted = [False]

    async def range_read(arguments):
        if accepted[0]:
            pc_mcp_response.watch_mcp_dispatch({"status": "running", "job_id": range_job})
        raise ConnectionRefusedError("nothing listens on the port")

    async def whole_read(arguments):
        pc_mcp_response.watch_mcp_dispatch({"status": "running", "job_id": JOB})
        return await pc_mcp_response.bounded_mcp_response(range_read, unanswered=_not_answered)(arguments)

    call = pc_mcp_response.bounded_mcp_response(whole_read, unanswered=_not_answered)
    with pytest.raises(ConnectionRefusedError):
        await call({})
    accepted[0] = True
    assert await call({}) == {"status": "running", "job_id": range_job}
