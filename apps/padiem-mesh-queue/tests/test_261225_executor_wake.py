"""A waiting executor poll is answered when the line moves, not at its next look (MESH_QUEUE_EXECUTOR_WAKE).

The route, the store and the app are the real ones, put together as test_queue_claim_lane does. A poll
here waits as the executor's does (``X-Oracle-Mesh-Wait: 5``) and can be ended as a closed connection.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time

import pytest

from app import held_request
from executor_line import ExecutorLine
from test_queue_claim_lane import (
    OWNERSHIP, SECRET, _Request, _connection, _json, _moment, _stage_async, create_app, oracle_mesh_read_poll,
)

#: What a poll without a line waits before its next look, and so the longest a wake may take to count as one.
LOOK_AGAIN = 2


class Asking(_Request):
    def __init__(self, state, *, wait="5"):
        super().__init__(state, {}, wait=wait)
        self.gone = asyncio.Event()

    async def receive(self):
        await self.gone.wait()
        return {"type": "http.disconnect"}


def _state(wake):
    return create_app(connection=_connection(), channel_secret=SECRET, ownership_map=json.dumps(OWNERSHIP),
                      mode="mesh", executor_wake=wake).state


async def _staged(state, tail="a"):
    dispatch_id = "dsp_" + tail * 32
    await _stage_async(state, dispatch_id=dispatch_id, state_name="pending", claimed_until=None)
    return dispatch_id


async def _waiting(state, count=1):
    asks = [Asking(state) for _ in range(count)]
    polls = [asyncio.create_task(oracle_mesh_read_poll(ask)) for ask in asks]
    await asyncio.sleep(0.2)
    assert not any(poll.done() for poll in polls)
    return asks, polls


def test_a_dispatch_staged_while_a_poll_waits_is_handed_out_at_once():
    async def run():
        state = _state(True)
        _, (poll,) = await _waiting(state)
        dispatch_id = await _staged(state)
        started = time.monotonic()
        state.history_store.executor_line.moved()
        answer = _json(await asyncio.wait_for(poll, LOOK_AGAIN))
        return dispatch_id, answer, time.monotonic() - started

    dispatch_id, answer, waited = asyncio.run(run())
    assert answer["dispatch"]["dispatch_id"] == dispatch_id and waited < 1


def test_with_the_switch_off_the_poll_looks_again_by_the_clock_as_before():
    async def run():
        state = _state(False)
        assert state.history_store.executor_line is None
        _, (poll,) = await _waiting(state)
        dispatch_id = await _staged(state)
        started = time.monotonic()
        answer = _json(await asyncio.wait_for(poll, 2 * LOOK_AGAIN))
        return dispatch_id, answer, time.monotonic() - started

    dispatch_id, answer, waited = asyncio.run(run())
    assert answer["dispatch"]["dispatch_id"] == dispatch_id and 1 < waited <= LOOK_AGAIN


def test_a_move_between_the_look_and_the_wait_is_not_missed():
    async def run():
        state = _state(True)
        store = state.history_store
        look = store.oldest_pending_oracle_mesh_dispatch
        seen = []

        async def look_then_move(**options):
            found = await look(**options)
            if not seen:                         # the dispatch arrives right after the first, empty look
                seen.append(await _staged(state))
                store.executor_line.moved()
            return found

        store.oldest_pending_oracle_mesh_dispatch = look_then_move
        started = time.monotonic()
        answer = _json(await asyncio.wait_for(oracle_mesh_read_poll(Asking(state)), LOOK_AGAIN))
        return seen[0], answer, time.monotonic() - started

    dispatch_id, answer, waited = asyncio.run(run())
    assert answer["dispatch"]["dispatch_id"] == dispatch_id and waited < 1


def test_polls_woken_by_one_dispatch_hand_it_out_once():
    async def run():
        state = _state(True)
        asks, polls = await _waiting(state, count=4)
        dispatch_id = await _staged(state)
        state.history_store.executor_line.moved()
        await asyncio.wait(polls, timeout=LOOK_AGAIN, return_when=asyncio.FIRST_COMPLETED)
        await asyncio.sleep(0.2)
        for ask in asks:                         # the ones still waiting are ended as their callers would
            ask.gone.set()
        answers = [_json(await asyncio.wait_for(poll, LOOK_AGAIN)) for poll in polls]
        row = await state.history_store._first(
            "SELECT state, nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?", dispatch_id)
        return dispatch_id, answers, row

    dispatch_id, answers, row = asyncio.run(run())
    handed = [answer["dispatch"] for answer in answers if answer["dispatch"] is not None]
    assert [dispatch["dispatch_id"] for dispatch in handed] == [dispatch_id]
    assert all(answer == {"ok": True, "dispatch": None} for answer in answers if answer["dispatch"] is None)
    assert row["nonce_sha256"] is not None


@pytest.mark.parametrize("ended_by", ["the caller left", "the server was told to stop"])
def test_a_poll_that_nobody_can_hear_ends_at_once_and_claims_nothing(ended_by, monkeypatch):
    async def run():
        state = _state(True)
        (ask,), (poll,) = await _waiting(state)
        dispatch_id = await _staged(state)       # staged without a wake: only the next look would find it
        started = time.monotonic()
        if ended_by == "the caller left":
            ask.gone.set()
        else:
            monkeypatch.setattr(held_request, "server_stopping", lambda: True)
        answer = _json(await asyncio.wait_for(poll, LOOK_AGAIN))
        waited = time.monotonic() - started
        claimed = await state.history_store._first(
            "SELECT nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?", dispatch_id)
        # The dispatch is still there for the next poll.
        after = _json(await oracle_mesh_read_poll(_Request(state, {})))
        return dispatch_id, answer, waited, claimed, after

    dispatch_id, answer, waited, claimed, after = asyncio.run(run())
    assert answer == {"ok": True, "dispatch": None} and waited < 1.5
    assert claimed["nonce_sha256"] is None and after["dispatch"]["dispatch_id"] == dispatch_id


def test_staging_a_dispatch_and_ending_one_both_move_the_line():
    async def run():
        state = _state(True)
        store, line = state.history_store, state.history_store.executor_line
        marks = [line.mark]
        await store._wake_helpers("dsp_" + "c" * 32)        # what a finished or settled dispatch calls
        marks.append(line.mark)
        tag = secrets.token_hex(8)
        await store.create_oracle_mesh_dispatch(
            user_id="usr_" + "b" * 32, run_id="run_" + tag, command_id="cmd-" + tag, request_id="request-" + tag,
            tool_request_ref="tool-" + tag, revision_ref="revision-1", evidence_ref=None,
            request_fingerprint="fixture-" + tag, account_ref="acct-1", workspace_ref="workspace",
            device_id="device-1", binding_ref=None, node_ref="node-ABC", root_ref="C:", path_relative="p.txt",
            file_path="C:/p.txt", expires_at=_moment(600), kind="read")
        marks.append(line.mark)
        return marks

    first, after_end, after_stage = asyncio.run(run())
    assert first < after_end < after_stage


def test_the_line_wakes_everyone_who_waits_and_a_mark_taken_earlier_needs_no_wait():
    async def run():
        line = ExecutorLine()
        mark = line.mark
        assert await line.moved_since(mark, asyncio.sleep(0.05)) is False
        waiting = [asyncio.create_task(line.moved_since(mark, asyncio.sleep(LOOK_AGAIN))) for _ in range(3)]
        await asyncio.sleep(0)
        line.moved()
        assert await asyncio.wait_for(asyncio.gather(*waiting), 1) == [True, True, True]
        started = time.monotonic()
        assert await line.moved_since(mark, asyncio.sleep(LOOK_AGAIN)) is True and time.monotonic() - started < 0.5

    asyncio.run(run())


def test_the_switch_is_a_plain_on_or_off():
    with pytest.raises(ValueError):
        create_app(connection=_connection(), channel_secret=SECRET, ownership_map=json.dumps(OWNERSHIP),
                   mode="mesh", executor_wake="on")
