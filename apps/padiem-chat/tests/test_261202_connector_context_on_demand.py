"""#261202: the Chat host asks the queue for connector-context marks only when told.

The drain used to ask the queue every ten seconds whether or not a mark waited. Now the
queue says on an answer the host already gets ("pending_context_marks") that marks wait,
and the host asks then. After a pairing change it also asks at the old cadence for a
bounded while, so a mark the beat leaves later is still taken within one cadence.

These tests build the real queue app and drive it with the real Chat client through an
ASGI transport on the same /internal/store door. No network is used.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).parent))

import _support.pc_device_pairing as pairing                  # noqa: E402
from app import oracle_mesh_presence as presence              # noqa: E402
from app import pairing_owner_connector_context as ctx        # noqa: E402
from app.identity_call_cache import CachedIdentityAuthority   # noqa: E402
from app.pairing_context_minute import ContextMinute          # noqa: E402
from app.pc_device_pairing_store import D1PcPairingStore      # noqa: E402
from app.queue_store_proxy import (                           # noqa: E402
    INTERNAL_STORE_PATH,
    QUEUE_SERVICE_SECRET_HEADER,
    QueueBackedPairingStore,
    QueueStoreClient,
)

ROOT = Path(__file__).resolve().parents[3]
QUEUE = ROOT / "apps" / "padiem-mesh-queue"
ORIGIN = "https://queue.padiem.net"
SERVICE_SECRET = "queue-service-secret-value-261029"
CHANNEL_SECRET = "channel-secret-value-261202-test"
OWNER = "usr_" + "d" * 32
NODE = "node/meshdomain/member-pc-261202"
TAKE = "take_connector_context_owners"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Recording:
    def __init__(self):
        self.calls = []

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.calls.append(product_user_id)


def _queue_service():
    name = "mesh_queue_service_connector_on_demand_261202"
    module = sys.modules.get(name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(name, QUEUE / "service.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _queue_app(connection):
    mapping = json.dumps([{
        "account_ref": "acct-1", "device_id": "device-1", "node_ref": "node//NEWPC",
        "root_ref": "C:", "path_relative": "p.txt", "file_path": "C:/p.txt",
        "command_exec": True,
    }])
    app = _queue_service().create_app(
        connection=connection, channel_secret=CHANNEL_SECRET, mode="mesh",
        ownership_map=mapping, service_secret=SERVICE_SECRET)
    app.state.pairing_connector_context_minute = ContextMinute(Clock(), proc="queue")
    return app


async def _member_with_an_active_link(connection):
    store = D1PcPairingStore(pairing.RealSQLiteD1(connection))
    issued = await store.issue_code(user_id=OWNER, issued_at=pairing._now())
    await store.redeem_code(code=issued["code"], mesh_node_id=NODE, label=None,
                            now=pairing._now(), verified=True)


async def _queue_beat(queue_app):
    entries = [{"device_id": NODE, "connected": True, "agent_name": None}]
    await presence._record_mesh_presence(
        SimpleNamespace(app=queue_app), queue_app.state.oracle_mesh_return_source, entries)


def _client(queue_app):
    return QueueStoreClient(
        origin=ORIGIN, service_secret=SERVICE_SECRET,
        client_factory=lambda **options: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=queue_app), **options))


def _counting(client):
    """Every method name the client sends to the queue, in order."""
    seen: list[str] = []
    original = client.call

    async def counted(method, **arguments):
        seen.append(method)
        return await original(method, **arguments)

    client.call = counted
    return seen


def _chat_app(client, inner):
    state = SimpleNamespace(
        control_plane_identity_authority=CachedIdentityAuthority(inner), queue_client=client)
    state.pairing_connector_context_minute = ContextMinute(Clock(), proc="chat")
    return SimpleNamespace(state=state)


async def _until(predicate, seconds=3.0):
    stop = time.monotonic() + seconds
    while time.monotonic() < stop:
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return predicate()


async def _stop(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    while ctx._BACKGROUND:
        await asyncio.sleep(0)


def test_with_no_marks_the_queue_is_not_asked_for_twenty_rounds():
    async def flow():
        connection = pairing.database()
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        seen = _counting(client)
        chat = _chat_app(client, Recording())
        store = QueueBackedPairingStore(client)
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=0.02))
        assert await _until(lambda: seen.count(TAKE) == 1)
        startup = seen.count(TAKE)
        for _ in range(20):
            # Ordinary store answers: no mark waits, so none of them asks for one.
            await store.list_links(user_id=OWNER)
            await asyncio.sleep(0.03)
        takes_after = seen.count(TAKE)
        supported = client.context_marks_supported
        await _stop(task)
        # One ask at start tells the host the queue reports waiting marks; then none.
        assert startup == 1
        assert supported is True
        assert takes_after == startup

    asyncio.run(flow())


def test_a_waiting_mark_is_taken_on_the_next_answer_not_before():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        seen = _counting(client)
        inner = Recording()
        chat = _chat_app(client, inner)
        store = QueueBackedPairingStore(client)
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=60.0))
        assert await _until(lambda: seen.count(TAKE) == 1)
        await _queue_beat(queue_app)  # a mark now waits at the queue
        await asyncio.sleep(0.15)
        quiet = seen.count(TAKE)      # no answer came, so the host has not asked
        await store.list_links(user_id=OWNER)  # the next answer carries the count
        assert await _until(lambda: inner.calls == [OWNER])
        takes = seen.count(TAKE)
        await asyncio.sleep(0.1)
        takes_later = seen.count(TAKE)
        await _stop(task)
        assert quiet == 1
        assert takes == 2 and takes_later == 2   # exactly one ask for the one mark
        assert inner.calls == [OWNER]

    asyncio.run(flow())


def test_a_pairing_change_is_followed_by_the_context_within_one_cadence():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        seen = _counting(client)
        inner = Recording()
        chat = _chat_app(client, inner)
        store = QueueBackedPairingStore(client)
        cadence = 0.05
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=cadence))
        assert await _until(lambda: seen.count(TAKE) == 1)
        links = await store.list_links(user_id=OWNER)
        link_id = links[0]["link_id"]
        await store.pause_link(user_id=OWNER, link_id=link_id, now=pairing._now())
        await store.resume_link(user_id=OWNER, link_id=link_id, now=pairing._now())
        # The beat leaves its mark later, with no store answer coming from this host.
        await _queue_beat(queue_app)
        started = time.monotonic()
        assert await _until(lambda: inner.calls == [OWNER])
        elapsed = time.monotonic() - started
        await _stop(task)
        assert inner.calls == [OWNER]
        # Ten times the cadence is a generous bound for timer coarseness; the production
        # cadence is ten seconds, so this is the same shape at a hundredth of the scale.
        assert elapsed < cadence * 10

    asyncio.run(flow())


def test_after_the_watch_window_closes_the_queue_is_asked_only_when_told(monkeypatch):
    monkeypatch.setattr(ctx, "CONTEXT_MARK_WATCH_SECONDS", 0.2)

    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        seen = _counting(client)
        inner = Recording()
        chat = _chat_app(client, inner)
        store = QueueBackedPairingStore(client)
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=0.04))
        assert await _until(lambda: seen.count(TAKE) == 1)
        links = await store.list_links(user_id=OWNER)
        await store.pause_link(user_id=OWNER, link_id=links[0]["link_id"], now=pairing._now())
        await asyncio.sleep(0.5)   # the window (0.2 s) has closed
        closed_at = seen.count(TAKE)
        await asyncio.sleep(0.3)
        later = seen.count(TAKE)
        await _stop(task)
        assert later == closed_at, "no ask after the window closed"
        assert closed_at > 1, "the window did ask at the cadence while it was open"

    asyncio.run(flow())


def test_two_workers_process_the_same_mark_once():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client_a, client_b = _client(queue_app), _client(queue_app)
        seen_a, seen_b = _counting(client_a), _counting(client_b)
        inner_a, inner_b = Recording(), Recording()
        chat_a, chat_b = _chat_app(client_a, inner_a), _chat_app(client_b, inner_b)
        store_a, store_b = QueueBackedPairingStore(client_a), QueueBackedPairingStore(client_b)
        task_a = asyncio.ensure_future(ctx.run_context_mark_drain(chat_a, client_a, interval=60.0))
        task_b = asyncio.ensure_future(ctx.run_context_mark_drain(chat_b, client_b, interval=60.0))
        assert await _until(lambda: seen_a.count(TAKE) == 1 and seen_b.count(TAKE) == 1)
        await _queue_beat(queue_app)
        # Both workers are told on their next answers, and both may ask.
        await asyncio.gather(store_a.list_links(user_id=OWNER), store_b.list_links(user_id=OWNER))
        assert await _until(lambda: len(inner_a.calls) + len(inner_b.calls) >= 1)
        await asyncio.sleep(0.2)
        await _stop(task_a, task_b)
        # The queue hands each mark to one taker, so the owner is processed once in total.
        assert len(inner_a.calls) + len(inner_b.calls) == 1

    asyncio.run(flow())


def test_the_queue_hands_each_mark_to_one_taker():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        await _queue_beat(queue_app)
        client_a, client_b = _client(queue_app), _client(queue_app)
        first, second = await asyncio.gather(
            client_a.call(TAKE, limit=50), client_b.call(TAKE, limit=50))
        assert sorted([first, second], key=len) == [[], [OWNER]]

    asyncio.run(flow())


def test_the_switch_restores_the_ten_second_drain(monkeypatch, caplog):
    monkeypatch.setenv(ctx.CONTEXT_MARK_MODE_ENV, "poll")
    monkeypatch.setattr(ctx, "CONTEXT_MARK_SUMMARY_SECONDS", 0.2)
    caplog.set_level(logging.WARNING)

    async def flow():
        connection = pairing.database()
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        seen = _counting(client)
        chat = _chat_app(client, Recording())
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=0.03))
        # With nothing marked, poll mode still asks on every interval.
        assert await _until(lambda: seen.count(TAKE) >= 6)
        assert await _until(lambda: any(
            "connector_context_drain" in r.getMessage() for r in caplog.records))
        await _stop(task)

    asyncio.run(flow())
    lines = [r.getMessage() for r in caplog.records if "connector_context_drain" in r.getMessage()]
    assert lines and all(line.startswith("connector_context_drain mode=poll calls=") for line in lines)


def test_a_queue_that_does_not_report_marks_keeps_the_poll_cadence(monkeypatch, caplog):
    monkeypatch.setattr(ctx, "CONTEXT_MARK_SUMMARY_SECONDS", 0.2)
    caplog.set_level(logging.WARNING)

    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        # An older queue never puts the count on an answer.
        client._note_pending_marks = lambda body: None
        seen = _counting(client)
        inner = Recording()
        chat = _chat_app(client, inner)
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=0.03))
        assert await _until(lambda: seen.count(TAKE) >= 1)
        await _queue_beat(queue_app)
        assert await _until(lambda: inner.calls == [OWNER])
        # The host never learned the queue reports marks, so it keeps asking on its cadence.
        assert await _until(lambda: seen.count(TAKE) >= 5)
        assert await _until(lambda: any(
            "connector_context_drain" in r.getMessage() for r in caplog.records))
        supported = client.context_marks_supported
        await _stop(task)
        assert supported is False

    asyncio.run(flow())
    lines = [r.getMessage() for r in caplog.records if "connector_context_drain" in r.getMessage()]
    assert lines and all(line.startswith("connector_context_drain mode=poll calls=") for line in lines)


def test_the_observation_line_names_the_mode_the_calls_and_the_owners_processed(monkeypatch, caplog):
    monkeypatch.setattr(ctx, "CONTEXT_MARK_SUMMARY_SECONDS", 0.25)
    caplog.set_level(logging.WARNING)

    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        await _queue_beat(queue_app)
        client = _client(queue_app)
        inner = Recording()
        chat = _chat_app(client, inner)
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=60.0))
        assert await _until(lambda: inner.calls == [OWNER])
        await asyncio.sleep(0.6)
        await _stop(task)

    asyncio.run(flow())
    lines = [r.getMessage() for r in caplog.records if "connector_context_drain" in r.getMessage()]
    shape = re.compile(r"^connector_context_drain mode=on_demand calls=(\d+) processed=(\d+)$")
    parsed = [shape.match(line) for line in lines]
    assert parsed and all(parsed), lines
    # The startup ask (one call, one owner) lands in the first window; the idle windows after it count none.
    assert (int(parsed[0].group(1)), int(parsed[0].group(2))) == (1, 1)
    assert all(int(match.group(1)) == 0 for match in parsed[1:])


def test_the_store_door_reports_waiting_marks_only_when_they_wait():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)

        async def raw(method, **arguments):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=queue_app)) as http:
                response = await http.post(
                    ORIGIN + INTERNAL_STORE_PATH,
                    json={"method": method, "arguments": arguments},
                    headers={QUEUE_SERVICE_SECRET_HEADER: SERVICE_SECRET})
            assert response.status_code == 200, response.text
            return response.json()

        quiet = await raw("list_active_device_ids")
        await _queue_beat(queue_app)
        waiting = await raw("list_active_device_ids")
        taken = await raw(TAKE, limit=50)
        drained = await raw("list_active_device_ids")
        empty_take = await raw(TAKE, limit=50)
        # An ordinary answer is unchanged while nothing waits ...
        assert set(quiet) == {"ok", "result"}
        # ... says how many wait while something does ...
        assert waiting["pending_context_marks"] == 1
        # ... and the take itself always carries the count, so a host can tell this queue.
        assert taken["result"] == [OWNER] and taken["pending_context_marks"] == 0
        assert set(drained) == {"ok", "result"}
        assert empty_take["result"] == [] and empty_take["pending_context_marks"] == 0

    asyncio.run(flow())
