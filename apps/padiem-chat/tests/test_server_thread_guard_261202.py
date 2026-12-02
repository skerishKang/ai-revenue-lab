"""A test server left running on a thread is found, stopped and named (#9315).

The Chat suite once stopped for good on CI: one module left a uvicorn stand-in
server running on a thread, and a later test that swaps ``asyncio.sleep`` to
record its own sleeps recorded that server's 0.1 second ticks as well, without
end. The suite's conftest now stops such a server when its module ends and
fails that module. These tests hold the rule it uses.
"""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
import uvicorn

from _support import server_threads


async def _app(scope, receive, send):
    return None


def _start() -> tuple[uvicorn.Server, threading.Thread]:
    server = uvicorn.Server(uvicorn.Config(_app, host="127.0.0.1", port=0, lifespan="off",
                                           log_config=None))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "the test server did not start"
        time.sleep(0.01)
    return server, thread


@pytest.fixture
def started():
    pairs = []

    def start():
        pair = _start()
        pairs.append(pair)
        return pair

    yield start
    for server, thread in pairs:
        server.should_exit = True
        thread.join(10)


def test_a_server_left_running_on_a_thread_is_found_and_stops_when_told(started):
    before = server_threads.threads_now()
    server, thread = started()

    found = server_threads.left_running(before)

    assert [(pair[0], pair[1]) for pair in found] == [(thread, server)]
    server_threads.stop(found)
    assert not thread.is_alive()
    assert server_threads.left_running(before) == []


def test_a_server_told_to_stop_or_started_before_the_look_is_not_reported(started):
    older, _ = started()
    before = server_threads.threads_now()
    stopping, _ = started()
    stopping.should_exit = True

    assert older.should_exit is False
    assert server_threads.left_running(before) == []


def test_a_thread_that_is_not_a_server_is_not_reported():
    before = server_threads.threads_now()
    release = threading.Event()
    worker = threading.Thread(target=release.wait, daemon=True)
    worker.start()
    try:
        assert server_threads.left_running(before) == []
    finally:
        release.set()
        worker.join(10)


def test_a_sleep_swapped_by_a_test_reaches_a_server_still_running_on_a_thread(
        started, monkeypatch):
    # Why a server may not outlive its module: its loop takes the swapped sleep.
    server, _ = started()
    ticks = []

    async def recording_sleep(seconds):
        ticks.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", recording_sleep)
    deadline = time.monotonic() + 5
    while not ticks and time.monotonic() < deadline:
        time.sleep(0.05)
    monkeypatch.undo()
    server.should_exit = True

    assert ticks and set(ticks) == {0.1}
