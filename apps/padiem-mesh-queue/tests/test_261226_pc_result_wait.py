"""#261226 - waiting status reads on the real queue store.

The queue app, its internal store door and QueueHistoryStore run on real SQLite.
A wait is entered before the row is read, answers at once on a terminal state or
a state change, and is bounded by the helper jobs door's existing hold time.
Every wait leaves the registry empty when it ends or its caller goes away.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
import time

from types import SimpleNamespace

import pytest

from _queue_store_support import (
    OWNERSHIP, SECRET, SERVICE_SECRET, _body, _app, _handler, create_app,
)
from internal_store import INTERNAL_STORE_PATH, QUEUE_SERVICE_SECRET_HEADER

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class _Request:
    """The internal door request, with a disconnect that the caller can send."""

    def __init__(self, state, method, arguments):
        self.app = SimpleNamespace(state=state)
        body = json.dumps({"method": method, "arguments": arguments}).encode("utf-8")
        self.headers = _Headers({
            "content-type": "application/json",
            "content-length": str(len(body)),
            QUEUE_SERVICE_SECRET_HEADER.lower(): SERVICE_SECRET,
        })
        self._body = body
        self.gone = asyncio.Event()

    async def body(self):
        return self._body

    async def receive(self):
        await self.gone.wait()
        return {"type": "http.disconnect"}


def _dispatch_id(number: int) -> str:
    return "dsp_" + format(number, "032x")


def _stage(connection, number, *, user=OWNER, state_name="pending", nonce=None,
           expires_at="2099-01-01T00:00:00.000Z", operation=None):
    dispatch_id = _dispatch_id(number)
    connection.execute(
        "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
        "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
        "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, "
        "path_relative, file_path, kind, command_text, state, expires_at, created_at, nonce_sha256) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            dispatch_id, user, "run-%d" % number, "cmd-%d" % number,
            "tool-%d" % number, "req-%d" % number, "rev-%d" % number,
            "evid-%d" % number, "fp-%d" % number, "acct-1", "ws-1", "device-1",
            "bind-1", "node-ABC", "C:", "p.txt", "C:/p.txt", "command", "echo",
            state_name, expires_at, "2026-12-26T00:00:00.000Z", nonce,
        ),
    )
    if operation is not None:
        connection.execute(
            "INSERT INTO queue_background_dispatch (dispatch_id, background, job_operation_json) "
            "VALUES (?,?,?)",
            (dispatch_id, 0, json.dumps(operation, sort_keys=True)),
        )
    return dispatch_id


def _call(app, method, arguments, *, request=None):
    request = request or _Request(app.state, method, arguments)
    return request, _handler(app)(request)


def _wait(app, dispatch_id, *, wait=5, seen_state="pending", user=OWNER):
    return _Request(app.state, "wait_oracle_mesh_dispatch_for_owner", {
        "user_id": user, "dispatch_id": dispatch_id, "wait": wait,
        "seen_state": seen_state,
    })


def _result(response):
    body = _body(response)
    assert response.status_code == 200, body
    assert body["ok"] is True
    return body["result"]


def _registry(app):
    return app.state.history_store.result_waiters


async def _started(app, dispatch_id, **kwargs):
    request = _wait(app, dispatch_id, **kwargs)
    task = asyncio.create_task(_handler(app)(request))
    for _ in range(100):
        if len(_registry(app)):
            break
        await asyncio.sleep(0)
    return request, task


def _store(app):
    return app.state.history_store


def _sqlite_app():
    return _app()


def test_a_terminal_state_answers_at_once_when_finished_while_waiting():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        dispatch_id = _stage(app.state.queue_database.connection, 1, state_name="received")
        request, task = await _started(app, dispatch_id, seen_state="received")
        started = time.monotonic()
        assert await store.finish_oracle_mesh_dispatch(dispatch_id=dispatch_id, outcome="done") is True
        result = _result(await asyncio.wait_for(task, 1))
        return result["state"], time.monotonic() - started, len(_registry(app))

    state, elapsed, left = asyncio.run(run())
    assert state == "done" and elapsed < 0.5 and left == 0


def test_a_result_finished_just_before_the_wait_is_seen_at_once():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        dispatch_id = _stage(app.state.queue_database.connection, 2, state_name="received")
        await store.finish_oracle_mesh_dispatch(dispatch_id=dispatch_id, outcome="failed")
        request = _wait(app, dispatch_id)
        started = time.monotonic()
        response = await asyncio.wait_for(_handler(app)(request), 1)
        return _result(response)["state"], time.monotonic() - started

    state, elapsed = asyncio.run(run())
    assert state == "failed" and elapsed < 0.5


def test_a_change_between_entering_and_the_first_read_is_not_missed(monkeypatch):
    async def run():
        app = _sqlite_app()
        store = _store(app)
        dispatch_id = _stage(app.state.queue_database.connection, 3)
        original = store.get_oracle_mesh_dispatch_for_owner

        async def finish_then_read(**kwargs):
            await store._run(
                "UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?",
                dispatch_id,
            )
            store._wake_result_waiters(dispatch_id)
            return await original(**kwargs)

        monkeypatch.setattr(store, "get_oracle_mesh_dispatch_for_owner", finish_then_read)
        request = _wait(app, dispatch_id)
        started = time.monotonic()
        response = await asyncio.wait_for(_handler(app)(request), 1)
        return _result(response)["state"], time.monotonic() - started, len(_registry(app))

    state, elapsed, left = asyncio.run(run())
    assert state == "done" and elapsed < 0.5 and left == 0


def test_the_wait_answers_the_current_state_when_its_time_ends():
    async def run():
        app = _sqlite_app()
        dispatch_id = _stage(app.state.queue_database.connection, 4)
        request = _wait(app, dispatch_id, wait=0.2)
        started = time.monotonic()
        response = await asyncio.wait_for(_handler(app)(request), 2)
        return _result(response), time.monotonic() - started, len(_registry(app))

    result, elapsed, left = asyncio.run(run())
    assert result["state"] == "pending" and 0.15 <= elapsed < 1.5 and left == 0


def test_cancelling_a_waiting_job_answers_failed_at_once():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        dispatch_id = _stage(app.state.queue_database.connection, 5)
        request, task = await _started(app, dispatch_id)
        started = time.monotonic()
        assert await store.cancel_oracle_mesh_dispatches_for_run(
            user_id=OWNER, run_id="run-5") == 1
        result = _result(await asyncio.wait_for(task, 1))
        return result["state"], result["termination"], time.monotonic() - started, len(_registry(app))

    state, termination, elapsed, left = asyncio.run(run())
    assert (state, termination) == ("failed", "cancelled")
    assert elapsed < 0.5 and left == 0


def test_received_wakes_progress_then_done_wakes_the_next_wait():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        nonce = "n" * 32
        digest = hashlib.sha256(nonce.encode()).hexdigest()
        dispatch_id = _stage(app.state.queue_database.connection, 6, nonce=digest)
        request, first = await _started(app, dispatch_id, seen_state="pending")
        started = time.monotonic()
        accepted = await store.consume_oracle_mesh_dispatch(dispatch_id=dispatch_id, nonce=nonce)
        assert accepted["claim"] == "first"
        received = _result(await asyncio.wait_for(first, 1))
        received_at = time.monotonic() - started
        second_request, second = await _started(app, dispatch_id, seen_state="received")
        assert await store.finish_oracle_mesh_dispatch(dispatch_id=dispatch_id, outcome="done") is True
        done = _result(await asyncio.wait_for(second, 1))
        return received["state"], received_at, done["state"], len(_registry(app))

    received_state, received_at, done_state, left = asyncio.run(run())
    assert received_state == "received" and received_at < 0.5
    assert done_state == "done" and left == 0


def test_another_owners_dispatch_gets_the_same_answer_as_the_plain_read():
    async def run():
        app = _sqlite_app()
        dispatch_id = _stage(app.state.queue_database.connection, 7)
        plain = _result(await _handler(app)(_Request(app.state, "get_oracle_mesh_dispatch_for_owner", {
            "user_id": OTHER, "dispatch_id": dispatch_id})))
        request = _wait(app, dispatch_id, user=OTHER)
        started = time.monotonic()
        waited = _result(await asyncio.wait_for(_handler(app)(request), 1))
        return plain, waited, time.monotonic() - started, len(_registry(app))

    plain, waited, elapsed, left = asyncio.run(run())
    assert plain is None and waited is None and elapsed < 0.5 and left == 0


def test_store_failed_answers_at_once():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        dispatch_id = _stage(app.state.queue_database.connection, 8, state_name="received")
        request, task = await _started(app, dispatch_id, seen_state="received")
        started = time.monotonic()
        assert await store.mark_oracle_mesh_store_failed(dispatch_id=dispatch_id) is True
        parked = _result(await asyncio.wait_for(task, 1))
        return parked["state"], time.monotonic() - started, len(_registry(app))

    state, elapsed, left = asyncio.run(run())
    assert state == "store_failed" and elapsed < 0.5 and left == 0


def test_twenty_waiters_do_not_block_another_queue_call_and_all_leave():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        connection = app.state.queue_database.connection
        ids = [_stage(connection, 100 + index, user="usr_%032x" % (index + 1)) for index in range(20)]
        requests = [
            _Request(app.state, "wait_oracle_mesh_dispatch_for_owner", {
                "user_id": "usr_%032x" % (index + 1), "dispatch_id": dispatch_id,
                "wait": 5, "seen_state": "pending",
            })
            for index, dispatch_id in enumerate(ids)
        ]
        tasks = [asyncio.create_task(_handler(app)(request)) for request in requests]
        for _ in range(200):
            if len(_registry(app)) == 20:
                break
            await asyncio.sleep(0)
        assert len(_registry(app)) == 20
        started = time.monotonic()
        other = _result(await asyncio.wait_for(_handler(app)(_Request(
            app.state, "get_oracle_mesh_dispatch_for_owner",
            {"user_id": "usr_%032x" % 1, "dispatch_id": ids[0]})), 0.5))
        ordinary_elapsed = time.monotonic() - started
        for index in range(20):
            await store.cancel_oracle_mesh_dispatches_for_run(
                user_id="usr_%032x" % (index + 1), run_id="run-%d" % (100 + index))
        results = [_result(await asyncio.wait_for(task, 2)) for task in tasks]
        return (other["state"], ordinary_elapsed,
                [row["state"] for row in results], len(_registry(app)))

    state, ordinary_elapsed, states, left = asyncio.run(run())
    assert state == "pending" and ordinary_elapsed < 0.3
    assert states == ["failed"] * 20 and left == 0


def test_a_caller_that_leaves_ends_the_wait_and_leaves_nothing_behind():
    async def run():
        app = _sqlite_app()
        dispatch_id = _stage(app.state.queue_database.connection, 9)
        request, task = await _started(app, dispatch_id)
        started = time.monotonic()
        request.gone.set()
        response = await asyncio.wait_for(task, 1)
        return response.status_code, _body(response), time.monotonic() - started, len(_registry(app))

    status, body, elapsed, left = asyncio.run(run())
    assert status == 499 and body["error"]["code"] == "queue_caller_gone"
    assert elapsed < 0.5 and left == 0


def test_a_queue_told_to_stop_answers_the_current_state_and_leaves_nothing(monkeypatch):
    import background_history

    monkeypatch.setattr(background_history, "server_stopping", lambda: True)

    async def run():
        app = _sqlite_app()
        dispatch_id = _stage(app.state.queue_database.connection, 10)
        request = _wait(app, dispatch_id, wait=5)
        started = time.monotonic()
        response = await asyncio.wait_for(_handler(app)(request), 1)
        return _result(response)["state"], time.monotonic() - started, len(_registry(app))

    state, elapsed, left = asyncio.run(run())
    assert state == "pending" and elapsed < 0.5 and left == 0


def test_a_state_change_without_a_wake_signal_is_seen_within_two_seconds():
    async def run():
        app = _sqlite_app()
        connection = app.state.queue_database.connection
        dispatch_id = _stage(connection, 11)
        request, task = await _started(app, dispatch_id)
        started = time.monotonic()
        connection.execute(
            "UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?",
            (dispatch_id,),
        )
        result = _result(await asyncio.wait_for(task, 2))
        return result["state"], time.monotonic() - started, len(_registry(app))

    state, elapsed, left = asyncio.run(run())
    assert state == "done" and elapsed < 2.0 and left == 0


def test_an_expired_page_is_seen_without_a_wake_signal_within_two_seconds():
    async def run():
        app = _sqlite_app()
        connection = app.state.queue_database.connection
        expires_at = (
            datetime.now(timezone.utc) + timedelta(seconds=0.4)
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        dispatch_id = _stage(
            connection, 12, expires_at=expires_at,
            operation={"op": "output_page", "job_id": _dispatch_id(999),
                       "offset": 0, "length": 4},
        )
        request, task = await _started(app, dispatch_id)
        started = time.monotonic()
        result = _result(await asyncio.wait_for(task, 2))
        row = connection.execute(
            "SELECT state, termination FROM oracle_mesh_dispatch WHERE dispatch_id=?",
            (dispatch_id,),
        ).fetchone()
        return (result["state"], result.get("termination"),
                time.monotonic() - started, tuple(row), len(_registry(app)))

    state, termination, elapsed, row, left = asyncio.run(run())
    assert (state, termination) == ("failed", "page_expired")
    assert row == ("failed", "page_expired")
    assert elapsed < 2.0 and left == 0


class _FlakyInputs:
    def __init__(self):
        self.attempts = 0
        self.discarded = []

    async def discard_command(self, command_text):
        self.attempts += 1
        if self.attempts == 1:
            raise OSError("input still in use")
        self.discarded.append(command_text)


def test_a_failed_input_cleanup_is_retried_by_the_next_cancel():
    async def run():
        app = _sqlite_app()
        store = _store(app)
        inputs = _FlakyInputs()
        store.shell_inputs = inputs
        dispatch_id = _stage(app.state.queue_database.connection, 13)
        first = await store.cancel_oracle_mesh_dispatches_for_run(
            user_id=OWNER, run_id="run-13")
        second = await store.cancel_oracle_mesh_dispatches_for_run(
            user_id=OWNER, run_id="run-13")
        return first, second, inputs.attempts, inputs.discarded

    first, second, attempts, discarded = asyncio.run(run())
    assert (first, second) == (1, 0)
    assert attempts == 2 and discarded == ["echo"]
