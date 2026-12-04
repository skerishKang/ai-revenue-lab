"""#9124 item 11 part 2 (server): one page of a running detached job, read through the queue.

pc_shell_read of a running detached shell job asks the queue for one page, the PC's held
reply is checked against the page asked for, and only that page's bytes come back. A
page request is never a conversation message. The queue is a fake here; the queue's own
store is tested beside its code. Every wait has an end time.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
from types import SimpleNamespace

import pytest

from app import mcp_gateway_shell as shell
from app import pc_running_page as paging
from app.oracle_mesh_result_routes import _page_request_of, _page_result
from padiem_ai_core.pc_detached_page import PAGE_COMMAND_TEXT, PAGE_MAX_BYTES

OWNER = "usr_" + "a" * 32
JOB = "dsp_" + "e" * 32
RUN = "chat_pcq_" + "1" * 32
DATA = b"abcdef" + b"ghijkl"  # the job's output bytes from offset 6


def frame(offset, data, committed):
    return b"PADIEM_DETACHED_PART:%d:%d:%s\n" % (
        offset, committed, base64.b64encode(data))


class FakeQueue:
    """The queue's page side: a staged page request is answered by the PC at once, when asked to."""

    def __init__(self, answer=None):
        self.created = []
        self.frames = {}
        self.answer = answer or (lambda offset, length: frame(offset, DATA[offset - 6:offset - 6 + length], 18))

    async def create_oracle_mesh_page_dispatch(self, *, user_id, job_id, offset, length):
        self.created.append({"user_id": user_id, "job_id": job_id, "offset": offset, "length": length})
        dispatch_id = "dsp_" + format(len(self.created), "032x")
        reply = self.answer(offset, length)
        if reply is not None:
            self.frames[dispatch_id] = base64.b64encode(reply).decode("ascii")
        return dispatch_id

    async def read_oracle_mesh_page_result(self, *, dispatch_id):
        return self.frames.get(dispatch_id)


def _request(queue):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=queue)), state=SimpleNamespace())


IDENTITY = {"user_id": OWNER, "device_id": "device-a", "token_id": "tok-1"}


@pytest.fixture
def running_job(monkeypatch):
    operation = {"op": "shell", "detached": True}
    private = {"dispatch_id": JOB, "user_id": OWNER, "run_id": RUN, "kind": "command",
               "device_id": "device-a", "job_operation": operation}
    dispatch = {"dispatch_id": JOB, "run_id": RUN, "state": "pending", "claimed": True,
                "termination": None, "exit_code": None}

    async def authorize(request, *, identity, job_id, **_):
        return dict(private) if job_id == JOB and identity["user_id"] == OWNER else None

    async def row(request, *, uid, dispatch_id):
        return dict(dispatch) if dispatch_id == JOB else None

    async def no_browser(request, **_):
        return None

    monkeypatch.setattr(shell, "_authorize_job", authorize)
    monkeypatch.setattr(shell, "_dispatch_row", row)
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.2)
    import app.mcp_browser_job as browser_job
    monkeypatch.setattr(browser_job, "read_browser_job", no_browser)
    return private


def _read(queue, *, offset=6, length=6, job=JOB):
    return shell.execute_pc_shell_read(
        _request(queue), identity=IDENTITY, subject_id=OWNER,
        arguments={"job_id": job, "offset": offset, "length": length})


def test_a_running_detached_job_is_read_as_the_page_the_pc_held(running_job):
    queue = FakeQueue()
    result = asyncio.run(asyncio.wait_for(_read(queue), 5))
    assert result["status"] == "running"
    assert result["output"] == "abcdef"
    assert (result["offset"], result["bytes_returned"], result["next_offset"]) == (6, 6, 12)
    assert result["committed_bytes"] == 18 and result["eof"] is False
    assert "_paged" not in result
    assert queue.created == [{"user_id": OWNER, "job_id": JOB, "offset": 6, "length": 6}]


def test_the_next_read_continues_at_next_offset_and_each_read_asks_once(running_job):
    queue = FakeQueue()
    first = asyncio.run(asyncio.wait_for(_read(queue), 5))
    second = asyncio.run(asyncio.wait_for(_read(queue, offset=first["next_offset"]), 5))
    assert second["output"] == "ghijkl"
    assert (second["offset"], second["next_offset"]) == (12, 18)
    assert len(queue.created) == 2


def test_two_reads_at_once_each_get_their_own_page(running_job):
    queue = FakeQueue()

    async def both():
        return await asyncio.wait_for(asyncio.gather(_read(queue, offset=6, length=6),
                                                     _read(queue, offset=12, length=6)), 5)

    one, two = asyncio.run(both())
    assert one["output"] == "abcdef" and two["output"] == "ghijkl"
    assert sorted(call["offset"] for call in queue.created) == [6, 12]


def test_a_reply_for_another_offset_is_refused_and_returns_no_bytes(running_job):
    queue = FakeQueue(lambda offset, length: frame(0, DATA, 18))
    result = asyncio.run(asyncio.wait_for(_read(queue), 5))
    assert result["status"] == "unavailable" and result["code"] == paging.REFUSED_PAGE
    assert result.get("output", "") == "" and result.get("bytes_returned", 0) == 0


def test_a_reply_that_is_not_a_page_frame_is_refused(running_job):
    queue = FakeQueue(lambda offset, length: b"not a frame at all")
    result = asyncio.run(asyncio.wait_for(_read(queue), 5))
    assert result["status"] == "unavailable" and result["code"] == paging.REFUSED_PAGE


def test_a_page_the_pc_does_not_answer_in_time_reports_running_and_the_next_read_asks_again(running_job):
    queue = FakeQueue(lambda offset, length: None)
    first = asyncio.run(asyncio.wait_for(_read(queue), 5))
    assert first["status"] == "running" and first.get("output", "") == ""
    assert first["offset"] == 6 and first["next_offset"] == 6
    asyncio.run(asyncio.wait_for(_read(queue), 5))
    assert len(queue.created) == 2


def test_another_owners_job_is_denied_before_any_page_is_asked(running_job):
    queue = FakeQueue()
    request = _request(queue)
    result = asyncio.run(asyncio.wait_for(shell.execute_pc_shell_read(
        request, identity={**IDENTITY, "user_id": "usr_" + "b" * 32}, subject_id=OWNER,
        arguments={"job_id": JOB, "offset": 6, "length": 6}), 5))
    assert result["status"] == "denied"
    assert queue.created == []


def test_an_out_of_range_read_stages_nothing(running_job):
    for offset, length in ((-1, 6), (6, 0)):
        queue = FakeQueue()
        result = asyncio.run(asyncio.wait_for(shell._job_snapshot(
            _request(queue), identity=IDENTITY, subject_id=OWNER, job_id=JOB,
            offset=offset, length=length, paged=True), 5))
        assert result["status"] == "unavailable" and result.get("output", "") == ""
        assert queue.created == []


def test_an_oversize_read_is_clamped_to_one_page_and_the_rest_is_read_next(running_job):
    queue = FakeQueue(lambda offset, length: frame(offset, b"", 18))
    asyncio.run(asyncio.wait_for(_read(queue, offset=6, length=PAGE_MAX_BYTES * 2), 5))
    assert queue.created[0]["length"] == PAGE_MAX_BYTES


def test_the_start_path_never_stages_a_page(running_job):
    queue = FakeQueue()
    asyncio.run(asyncio.wait_for(shell._job_snapshot(
        _request(queue), identity=IDENTITY, subject_id=OWNER, job_id=JOB,
        offset=6, length=6), 5))
    assert queue.created == []


def test_a_job_that_is_not_a_detached_shell_is_not_paged(running_job, monkeypatch):
    running_job["job_operation"] = {"op": "shell", "detached": False}
    queue = FakeQueue()

    async def line(*_args, **_kwargs):
        return {}

    monkeypatch.setattr(shell, "pc_line_fields", line)
    result = asyncio.run(asyncio.wait_for(shell._job_snapshot(
        _request(queue), identity=IDENTITY, subject_id=OWNER, job_id=JOB,
        offset=6, length=6, paged=True), 5))
    assert queue.created == [] and result.get("output", "") == ""


# --- the reader itself -------------------------------------------------------------


def test_the_reader_names_the_queue_only_when_it_can_stage_and_hold_pages():
    async def none():
        return None

    assert asyncio.run(paging.read_running_job_page(
        SimpleNamespace(), user_id=OWNER, job_id=JOB, offset=6, length=6, wait_seconds=0.1)) is None
    queue = FakeQueue()
    refused = asyncio.run(paging.read_running_job_page(
        queue, user_id=OWNER, job_id=JOB, offset=-1, length=6, wait_seconds=0.1))
    assert refused == {"refused": paging.REFUSED_PAGE} and queue.created == []


def test_a_queue_that_cannot_stage_a_page_is_an_unavailable_page_not_a_crash():
    class Broken(FakeQueue):
        async def create_oracle_mesh_page_dispatch(self, **_):
            raise RuntimeError("queue down")

    result = asyncio.run(paging.read_running_job_page(
        Broken(), user_id=OWNER, job_id=JOB, offset=6, length=6, wait_seconds=0.1))
    assert result == {"refused": paging.UNAVAILABLE_PAGE}


# --- the result route ------------------------------------------------------------


class _Store:
    def __init__(self, *, operation=None, store_error=False, finish=True):
        self.operation = operation
        self.store_error = store_error
        self.finish = finish
        self.stored = []
        self.finished = []
        self.lookups = []

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        self.lookups.append(dispatch_id)
        return {"dispatch_id": dispatch_id, "job_operation": self.operation}

    async def record_oracle_mesh_first_result(self, *, dispatch_id, content_sha256, content_bytes,
                                              termination=None, exit_code=None):
        self.pinned = (dispatch_id, content_sha256, content_bytes)
        return True

    async def store_oracle_mesh_page_result(self, *, dispatch_id, frame_base64):
        if self.store_error:
            raise RuntimeError("store down")
        self.stored.append((dispatch_id, frame_base64))
        return True

    async def finish_oracle_mesh_dispatch(self, *, dispatch_id, outcome, **_):
        self.finished.append((dispatch_id, outcome))
        return self.finish


PAGE_OP = {"op": "output_page", "job_id": JOB, "offset": 6, "length": 6}
DISPATCH = {"dispatch_id": "dsp_" + "9" * 32, "user_id": OWNER, "run_id": RUN, "command_id": "cmd-9",
            "kind": "command", "command_text": PAGE_COMMAND_TEXT, "receipt_ref": None}


def test_a_page_request_is_recognised_only_by_its_operation_and_only_without_command_text():
    page_store = _Store(operation=PAGE_OP)
    assert asyncio.run(_page_request_of(page_store, DISPATCH)) == PAGE_OP
    shell_store = _Store(operation={"op": "shell", "detached": True})
    assert asyncio.run(_page_request_of(shell_store, DISPATCH)) is None
    typed = _Store(operation=PAGE_OP)
    assert asyncio.run(_page_request_of(typed, {**DISPATCH, "command_text": "Get-Date"})) is None
    assert typed.lookups == []


def _wire(raw, termination="exited"):
    return {"dispatch_id": DISPATCH["dispatch_id"], "nonce": "n" * 16, "termination": termination,
            "exit_code": 0, "content_utf8": raw.decode("utf-8"),
            "content_sha256": hashlib.sha256(raw).hexdigest(), "content_bytes": len(raw)}


def test_a_held_page_reply_is_kept_and_finished_without_a_conversation_message():
    store = _Store(operation=PAGE_OP)
    raw = frame(6, DATA[:6], 12)
    response = asyncio.run(_page_result(store, DISPATCH, _wire(raw), raw, "first", PAGE_OP))
    assert store.pinned == (DISPATCH["dispatch_id"], hashlib.sha256(raw).hexdigest(), len(raw))
    assert response.status_code == 200
    assert store.stored == [(DISPATCH["dispatch_id"], base64.b64encode(raw).decode("ascii"))]
    assert store.finished == [(DISPATCH["dispatch_id"], "done")]


@pytest.mark.parametrize("termination, raw, store_error, finish", [
    ("exited", frame(0, DATA[:6], 18), False, True),   # another page's frame
    ("timed_out", frame(6, DATA[:6], 18), False, True),
    ("exited", frame(6, DATA[:6], 18), True, True),     # store unavailable: retried
    ("exited", frame(6, DATA[:6], 18), False, False),   # queue did not finish it
])
def test_a_reply_that_is_not_kept_is_failed_or_retried_and_never_answered_as_done(termination, raw, store_error, finish):
    store = _Store(operation=PAGE_OP, store_error=store_error, finish=finish)
    response = asyncio.run(_page_result(store, DISPATCH, _wire(raw, termination), raw, "first", PAGE_OP))
    if store_error or not finish:
        assert response.status_code == 503
    else:
        assert response.status_code == 200
        assert store.finished == [(DISPATCH["dispatch_id"], "failed")]
    assert all(dispatch_id == DISPATCH["dispatch_id"] for dispatch_id, _ in store.stored) or store.stored == []


def test_a_json_shaped_page_reply_is_read_from_its_text_and_checked_the_same_way():
    store = _Store(operation=PAGE_OP)
    raw = frame(6, DATA[:6], 18)
    response = asyncio.run(_page_result(store, DISPATCH, _wire(raw), None, "first", PAGE_OP))
    assert response.status_code == 200
    assert store.stored == [(DISPATCH["dispatch_id"], base64.b64encode(raw).decode("ascii"))]


def test_a_reply_whose_bytes_differ_from_its_declared_digest_is_untrusted_and_not_pinned():
    store = _Store(operation=PAGE_OP)
    raw = frame(6, DATA[:6], 18)
    wire = {**_wire(raw), "content_sha256": "0" * 64}
    response = asyncio.run(_page_result(store, DISPATCH, wire, raw, "first", PAGE_OP))
    assert response.status_code == 400
    assert not hasattr(store, "pinned") and store.stored == [] and store.finished == []


class ReportQueue(FakeQueue):
    def __init__(self, reports):
        super().__init__()
        self.reports = iter(reports)
        self.reads = []
        self.last = None

    async def read_helper_shell_page(self, **arguments):
        self.reads.append(arguments)
        self.last = next(self.reports, self.last)
        if self.last is None:
            return None
        return base64.b64encode(self.last).decode("ascii")


def _wait_read(queue, *, wait=1, identity=IDENTITY, offset=6):
    return shell.execute_pc_shell_read(
        _request(queue), identity=identity, subject_id=OWNER,
        arguments={"job_id": JOB, "offset": offset, "length": 6, "wait_seconds": wait})


def test_wait_seconds_is_optional_and_uses_the_existing_reply_window():
    base = {"job_id": JOB}
    assert shell.normalize_pc_shell_read_arguments(base) == {
        "job_id": JOB, "offset": 0, "length": shell.PC_SHELL_READ_DEFAULT_BYTES}
    for seconds in (0, 1, int(shell.PC_SHELL_READ_LONG_POLL_SECONDS)):
        assert shell.validate_pc_shell_read_arguments({**base, "wait_seconds": seconds})
        assert shell.normalize_pc_shell_read_arguments({**base, "wait_seconds": seconds})["wait_seconds"] == seconds
    for seconds in (-1, True, 0.5, int(shell.PC_SHELL_READ_LONG_POLL_SECONDS) + 1):
        assert not shell.validate_pc_shell_read_arguments({**base, "wait_seconds": seconds})
    assert not shell.validate_pc_shell_read_arguments(
        {**base, "wait_seconds": 1, "wait_ms": 1}, session_enabled=True)


def test_server_wait_returns_new_output_without_a_pc_page(running_job, monkeypatch):
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.01)
    queue = ReportQueue([None, frame(6, b"abcdef", 12)])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue), 5))
    assert result["status"] == "running"
    assert result["output"] == "abcdef" and result["next_offset"] == 12
    assert len(queue.reads) == 2 and queue.created == []
    assert queue.reads[0] == {"user_id": OWNER, "dispatch_id": JOB, "offset": 6, "length": 6}


def test_server_wait_returns_when_job_ends(running_job, monkeypatch):
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.01)
    original = shell._dispatch_row
    calls = []

    async def row(*args, **kwargs):
        current = await original(*args, **kwargs)
        calls.append(current)
        if len(calls) == 2:
            return {**current, "state": "done", "termination": "exited", "exit_code": 0,
                    "result_bytes": 0, "result_sha256": hashlib.sha256(b"").hexdigest()}
        return current

    monkeypatch.setattr(shell, "_dispatch_row", row)
    queue = ReportQueue([None])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue, offset=0), 5))
    assert result["status"] == "completed" and result["eof"] is True
    assert result["exit_code"] == 0 and len(calls) == 2
    assert len(queue.reads) == 1 and queue.created == []


def test_server_wait_timeout_and_zero_wait_have_no_pc_calls(running_job, monkeypatch):
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.01)
    queue = ReportQueue([None])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue), 5))
    assert result["status"] == "running" and result["output"] == ""
    assert result["next_offset"] == 6 and len(queue.reads) > 1 and queue.created == []
    queue = ReportQueue([None])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue, wait=0), 5))
    assert result["status"] == "running" and len(queue.reads) == 1 and queue.created == []


def test_server_wait_rechecks_owner_and_never_reads_foreign_inbox(running_job):
    queue = ReportQueue([frame(6, b"abcdef", 12)])
    result = asyncio.run(asyncio.wait_for(_wait_read(
        queue, identity={**IDENTITY, "user_id": "usr_" + "b" * 32}), 5))
    assert result["status"] == "denied" and queue.reads == [] and queue.created == []


def test_server_wait_does_not_return_a_partial_utf8_character(running_job, monkeypatch):
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.01)
    data = "한".encode()
    queue = ReportQueue([frame(6, data[:2], 8), frame(6, data, 9)])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue), 5))
    assert result["output"] == "한" and result["next_offset"] == 9
    assert len(queue.reads) == 2 and queue.created == []


def test_server_wait_is_not_a_session_or_file_operation(running_job):
    running_job["job_operation"] = {"op": "session"}
    queue = ReportQueue([None])
    result = asyncio.run(asyncio.wait_for(_wait_read(queue), 5))
    assert result["code"] == "pc_shell_wait_not_supported"
    assert queue.reads == [] and queue.created == []
