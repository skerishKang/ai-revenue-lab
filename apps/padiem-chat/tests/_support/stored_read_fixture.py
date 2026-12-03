"""A stored large read on a fake queue: the copy, the Engine's lookup, and pc_shell_read.

Shared by the ops issue 102 tests and the #9365 reply-size tests. Each part of the copy is
charged its production time on a fake clock, so the lookups can be checked against the 60 s
window, and the queue's output store commits part by part as the real one does.
"""
from __future__ import annotations

import asyncio
import base64
import codecs
import hashlib
import json
from types import SimpleNamespace

from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app import member_grade_access
from app.oracle_mesh_engine_output import _engine_pc_result_body
from app.orchestration_bridge import B62EngineOrchestrationBridge
from app.queue_store_proxy import QueueForwardingHistoryStore
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

USER = "usr_" + "a" * 32
SUBJECT = "sub_" + "b" * 32
DEVICE = "dev_" + "c" * 24
TOKEN = "mcp_" + "d" * 32
JOB = "dsp_" + "e" * 32
RUN = "mcp_file_" + "f" * 32
CHAT = "chat_" + "1" * 32
PART_SECONDS = 0.3  # one append_pc_output in the 12-03 journal took 0.23-0.37 s
WINDOW_SECONDS = 60  # the Engine's call to Chat and the connector's wait both end here


def _file_text(lines: int) -> str:
    """The checked file: 72 UTF-8 bytes per line, Korean words in each."""
    rows = []
    for number in range(1, lines + 1):
        head = f"{number:06d} 한글 줄 점검 "
        rows.append(head + "x" * (71 - len(head.encode("utf-8"))) + "\n")
    return "".join(rows)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class _Queue:
    """The queue's side: rows, and an output store that commits part by part."""

    def __init__(self, clock, *, raw, state):
        digest = hashlib.sha256(raw).hexdigest()
        self.clock, self.appends, self.appended = clock, 0, 0
        self.uploads, self.meta, self.refs, self.blobs = {}, {}, {}, {}
        self.public = {"dispatch_id": JOB, "user_id": USER, "run_id": RUN, "kind": "read",
                       "command_id": "oracle_mesh_cmd_" + "2" * 32, "revision_ref": "rev_1",
                       "tool_request_ref": None, "result_sha256": digest, "result_bytes": len(raw),
                       "termination": "exited", "exit_code": 0, "state": state}
        self.private = {"dispatch_id": JOB, "user_id": USER, "device_id": DEVICE, "run_id": RUN,
                        "kind": "read", "state": state, "result_sha256": digest,
                        "result_bytes": len(raw), "_mcp_start_tool": "pc_read"}

    async def call(self, method, **arguments):
        return getattr(self, method)(**arguments)

    def get_oracle_mesh_dispatch_for_owner(self, **_):
        return dict(self.public)

    def get_pc_output_dispatch_for_owner(self, **_):
        return dict(self.private)

    def begin_pc_output(self, *, source, size, sha256, dispatch_id="", **owner):
        upload = hashlib.sha256(json.dumps([source, dispatch_id, sha256],
                                           separators=(",", ":")).encode()).hexdigest()
        if upload in self.refs:
            return {"output_ref": self.refs[upload]}
        self.meta[upload] = (size, sha256)
        return {"upload_id": upload, "offset": len(self.uploads.setdefault(upload, bytearray()))}

    def append_pc_output(self, *, upload_id, offset, data, **owner):
        self.clock.now += PART_SECONDS
        self.appends += 1
        stored, raw = self.uploads[upload_id], base64.b64decode(data)
        assert offset == len(stored), "a part must start at the committed offset"
        stored.extend(raw)
        self.appended += len(raw)
        return {"offset": len(stored)}

    def finish_pc_output(self, *, upload_id, **owner):
        stored, (size, digest) = bytes(self.uploads.pop(upload_id)), self.meta[upload_id]
        assert len(stored) == size and hashlib.sha256(stored).hexdigest() == digest
        ref = {"handle": upload_id, "size": size, "truncated": True,
               "head": stored[:1638].decode("utf-8", "ignore"),
               "tail": stored[-2458:].decode("utf-8", "ignore")}
        self.refs[upload_id], self.blobs[upload_id] = ref, stored
        return ref

    def read_pc_output(self, *, handle, offset, length, **owner):
        # Mirrors the store's read_page: one window, and when no character completes in it,
        # the character the window cut is finished, so a small request always advances.
        data, size = self.blobs[handle], len(self.blobs[handle])
        start = min(offset, size)
        while start < size and data[start] & 0xC0 == 0x80:
            start += 1
        stop = min(size, start + min(length, PC_OUTPUT_PART_BYTES))
        decoder = codecs.getincrementaldecoder("utf-8")()
        text = decoder.decode(data[start:stop], final=stop >= size)
        while not text and start < stop < size:
            stop += 1
            text = decoder.decode(data[stop - 1:stop], final=stop == size)
        end = stop - len(decoder.getstate()[0])
        return {"handle": handle, "content": text, "offset": start, "bytes_returned": end - start,
                "next_offset": end, "committed_bytes": size, "eof": end == size}


class _Conversation:
    """The D1 side under the queue proxy: the run row and the verified original."""

    def __init__(self, raw):
        self.raw = raw

    async def get_claw_run(self, user_id, run_id):
        return {"run_id": run_id, "conversation_id": CHAT}

    async def read_oracle_mesh_original(self, **_):
        return self.raw, hashlib.sha256(self.raw).hexdigest()


class _Engine(B62EngineOrchestrationBridge):
    """The Engine's lookup of a finished read: Chat's mode=result body, timed."""

    def __init__(self, world):
        self.ready, self.world, self.calls = True, world, []

    async def start(self, *, subject_id, **_):
        world = self.world
        started, parts = world.clock.now, world.queue.appends
        body, error = await _engine_pc_result_body(
            world.store, uid=USER, payload={"run_id": RUN, "subject_id": subject_id},
            dispatch=world.queue.get_oracle_mesh_dispatch_for_owner(), run={"conversation_id": CHAT},
            device_id=None, mode="result", limits=MEMBER_LIMITS)
        assert error is None
        self.calls.append({"seconds": world.clock.now - started, "parts": world.queue.appends - parts})
        return SimpleNamespace(answer=json.dumps({
            "status": "completed", "answer": "PC 작업 결과를 확인했습니다.",
            "output": {"dispatch_id": JOB, "output": body["output"], "output_ref": body["output_ref"]}}))


class _World:
    def __init__(self, monkeypatch, *, text, state="done"):
        self.text, self.raw = text, text.encode("utf-8")
        self.clock = _Clock()
        self.queue = _Queue(self.clock, raw=self.raw, state=state)
        self.store = QueueForwardingHistoryStore(_Conversation(self.raw), self.queue)
        self.engine = _Engine(self)
        receipts = SimpleNamespace(job_receipt_tool=_returns("pc_read"), owns_job_receipt=_returns(True))
        self.request = SimpleNamespace(state=SimpleNamespace(), app=SimpleNamespace(state=SimpleNamespace(
            history_store=self.store, mcp_gateway_store=receipts, orchestration_bridge=self.engine)))
        limits = SimpleNamespace(confirm_writes=False, engine_first_response_seconds=None)
        monkeypatch.setattr(member_grade_access, "verified_pc_tool_limits", _returns(limits))
        monkeypatch.setattr(execution, "load_pc_delegation", _returns({"version": 1, "rules": []}))
        monkeypatch.setattr(execution, "_settle_tool_run", _returns(None))
        monkeypatch.setattr(execution, "_append_lane_notice", _returns(True), raising=False)
        monkeypatch.setattr(shell, "_authorize_job", _returns(dict(self.queue.private)))
        monkeypatch.setattr(shell, "_settle_job_run", _returns(None))
        # The staging step reads the same clock the parts are charged on.
        try:
            import app.mcp_pc_read_output as staging
        except ImportError:  # before ops issue 102 there is no staging step to time
            staging = None
        if staging is not None:
            monkeypatch.setattr(staging, "_NOW", self.clock)

    def lookup(self):
        return asyncio.run(execution._resume_pc_files(
            self.request, uid=USER, subject_id=SUBJECT, device_id=DEVICE, token_id=TOKEN,
            tool_name="pc_read", scope="files", tool_id="claw.pc.read_file", job_id=JOB,
            plan_builder=lambda scope: {"scope": scope}, plan_arguments=lambda plan, device: {}))

    def shell_read(self, offset, length=1_000_000):
        return asyncio.run(shell.execute_pc_shell_read(
            self.request, identity={"user_id": USER, "device_id": DEVICE, "token_id": TOKEN},
            subject_id=SUBJECT, arguments={"job_id": JOB, "offset": offset, "length": length}))


def _returns(value):
    async def answer(*args, **kwargs):
        return value
    return answer


