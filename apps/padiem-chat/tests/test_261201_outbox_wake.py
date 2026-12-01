"""#261201: the reply-outbox retry loop sleeps while no row waits, and wakes for work.

The loop used to check the queue every minute even when it was empty. Now an
empty queue costs nothing, an enqueued reply goes out at once, and a failed send
is retried at its due time (never later than the one-minute cadence). The switch
PADIEM_LOVETREE_OUTBOX_LOOP=poll restores the minute loop.
"""
from __future__ import annotations

import asyncio
import os
import secrets
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import app.lovetree_ops_outbox as outbox_mod
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.lovetree_ops_outbox import (
    LOOP_ENV,
    RETRY_CHECK_SECONDS,
    D1LovetreeOpsOutbox,
    _loop_mode,
    retry_loop,
    schedule_dispatch,
)
from _support.feedback_store import database

_SECRET = secrets.token_urlsafe(32)
SETTINGS = Settings(
    auth_mode="password", public_base_url="https://chat.example.test",
    session_secret=secrets.token_urlsafe(32),
    site_feedback_secret_lovetree=_SECRET,
    site_feedback_reply_secret_lovetree=_SECRET,
    site_feedback_reply_url_lovetree="https://lovetree.test/api/ops-feedback/ingest",
)


class FakeClient:
    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.posts = []

    async def post(self, url, *, content, headers):
        self.posts.append({"url": url, "content": content, "headers": headers})
        return SimpleNamespace(status_code=self.statuses.pop(0) if self.statuses else 200)

    async def aclose(self):
        pass


def _state(db, *, wake=True):
    outbox = D1LovetreeOpsOutbox(SqliteD1(db))
    state = SimpleNamespace(settings=SETTINGS, lovetree_ops_outbox=outbox,
                            lovetree_ops_process_lock=None, lovetree_ops_tasks=set())
    if wake:
        state.lovetree_ops_wake = asyncio.Event()
    return state


@pytest.mark.asyncio
async def test_an_empty_outbox_is_never_dispatched_while_idle(monkeypatch):
    db, _ = database(full=True)
    try:
        state = _state(db)
        dispatches = []

        async def counting(st, **kwargs):
            dispatches.append(1)
            return None

        monkeypatch.setattr(outbox_mod, "dispatch_under_lock", counting)
        # A polling loop with a 10 ms period would dispatch dozens of times here.
        monkeypatch.setattr(outbox_mod, "RETRY_CHECK_SECONDS", 0.01)
        task = asyncio.ensure_future(retry_loop(state, mode="wake"))
        await asyncio.sleep(0.3)
        task.cancel()
        assert dispatches == [], "an empty queue is never dispatched"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_reply_enqueued_while_idle_goes_out_at_once(monkeypatch):
    db, _ = database(full=True)
    try:
        state = _state(db)
        client = FakeClient(200)
        monkeypatch.setattr(outbox_mod.httpx, "AsyncClient", lambda **kwargs: client)
        # The timer is far too late to explain a prompt send.
        monkeypatch.setattr(outbox_mod, "RETRY_CHECK_SECONDS", 3600)
        task = asyncio.ensure_future(retry_loop(state, mode="wake"))
        await asyncio.sleep(0.05)
        await state.lovetree_ops_outbox.enqueue_reply(
            feedback_id="fb_261201_wake", external_feedback_id="1", body="답글")
        schedule_dispatch(state)
        for _ in range(200):
            if client.posts:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        assert len(client.posts) == 1, "the reply is sent without waiting for the timer"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_a_failed_send_is_retried_at_its_due_time_not_at_the_cap(monkeypatch):
    db, _ = database(full=True)
    try:
        state = _state(db)
        client = FakeClient(500, 200)
        monkeypatch.setattr(outbox_mod.httpx, "AsyncClient", lambda **kwargs: client)
        monkeypatch.setattr(outbox_mod, "RETRY_DELAYS_SECONDS", (0.2, 300, 1800, 7200, 43200))
        # The cap is an hour: only the due time can explain a second send within seconds.
        monkeypatch.setattr(outbox_mod, "RETRY_CHECK_SECONDS", 3600)
        task = asyncio.ensure_future(retry_loop(state, mode="wake"))
        await asyncio.sleep(0.05)
        await state.lovetree_ops_outbox.enqueue_reply(
            feedback_id="fb_261201_retry", external_feedback_id="2", body="재시도")
        schedule_dispatch(state)
        for _ in range(300):
            if len(client.posts) >= 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        assert len(client.posts) == 2, "the retry goes out when it is due"
    finally:
        db.close()


@pytest.mark.asyncio
async def test_poll_mode_keeps_the_one_minute_cadence_as_before(monkeypatch):
    db, _ = database(full=True)
    try:
        state = _state(db, wake=False)
        dispatches = []
        sleeps = []

        async def counting(st, **kwargs):
            dispatches.append(1)
            return None

        async def fake_sleep(seconds):
            sleeps.append(seconds)
            if len(sleeps) >= 3:
                raise asyncio.CancelledError()

        monkeypatch.setattr(outbox_mod, "dispatch_under_lock", counting)
        with pytest.raises(asyncio.CancelledError):
            await retry_loop(state, sleep=fake_sleep, mode="poll")
        assert len(dispatches) == 3
        assert sleeps == [RETRY_CHECK_SECONDS] * 3
    finally:
        db.close()


def test_the_environment_switch_selects_poll_mode():
    with patch.dict(os.environ, {LOOP_ENV: "poll"}):
        assert _loop_mode() == "poll"
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop(LOOP_ENV, None)
        assert _loop_mode() == "wake"


@pytest.mark.asyncio
async def test_a_row_that_cannot_be_sent_yet_is_checked_at_a_steady_pace_not_in_a_loop(monkeypatch):
    db, _ = database(full=True)
    try:
        no_config = SimpleNamespace(settings=Settings(
            auth_mode="password", public_base_url="https://chat.example.test",
            session_secret=secrets.token_urlsafe(32)),
            lovetree_ops_outbox=D1LovetreeOpsOutbox(SqliteD1(db)),
            lovetree_ops_process_lock=None, lovetree_ops_tasks=set(),
            lovetree_ops_wake=asyncio.Event())
        await no_config.lovetree_ops_outbox.enqueue_reply(
            feedback_id="fb_261201_cfg", external_feedback_id="3", body="설정 전")
        checks = []
        real = outbox_mod.dispatch_under_lock

        async def counting(st, **kwargs):
            checks.append(1)
            return await real(st, **kwargs)

        monkeypatch.setattr(outbox_mod, "dispatch_under_lock", counting)
        monkeypatch.setattr(outbox_mod, "RETRY_CHECK_SECONDS", 0.1)
        task = asyncio.ensure_future(retry_loop(no_config, mode="wake"))
        await asyncio.sleep(0.5)
        task.cancel()
        # About one check per 0.1 s: a tight loop would run hundreds of times here.
        assert 1 <= len(checks) <= 12, checks
    finally:
        db.close()
