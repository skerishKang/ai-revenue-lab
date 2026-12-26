"""#261226 - PC file handlers ask Chat to wait for the result instead of sleeping.

A Chat that announces the wait protocol gets command_status with a bounded wait
and the state already seen. A Chat without the announcement, or a queue that
does not honour the wait, keeps the old 0.5/1/1 sleep ladder unchanged.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from app import claw_pc_query_step_driver as driver
from app import pc_file_handler, pc_file_result, pc_file_search, pc_file_transport
from app.claw_pc_query_step_driver import (
    PC_LIST_FILES_TOOL_ID, PC_SEARCH_FILES_TOOL_ID,
    _make_pc_file_handler, _make_pc_search_handler,
)

RUN_ID = "run_261226_wait"
SUBJECT = "sub_" + "7" * 32
PRODUCT = "padiem-chat"
DEVICE = "pc-com2"
DISPATCH_ID = "dsp_" + "d" * 32
LIST_OUTPUT = (
    "[{\"Name\":\"notes\",\"Length\":null,"
    "\"LastWriteTimeUtc\":\"2026-12-26T00:00:00Z\",\"PSIsContainer\":true}]"
)
SEARCH_OUTPUT = json.dumps({
    "ok": True, "mode": "name", "query": "notes", "engine": "list",
    "office": "none", "count": 1, "truncated": False,
    "scan_truncated": False,
    "entries": [{
        "path": "notes", "size_bytes": 0,
        "modified_utc": "2026-12-26T00:00:00Z", "content_state": "name_only",
        "line": None, "snippet": "", "reason": "",
    }],
})


@pytest.fixture(autouse=True)
def _owner_run():
    token = driver._PC_QUERY_OWNER.set((SUBJECT, RUN_ID, PRODUCT, DEVICE))
    try:
        yield
    finally:
        driver._PC_QUERY_OWNER.reset(token)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


def _file_handler():
    return _make_pc_file_handler(
        tool_id=PC_LIST_FILES_TOOL_ID, op="list", service=object(),
        request_factory=lambda *a, **k: None, secret="s" * 40,
    )


def _search_handler():
    return _make_pc_search_handler(
        tool_id=PC_SEARCH_FILES_TOOL_ID, search_mode="name", service=object(),
        request_factory=lambda *a, **k: None, secret="s" * 40,
    )


def _dispatch_result():
    return {"dispatch": {
        "run_id": RUN_ID, "kind": "command", "dispatch_id": DISPATCH_ID,
    }}


def _status(state):
    return {"dispatch": {
        "dispatch_id": DISPATCH_ID, "run_id": RUN_ID, "kind": "command",
        "state": state, "termination": "no_exit_code", "exit_code": None,
    }}


def _list_result():
    return {"dispatch": {
        "dispatch_id": DISPATCH_ID, "run_id": RUN_ID, "kind": "command",
        "output": LIST_OUTPUT, "result_sha256": "b" * 64,
        "content_sha256": "b" * 64, "content_bytes": len(LIST_OUTPUT.encode()),
        "termination": "no_exit_code", "exit_code": None,
    }}


def _search_result():
    return {"dispatch": {
        "dispatch_id": DISPATCH_ID, "run_id": RUN_ID, "kind": "command",
        "output": SEARCH_OUTPUT, "result_sha256": "c" * 64,
        "termination": "exited", "exit_code": 0,
    }}


def test_a_fresh_list_asks_to_wait_and_shows_received_progress(monkeypatch):
    statuses = []
    sleeps = []
    modes = []
    events = []

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        modes.append(mode)
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_STATUS_WAITED.set("wait" in payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            if "wait" in payload and payload.get("seen_state") == "pending":
                return _status("received")
            return _status("done")
        if mode == "result":
            return _list_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def no_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 5.0)
    monkeypatch.setattr(pc_file_handler, "_pc_files_wait_seconds", lambda: 5.0)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    async def run():
        token = pc_file_transport._PC_PROGRESS_SINK.set(events.append)
        try:
            return await _file_handler()({"path": "."})
        finally:
            pc_file_transport._PC_PROGRESS_SINK.reset(token)

    result = asyncio.run(run())
    assert result["ok"] is True and result["entry_count"] == 1
    assert sleeps == []
    assert modes == ["dispatch", "command_status", "command_status", "result"]
    assert statuses[0]["dispatch_id"] == DISPATCH_ID
    assert statuses[0]["seen_state"] == "pending"
    assert 0 < statuses[0]["wait"] <= 5.0
    assert statuses[1]["seen_state"] == "received"
    assert 0 < statuses[1]["wait"] <= 5.0
    stages = [event["stage"] for event in events]
    assert stages[:3] == ["accepted", "picked_up", "executing"]


def test_the_wait_request_never_passes_the_handler_deadline(monkeypatch):
    clock = _Clock()
    statuses = []
    sleeps = []

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_STATUS_WAITED.set(True)
            clock.now += 2.0
            return _status("pending")
        raise AssertionError("unexpected mode " + str(mode))

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 5.0)
    monkeypatch.setattr(pc_file_handler, "_pc_files_wait_seconds", lambda: 5.0)
    monkeypatch.setattr(pc_file_handler, "time",
                        SimpleNamespace(monotonic=clock.monotonic, time=time.time))
    monkeypatch.setattr(asyncio, "sleep", record_sleep)

    result = asyncio.run(_file_handler()({"path": "."}))
    assert result["status"] == "running"
    assert [payload["wait"] for payload in statuses] == [5.0, 3.0, 1.0]
    assert all(0 < payload["wait"] <= 5.0 for payload in statuses)
    assert sleeps == [0.5, 1.0]


def test_old_chat_without_the_wait_protocol_keeps_the_old_poll(monkeypatch):
    statuses = []
    sleeps = []

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            return _dispatch_result()
        if mode == "command_status":
            statuses.append(dict(kwargs["payload"]))
            return _status("done")
        if mode == "result":
            return _list_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    result = asyncio.run(_file_handler()({"path": "."}))
    assert result["ok"] is True
    assert sleeps == [0.5]
    assert statuses == [{"dispatch_id": DISPATCH_ID}]


def test_a_new_chat_with_an_old_queue_returns_to_the_old_sleep_ladder(monkeypatch):
    statuses = []
    sleeps = []
    remaining = ["pending", "pending", "pending", "done"]

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set(False)
            return _status(remaining.pop(0))
        if mode == "result":
            return _list_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    result = asyncio.run(_file_handler()({"path": "."}))
    assert result["ok"] is True
    assert "wait" in statuses[0]
    assert all("wait" not in payload for payload in statuses[1:])
    assert sleeps == [0.5, 1.0, 1.0]


def test_store_failed_after_an_honoured_wait_uses_the_sleep_ladder(monkeypatch):
    statuses = []
    sleeps = []
    remaining = ["store_failed", "pending", "done"]

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            state_name = remaining.pop(0)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set("wait" in payload and state_name == "store_failed")
            return _status(state_name)
        if mode == "result":
            return _list_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_handler, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    result = asyncio.run(_file_handler()({"path": "."}))
    assert result["ok"] is True
    assert "wait" in statuses[0]
    assert all("wait" not in payload for payload in statuses[1:])
    assert sleeps == [0.5, 1.0]


def test_search_asks_to_wait_and_moves_to_done(monkeypatch):
    statuses = []
    sleeps = []

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set("wait" in payload)
            if payload.get("seen_state") == "pending":
                return _status("received")
            return _status("done")
        if mode == "result":
            return _search_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def no_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_search, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 5.0)
    monkeypatch.setattr(asyncio, "sleep", no_sleep)

    result = asyncio.run(_search_handler()({"query": "notes"}))
    assert result["count"] == 1
    assert sleeps == []
    assert [payload.get("seen_state") for payload in statuses] == ["pending", "received"]
    assert all(0 < payload["wait"] <= 5.0 for payload in statuses)


def test_search_with_an_old_queue_falls_back_to_the_old_sleep_ladder(monkeypatch):
    statuses = []
    sleeps = []

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set(False)
            return _status("done" if "wait" not in payload else "pending")
        if mode == "result":
            return _search_result()
        raise AssertionError("unexpected mode " + str(mode))

    async def record_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pc_file_search, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(asyncio, "sleep", record_sleep)
    result = asyncio.run(_search_handler()({"query": "notes"}))
    assert result["count"] == 1
    assert "wait" in statuses[0]
    assert all("wait" not in payload for payload in statuses[1:])
    assert sleeps == [0.5]


@pytest.mark.parametrize("kind", ["list", "search"])
def test_immediate_same_state_wait_answers_pause_between_asks(monkeypatch, kind):
    clock = _Clock()
    statuses = []
    sleeps = []
    module = pc_file_handler if kind == "list" else pc_file_search

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.now += seconds

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            if len(statuses) >= 10:
                raise AssertionError("the handler asked again without a pause")
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set("wait" in payload)
            return _status("pending")
        raise AssertionError("unexpected mode " + str(mode))

    monkeypatch.setattr(module, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 2.0)
    if hasattr(module, "_pc_files_wait_seconds"):
        monkeypatch.setattr(module, "_pc_files_wait_seconds", lambda: 2.0)
    monkeypatch.setattr(module, "time",
                        SimpleNamespace(monotonic=clock.monotonic, time=time.time))
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    handler = _file_handler() if kind == "list" else _search_handler()
    arguments = {"path": "."} if kind == "list" else {"query": "notes"}
    result = asyncio.run(handler(arguments))
    assert result["status"] == "running"
    assert len(statuses) <= 4
    assert sleeps == [0.5, 1.0, 0.5]


@pytest.mark.parametrize("kind", ["list", "search"])
def test_a_received_change_after_a_wait_is_asked_again_without_a_pause(monkeypatch, kind):
    clock = _Clock()
    statuses = []
    call_times = []
    sleeps = []
    module = pc_file_handler if kind == "list" else pc_file_search
    answers = ["pending", "received", "done"]

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        clock.now += seconds

    async def fake_call(**kwargs):
        mode = kwargs["mode"]
        if mode == "dispatch":
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            return _dispatch_result()
        if mode == "command_status":
            call_times.append(clock.now)
            payload = dict(kwargs["payload"])
            statuses.append(payload)
            pc_file_transport._PC_WAIT_PROTOCOL.set(True)
            pc_file_transport._PC_STATUS_WAITED.set("wait" in payload)
            return _status(answers.pop(0))
        if mode == "result":
            return _list_result() if kind == "list" else _search_result()
        raise AssertionError("unexpected mode " + str(mode))

    monkeypatch.setattr(module, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_result, "_signed_files_call", fake_call)
    monkeypatch.setattr(pc_file_transport, "_pc_files_wait_seconds", lambda: 10.0)
    if hasattr(module, "_pc_files_wait_seconds"):
        monkeypatch.setattr(module, "_pc_files_wait_seconds", lambda: 10.0)
    monkeypatch.setattr(module, "time",
                        SimpleNamespace(monotonic=clock.monotonic, time=time.time))
    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    handler = _file_handler() if kind == "list" else _search_handler()
    arguments = {"path": "."} if kind == "list" else {"query": "notes"}
    result = asyncio.run(handler(arguments))
    assert (result.get("ok") is True if kind == "list" else result["count"] == 1)
    assert [payload.get("seen_state") for payload in statuses] == [
        "pending", "pending", "received",
    ]
    assert call_times == [1000.0, 1000.5, 1000.5]
    assert sleeps == [0.5]


def test_the_transport_reads_the_wait_headers_and_sends_the_wait_fields():
    class _Response:
        def __init__(self, data, headers):
            self.status = 200
            self._data = data
            self.headers = headers

        async def text(self):
            return json.dumps(self._data)

    requests = []
    responses = [
        _Response({"ok": True, "dispatch": {"dispatch_id": DISPATCH_ID}},
                  {"x-padiem-pc-wait-protocol": "1", "x-padiem-pc-status-wait": "1"}),
        _Response({"ok": True, "dispatch": {"dispatch_id": DISPATCH_ID}},
                  {"x-padiem-pc-wait-protocol": "1"}),
        _Response({"ok": True, "dispatch": {"dispatch_id": DISPATCH_ID}}, {}),
    ]

    class _Service:
        async def fetch(self, js_object):
            requests.append(js_object)
            return responses.pop(0)

    def request_factory(endpoint, *, method, headers, body):
        return SimpleNamespace(js_object=SimpleNamespace(
            endpoint=endpoint, method=method, headers=dict(headers), body=body,
        ))

    async def run():
        await pc_file_transport._signed_files_call(
            service=_Service(), request_factory=request_factory, secret="s" * 40,
            owner=(SUBJECT, RUN_ID, PRODUCT, DEVICE), mode="command_status",
            payload={"dispatch_id": DISPATCH_ID, "wait": 1.5, "seen_state": "received"},
        )
        waited = (pc_file_transport._pc_wait_protocol_seen(),
                  pc_file_transport._pc_status_wait_honored())
        await pc_file_transport._signed_files_call(
            service=_Service(), request_factory=request_factory,
            secret="s" * 40, owner=(SUBJECT, RUN_ID, PRODUCT, DEVICE),
            mode="command_status", payload={"dispatch_id": DISPATCH_ID},
        )
        plain = (pc_file_transport._pc_wait_protocol_seen(),
                 pc_file_transport._pc_status_wait_honored())
        pc_file_transport._reset_pc_wait_state()
        await pc_file_transport._signed_files_call(
            service=_Service(), request_factory=request_factory, secret="s" * 40,
            owner=(SUBJECT, RUN_ID, PRODUCT, DEVICE), mode="dispatch",
            payload={"op": "list", "path": ".", "tool_call_ref": "ref"},
        )
        old_chat = (pc_file_transport._pc_wait_protocol_seen(),
                    pc_file_transport._pc_status_wait_honored())
        return waited, plain, old_chat

    waited, plain, old_chat = asyncio.run(run())
    assert waited == (True, True)
    assert plain == (True, False)
    assert old_chat == (False, False)
    sent = json.loads(requests[0].body)
    assert sent["mode"] == "command_status"
    assert sent["wait"] == 1.5 and sent["seen_state"] == "received"
    assert "device_id" not in sent
    assert requests[0].headers["X-Claw-Engine-Proof"]
    assert "wait" not in json.loads(requests[1].body)
    assert "wait" not in json.loads(requests[2].body)
