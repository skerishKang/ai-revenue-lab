"""Ops issue 102: the Engine's result call copies a finished 8,640,000-byte read in time.

A chat turn asks Chat for a finished PC read with mode=result. Before Chat answers, it
copies the verified original into the queue's output store, and the Engine gives up on
that call at 60 s. In production on 12-03 the same file took 227 queue calls and
69.0-74.1 s, about 0.29 s a call (it was 0.30 s before the checkpoint change, #9341).
Sampling the queue process during the copy put 68.4 s of it inside fsync. Each call is
three durable syncs (the part file, the checkpoint file, the checkpoint's folder), about
0.1 s each on that disk.

Here each of those syncs costs the measured 0.1 s on a test clock. The real Chat result
body, queue client, queue door and output store do the copy.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os

import httpx
import pytest

from _queue_store_support import SERVICE_SECRET, _app, create_app
from app.oracle_mesh_engine_output import _engine_pc_result_body
from app.queue_store_proxy import QueueForwardingHistoryStore, QueueStoreClient
from padiem_ai_core import output_store
from padiem_ai_core.output_store import PC_OUTPUT_PART_BYTES
from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS
import pc_output_store
from pc_output_store import PC_OUTPUT_METHODS, PcOutputStore

USER = "usr_" + "a" * 32
SUBJECT = "sub_" + "b" * 32
DEVICE = "dev_" + "c" * 24
RUN = "mcp_file_" + "f" * 32
DISPATCH = "dsp_" + "e" * 32
CHAT = "chat_" + "1" * 32
OWNER = dict(user_id=USER, subject_id=SUBJECT, run_id=RUN, device_id=DEVICE)
SYNC_SECONDS = 0.1  # one durable sync on the queue host's disk: 68.4 s / 227 calls / 3 syncs
WINDOW_SECONDS = 60  # the Engine's call to Chat ends here


def _bounded(work):
    """Every test here ends: a copy that hangs fails after two minutes instead."""
    return asyncio.run(asyncio.wait_for(work, 120))


def _file_text(lines: int) -> str:
    """The checked file: 72 UTF-8 bytes per line, Korean words in each."""
    rows = []
    for number in range(1, lines + 1):
        head = f"{number:06d} 한글 줄 점검 "
        rows.append(head + "x" * (71 - len(head.encode("utf-8"))) + "\n")
    return "".join(rows)


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.syncs = 0


def _timed_syncs(monkeypatch, clock):
    """Every durable sync of the store costs what it cost on the queue host's disk."""
    real_fsync = os.fsync

    def fsync(descriptor):
        clock.now += SYNC_SECONDS
        clock.syncs += 1
        return real_fsync(descriptor)

    def folder_sync(path):
        # One folder sync is one sync on every OS, so the real one is not run: Windows has no
        # folder sync to run, and on Linux the real one ends in os.fsync, the counter above,
        # which counted each folder sync twice there (4 syncs a checkpoint, not 3).
        clock.now += SYNC_SECONDS
        clock.syncs += 1

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(output_store, "_sync_directory", folder_sync)


class _Door(httpx.AsyncBaseTransport):
    """The HTTP hop to the queue door; records each call's method and body size."""

    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)
        self.calls = []

    async def handle_async_request(self, request):
        body = await request.aread()
        self.calls.append((json.loads(body)["method"], len(body)))
        return await self.inner.handle_async_request(request)


class _Rows:
    """The queue's own row for the finished read, which begin_pc_output checks."""

    def __init__(self, raw):
        self.row = {"run_id": RUN, "state": "done", "device_id": DEVICE,
                    "result_sha256": hashlib.sha256(raw).hexdigest(), "result_bytes": len(raw)}

    async def get_pc_output_dispatch_for_owner(self, *, user_id, dispatch_id):
        assert (user_id, dispatch_id) == (USER, DISPATCH)
        return dict(self.row)


class _Conversation:
    """Chat's side under the queue proxy: the verified original of the read."""

    def __init__(self, raw):
        self.raw = raw

    async def read_oracle_mesh_original(self, **_):
        return self.raw, hashlib.sha256(self.raw).hexdigest()


class _World:
    def __init__(self, monkeypatch, tmp_path, text):
        self.text, self.raw = text, text.encode("utf-8")
        self.tmp_path = tmp_path
        self.clock = _Clock()
        _timed_syncs(monkeypatch, self.clock)
        app = _app(output_directory=str(tmp_path))
        app.state.pc_output_store = PcOutputStore(tmp_path, history_store=_Rows(self.raw))
        self.door = _Door(app)
        client = QueueStoreClient(
            origin="http://127.0.0.1:8797", service_secret=SERVICE_SECRET, allow_loopback_http=True,
            client_factory=lambda **options: httpx.AsyncClient(transport=self.door, **options))
        self.history = QueueForwardingHistoryStore(_Conversation(self.raw), client)

    def engine_result(self):
        """Chat's answer to the Engine's mode=result call for the finished read."""
        dispatch = {"dispatch_id": DISPATCH, "run_id": RUN, "kind": "read", "tool_request_ref": None,
                    "command_id": "oracle_mesh_cmd_" + "2" * 32, "revision_ref": "rev_1",
                    "result_sha256": hashlib.sha256(self.raw).hexdigest(), "result_bytes": len(self.raw)}
        return _bounded(_engine_pc_result_body(
            self.history, uid=USER, payload={"run_id": RUN, "subject_id": SUBJECT}, dispatch=dispatch,
            run={"conversation_id": CHAT}, device_id=DEVICE, mode="result", limits=MEMBER_LIMITS))

    def stored(self):
        return next((self.tmp_path / "outputs").glob("*/*.bin")).read_bytes()

    def handle(self):
        digest = hashlib.sha256(self.raw).hexdigest()
        return hashlib.sha256(json.dumps(["pc_tool", DISPATCH, digest],
                                         separators=(",", ":")).encode()).hexdigest()


def test_the_engine_result_call_copies_8640000_bytes_inside_its_window(monkeypatch, tmp_path):
    world = _World(monkeypatch, tmp_path, _file_text(120_000))
    assert len(world.raw) == 8_640_000
    body, error = world.engine_result()
    assert error is None, error
    assert world.clock.now < WINDOW_SECONDS, (
        f"the copy alone took {world.clock.now:.1f} s ({world.clock.syncs} syncs, "
        f"{len(world.door.calls)} queue calls)")
    ref = body["output_ref"]
    assert ref["handle"] == world.handle() and ref["size"] == len(world.raw)
    assert body["content_bytes"] == len(world.raw)
    assert world.stored() == world.raw
    # One call still fits the request size the single-part wire tests hold every call to.
    assert max(size for _, size in world.door.calls) < 1_000_000


def test_a_queue_without_the_parts_call_still_takes_the_copy_one_part_at_a_time(monkeypatch, tmp_path):
    # The door as it was before this change: the parts call is not on its list.
    monkeypatch.setitem(create_app.__globals__, "PC_OUTPUT_METHODS",
                        PC_OUTPUT_METHODS - {"append_pc_output_parts"})
    world = _World(monkeypatch, tmp_path, _file_text(20_000))
    body, error = world.engine_result()
    assert error is None, error
    assert body["output_ref"]["handle"] == world.handle()
    assert world.stored() == world.raw
    methods = [method for method, _ in world.door.calls]
    assert methods.count("append_pc_output_parts") <= 1
    assert methods.count("append_pc_output") * PC_OUTPUT_PART_BYTES >= len(world.raw)


def test_a_lookup_that_stops_early_resumes_after_whole_calls(monkeypatch, tmp_path):
    world = _World(monkeypatch, tmp_path, _file_text(20_000))
    owner = dict(OWNER, dispatch_id=DISPATCH)
    first = _bounded(world.history.store_pc_output(**owner, content=world.text, stop_when=lambda: True))
    assert first["pending"] is True and first["size"] == len(world.raw)
    appends = [method for method, _ in world.door.calls if method.startswith("append_pc_output")]
    assert len(appends) == 1, "the first call carries several parts, then the lookup stops"
    assert first["offset"] > PC_OUTPUT_PART_BYTES
    ref = _bounded(world.history.store_pc_output(**owner, content=world.text))
    assert ref["handle"] == world.handle() and world.stored() == world.raw


def _encoded(part):
    return base64.b64encode(part).decode("ascii")


def test_parts_in_one_call_are_one_durable_write_and_never_doubled(monkeypatch, tmp_path):
    clock = _Clock()
    _timed_syncs(monkeypatch, clock)
    content = bytes(range(256)) * ((3 * PC_OUTPUT_PART_BYTES + 123) // 256 + 1)
    parts = [content[i:i + PC_OUTPUT_PART_BYTES] for i in range(0, len(content), PC_OUTPUT_PART_BYTES)]
    store = PcOutputStore(tmp_path)
    digest = hashlib.sha256(content).hexdigest()

    async def run():
        begin = await store.begin_pc_output(**OWNER, source="tool", size=len(content), sha256=digest)
        upload = dict(OWNER, upload_id=begin["upload_id"])
        first = [_encoded(part) for part in parts[:3]]
        # The part file is written but its checkpoint is not: the call fails and commits nothing.
        real_state = pc_output_store.write_output_state

        def interrupted(path, value):
            raise OSError("stopped before the checkpoint")

        monkeypatch.setattr(pc_output_store, "write_output_state", interrupted)
        with pytest.raises(OSError):
            await store.append_pc_output_parts(**upload, offset=0, data=first)
        monkeypatch.setattr(pc_output_store, "write_output_state", real_state)
        again = await store.begin_pc_output(**OWNER, source="tool", size=len(content), sha256=digest)
        assert again == begin
        # The same three parts sent one call each, on an upload of their own: what a call costs
        # on this OS, whatever a durable write is made of here.
        other = content[::-1]
        other_begin = await store.begin_pc_output(**OWNER, source="tool", size=len(other),
                                                  sha256=hashlib.sha256(other).hexdigest())
        other_upload = dict(OWNER, upload_id=other_begin["upload_id"])
        before = clock.syncs
        for index in range(3):
            piece = other[index * PC_OUTPUT_PART_BYTES:(index + 1) * PC_OUTPUT_PART_BYTES]
            await store.append_pc_output(**other_upload, offset=index * PC_OUTPUT_PART_BYTES,
                                         data=_encoded(piece))
        one_call_each = clock.syncs - before
        before = clock.syncs
        end = 3 * PC_OUTPUT_PART_BYTES
        assert await store.append_pc_output_parts(**upload, offset=0, data=first) == {"offset": end}
        one_call = clock.syncs - before
        assert 0 < one_call < one_call_each, "three parts, one durable write"
        # The same call again (its answer was lost) is checked, not written twice.
        assert await store.append_pc_output_parts(**upload, offset=0, data=first) == {"offset": end}
        assert clock.syncs - before == one_call, "the same call again writes nothing more"
        # The queue sets no count of parts: the part size and the door's request size bound a call.
        rest = [_encoded(content[i:i + 8]) for i in range(end, len(content), 8)]
        assert len(rest) == 32
        before = clock.syncs
        assert await store.append_pc_output_parts(**upload, offset=end, data=rest) == {"offset": len(content)}
        assert clock.syncs - before == one_call, "32 parts cost what 3 parts cost: one durable write a call"
        ref = await store.finish_pc_output(**OWNER, upload_id=begin["upload_id"])
        assert ref["size"] == len(content)
        assert store.store.read_bytes(ref["handle"], owner=store._owner(**OWNER),
                                      offset=0, length=len(content)) == content
        for data in ([_encoded(b"x" * (PC_OUTPUT_PART_BYTES + 1))], _encoded(parts[0]), [b"raw"]):
            with pytest.raises(ValueError):
                await store.append_pc_output_parts(**upload, offset=0, data=data)

    _bounded(run())
