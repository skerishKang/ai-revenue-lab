"""#9588: a slow queue call never makes a finished job's output look lost.

The read of a finished PC command goes through the queue door several times: the
job row, the original's pin, the begin/append/finish of the stored copy and the
page read. #9592 kept the bytes when the *finish* call timed out. Every other
step still turned one 8-second timeout into "finished, output not kept" (or
"no such job"), and a result parked in store_failed while it is stored again
read as a failed job and closed its run as failed.

These tests drive the real queue client and forwarding store over a mock
transport that times out exactly where the queue did. The first read must say
the job is still being finished (or that the status could not be read) and be
retryable; the next read must return the whole output.
"""
from __future__ import annotations

import asyncio
import base64
import codecs
import hashlib
import json

import httpx
import pytest

from app import mcp_gateway_shell as shell
from app.claw_local_task_result_projection import result_message_id
from app.queue_store_proxy import (
    QueueForwardingHistoryStore, QueueStoreClient, QueueUnavailable, queue_unanswered,
)
from _support.mcp_pc_shell import DEVICE, JOB_ID, RUN_ID, SUBJECT, TOKEN, UID, ReceiptStore, _request

SECRET = "queue-service-secret-0123456789abcdef"
ORIGIN = "http://127.0.0.1:8830"
CONVERSATION = "chat_" + "1" * 32
COMMAND = "oracle_mesh_cmd_" + "1" * 32
UPLOAD = "e" * 64


class FakeQueue:
    """The queue door: the job row, the stored-output upload and its pages."""

    def __init__(self, text: str, *, state="done"):
        self.raw = text.encode("utf-8")
        self.state = state
        self.committed = bytearray()
        self.finished = False
        self.calls: dict[str, int] = {}
        self.timeouts: dict[str, int] = {}
        self.single: dict[str, int] = {}
        self.refusals: set[str] = set()

    def time_out(self, method, from_call=1):
        """Every call of method from the nth on times out until recover()."""
        self.timeouts[method] = from_call

    def time_out_once(self, method, nth=1):
        """Only the nth call of method times out."""
        self.single[method] = nth

    def recover(self):
        self.timeouts.clear()

    def refuse(self, method):
        self.refusals.add(method)

    def row(self):
        return {
            "dispatch_id": JOB_ID, "user_id": UID, "device_id": DEVICE, "run_id": RUN_ID,
            "kind": "command", "state": self.state, "claimed": True,
            "termination": "exited", "exit_code": 0, "command_id": COMMAND,
            "revision_ref": "rev_1", "result_sha256": hashlib.sha256(self.raw).hexdigest(),
            "result_bytes": len(self.raw),
        }

    def ref(self):
        return {"handle": UPLOAD, "size": len(self.raw), "truncated": False}

    def answer(self, method, arguments):
        if method in ("get_oracle_mesh_dispatch_for_owner", "get_pc_output_dispatch_for_owner"):
            return self.row() if arguments["dispatch_id"] == JOB_ID and arguments["user_id"] == UID else None
        if method == "get_oracle_mesh_dispatch_pin":
            return self.row()
        if method == "begin_pc_output":
            assert arguments["sha256"] == hashlib.sha256(self.raw).hexdigest()
            return {"output_ref": self.ref()} if self.finished else {
                "upload_id": UPLOAD, "offset": len(self.committed)}
        if method in ("append_pc_output_parts", "append_pc_output"):
            # A part lands only at the committed end, so a resumed upload cannot double bytes.
            assert arguments["offset"] == len(self.committed)
            parts = arguments["data"] if method == "append_pc_output_parts" else [arguments["data"]]
            for part in parts:
                self.committed += base64.b64decode(part)
            return {"offset": len(self.committed)}
        if method == "finish_pc_output":
            assert bytes(self.committed) == self.raw
            self.finished = True
            return self.ref()
        if method == "read_pc_output":
            assert self.finished and arguments["handle"] == UPLOAD
            # Like the real store: never start or end inside a UTF-8 character.
            start = arguments["offset"]
            while start < len(self.raw) and self.raw[start] & 0xC0 == 0x80:
                start += 1
            data = self.raw[start:start + arguments["length"]]
            decoder = codecs.getincrementaldecoder("utf-8")()
            text = decoder.decode(data, final=start + len(data) == len(self.raw))
            while data and not text and start + len(data) < len(self.raw):
                # A window shorter than one character still finishes that character.
                following = self.raw[start + len(data):start + len(data) + 1]
                data += following
                text = decoder.decode(following, final=start + len(data) == len(self.raw))
            end = start + len(data) - len(decoder.getstate()[0])
            return {"handle": UPLOAD, "content": text, "offset": start,
                    "bytes_returned": end - start, "next_offset": end,
                    "committed_bytes": len(self.raw), "eof": end == len(self.raw)}
        raise AssertionError("unexpected queue method " + method)

    def client(self) -> QueueStoreClient:
        async def respond(request):
            payload = json.loads((await request.aread()).decode("utf-8"))
            method = payload["method"]
            count = self.calls[method] = self.calls.get(method, 0) + 1
            if (method in self.timeouts and count >= self.timeouts[method]
                    or self.single.get(method) == count):
                raise httpx.ReadTimeout("fixture queue read timeout")
            if method in self.refusals:
                return httpx.Response(502, json={"ok": False, "error": "queue_store_failed"})
            return httpx.Response(200, json={"ok": True, "result": self.answer(method, payload["arguments"])})

        def factory(**options):
            return httpx.AsyncClient(transport=httpx.MockTransport(respond), **options)

        return QueueStoreClient(origin=ORIGIN, service_secret=SECRET,
                                allow_loopback_http=True, client_factory=factory)


class ChatStore:
    """The conversation side under the forwarding store: the run and the pinned original."""

    def __init__(self, queue: FakeQueue, client: QueueStoreClient):
        self.queue = queue
        self.client = client
        self.seals = []

    async def get_claw_run(self, user_id, run_id):
        return {"run_id": RUN_ID, "conversation_id": CONVERSATION} if (user_id, run_id) == (UID, RUN_ID) else None

    async def read_oracle_mesh_original(self, *, user_id, dispatch_id, conversation_id, message_id):
        # The real store reads the pin through the queue door before the private copy.
        pin = await self.client.call("get_oracle_mesh_dispatch_pin", user_id=user_id, dispatch_id=dispatch_id)
        assert message_id == result_message_id(
            conversation_id=CONVERSATION, command_id=COMMAND, revision_ref="rev_1")
        return self.queue.raw, pin["result_sha256"]

    async def seal_connector_run(self, *, user_id, run_id, summary, status):
        self.seals.append(status)
        return True


def _identity():
    return {"user_id": UID, "device_id": DEVICE, "token_id": TOKEN}


def _rig(text, *, state="done"):
    queue = FakeQueue(text, state=state)
    client = queue.client()
    chat = ChatStore(queue, client)
    history = QueueForwardingHistoryStore(chat, client)
    receipts = ReceiptStore()
    receipts.job_id, receipts.identity = JOB_ID, _identity()
    return queue, chat, _request(history, receipts)


def _read(request, offset=0):
    return asyncio.run(shell.execute_pc_shell_read(
        request, identity=_identity(), subject_id=SUBJECT, arguments={"job_id": JOB_ID, "offset": offset}))


def _read_all(request):
    """Every byte of the output through successive reads that resume at next_offset."""
    pieces, offset = [], 0
    for _ in range(1000):
        page = _read(request, offset)
        assert page["status"] == "completed" and page.get("code") is None, page
        assert page["next_offset"] > offset, page
        pieces.append(page["output"])
        offset = page["next_offset"]
        if page["eof"]:
            return "".join(pieces)
    raise AssertionError("the output did not end")


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch):
    monkeypatch.setattr(shell, "PC_SHELL_READ_LONG_POLL_SECONDS", 0.05)
    monkeypatch.setattr(shell, "PC_SHELL_READ_PROBE_SECONDS", 0.01)


def _assert_finishing(result):
    assert result["status"] == "finishing", result
    assert result["code"] == shell.PC_OUTPUT_STAGING
    assert result["retryable"] is True
    assert result["output"] == "" and result["output_ref"] is None
    assert result["exit_code"] == 0


def test_queue_client_tells_no_answer_from_a_refusal():
    queue = FakeQueue("x")
    queue.time_out("get_pc_output_dispatch_for_owner")
    queue.refuse("get_oracle_mesh_dispatch_for_owner")
    client = queue.client()
    with pytest.raises(QueueUnavailable) as timed_out:
        asyncio.run(client.call("get_pc_output_dispatch_for_owner", user_id=UID, dispatch_id=JOB_ID))
    with pytest.raises(QueueUnavailable) as refused:
        asyncio.run(client.call("get_oracle_mesh_dispatch_for_owner", user_id=UID, dispatch_id=JOB_ID))
    assert queue_unanswered(timed_out.value) is True
    assert queue_unanswered(refused.value) is False
    assert refused.value.status_code == 502


def test_result_parked_for_a_store_retry_reads_as_finishing_and_keeps_its_run_open():
    queue, chat, request = _rig("parked output\r\n", state="store_failed")
    _assert_finishing(_read(request))
    assert chat.seals == []

    queue.state = "done"
    result = _read(request)
    assert result["status"] == "completed"
    assert result["output"] == "parked output\r\n"
    assert chat.seals == ["completed"]


def test_one_begin_timeout_is_absorbed_inside_the_same_read():
    """The read waits on a finishing job, so one slow queue call costs no output at all."""
    queue, _chat, request = _rig("hello from the PC\n")
    queue.time_out_once("begin_pc_output")
    result = _read(request)
    assert result["status"] == "completed", result
    assert result["output"] == "hello from the PC\n"
    assert queue.calls["begin_pc_output"] == 2


def test_begin_timeout_keeps_the_output_for_the_next_read():
    queue, _chat, request = _rig("hello from the PC\n")
    queue.time_out("begin_pc_output")
    _assert_finishing(_read(request))

    queue.recover()
    result = _read(request)
    assert result["status"] == "completed"
    assert result["output"] == "hello from the PC\n"
    assert result["output_ref"]["handle"] == UPLOAD


def test_append_timeout_mid_upload_resumes_at_the_committed_offset():
    text = "".join("%06d 출력 줄\n" % index for index in range(40_000))
    assert len(text.encode("utf-8")) > 8 * 65_536
    queue, _chat, request = _rig(text)
    queue.time_out("append_pc_output_parts", from_call=2)
    _assert_finishing(_read(request))
    assert 0 < len(queue.committed) < len(queue.raw)

    queue.recover()
    whole = _read_all(request)
    assert hashlib.sha256(whole.encode("utf-8")).hexdigest() == hashlib.sha256(queue.raw).hexdigest()
    assert bytes(queue.committed) == queue.raw


def test_pin_read_timeout_is_not_a_lost_output():
    queue, _chat, request = _rig("pinned output\n")
    queue.time_out("get_oracle_mesh_dispatch_pin")
    _assert_finishing(_read(request))

    queue.recover()
    result = _read(request)
    assert result["status"] == "completed"
    assert result["output"] == "pinned output\n"


def test_job_row_timeout_is_not_a_missing_job():
    queue, _chat, request = _rig("still here\n")
    queue.time_out("get_pc_output_dispatch_for_owner")
    result = _read(request)
    assert result["status"] == "unavailable", result
    assert result["code"] == "pc_job_status_unavailable"
    assert result["retryable"] is True
    assert result["job_id"] == JOB_ID

    queue.recover()
    result = _read(request)
    assert result["status"] == "completed"
    assert result["output"] == "still here\n"


def test_stored_page_timeout_keeps_status_handle_and_retry():
    queue, _chat, request = _rig("kept copy\n")
    queue.time_out("read_pc_output")
    result = _read(request)
    assert result["status"] == "completed"
    assert result["code"] == "pc_output_read_failed"
    assert result["retryable"] is True
    assert result["output_ref"]["handle"] == UPLOAD
    assert "보관되어 있습니다" in result["next"]

    queue.recover()
    result = _read(request)
    assert result["status"] == "completed"
    assert result["output"] == "kept copy\n"


def test_a_refused_upload_still_reports_the_missing_output():
    """Only a call the queue never answered is retried; a refusal keeps today's answer."""
    queue, _chat, request = _rig("refused\n")
    queue.refuse("begin_pc_output")
    result = _read(request)
    assert result["status"] == "completed"
    assert result["code"] == "pc_output_unavailable"
    assert result.get("retryable") is not True
