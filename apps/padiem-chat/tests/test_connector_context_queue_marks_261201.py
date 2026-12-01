"""#261201: the queue marks an owner; the Chat host takes the mark and ensures it once.

The queue process runs the presence beat with no identity authority and no identity
secret, so the beat leaves one mark per owner in the queue. The Chat host takes the
marks through the store RPC it already calls and ensures them under its own windows.

These tests build the real queue app (service.py create_app, its real routes and
store holders) and drive it with the real Chat client through an ASGI transport on
the same /internal/store door. No network is used.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import httpx

sys.path.insert(0, str(Path(__file__).parent))

import _support.pc_device_pairing as pairing              # noqa: E402
from app import oracle_mesh_presence as presence          # noqa: E402
from app import pairing_owner_connector_context as ctx    # noqa: E402
from app.identity_call_cache import CachedIdentityAuthority  # noqa: E402
from app.pairing_context_minute import ContextMinute, context_minute  # noqa: E402
from app.pc_device_pairing_store import D1PcPairingStore  # noqa: E402
from app.queue_store_proxy import QUEUE_CONTEXT_MARK_METHODS, QueueStoreClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
QUEUE = ROOT / "apps" / "padiem-mesh-queue"
ORIGIN = "https://queue.padiem.net"
SERVICE_SECRET = "queue-service-secret-value-261029"
CHANNEL_SECRET = "channel-secret-value-261201-test"
OWNER = "usr_" + "c" * 32
NODE = "node/meshdomain/member-pc-261201"
RUN = pairing.run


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
    """apps/padiem-mesh-queue/service.py by path under a unique name (the parity loader)."""
    name = "mesh_queue_service_connector_marks_261201"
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
    # One fixed minute for the whole test, so the counts are read in one place.
    app.state.pairing_connector_context_minute = ContextMinute(Clock(), proc="queue")
    return app


async def _member_with_an_active_link(connection):
    store = D1PcPairingStore(pairing.RealSQLiteD1(connection))
    issued = await store.issue_code(user_id=OWNER, issued_at=pairing._now())
    await store.redeem_code(code=issued["code"], mesh_node_id=NODE, label=None,
                            now=pairing._now(), verified=True)


async def _queue_beat(queue_app, *, clock=None):
    """One presence beat on the queue's own app, through the real receipt path."""
    entries = [{"device_id": NODE, "connected": True, "agent_name": None}]
    if clock is None:
        await presence._record_mesh_presence(
            SimpleNamespace(app=queue_app), queue_app.state.oracle_mesh_return_source, entries)
    else:
        original = presence.schedule_pairing_owner_context
        presence.schedule_pairing_owner_context = lambda app, owner: original(app, owner, clock=clock)
        try:
            await presence._record_mesh_presence(
                SimpleNamespace(app=queue_app), queue_app.state.oracle_mesh_return_source, entries)
        finally:
            presence.schedule_pairing_owner_context = original


def _client(queue_app):
    return QueueStoreClient(
        origin=ORIGIN, service_secret=SERVICE_SECRET,
        client_factory=lambda **options: httpx.AsyncClient(
            transport=httpx.ASGITransport(app=queue_app), **options))


def _chat_app(client, authority):
    state = SimpleNamespace(control_plane_identity_authority=authority, queue_client=client)
    state.pairing_connector_context_minute = ContextMinute(Clock(), proc="chat")
    return SimpleNamespace(state=state)


async def _settle():
    while ctx._BACKGROUND:
        await asyncio.sleep(0)


def test_the_queue_beat_marks_the_owner_and_the_chat_host_ensures_it_once():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        await _queue_beat(queue_app)
        assert context_minute(queue_app).snapshot()["marked"] == 1
        client = _client(queue_app)
        inner = Recording()
        chat = _chat_app(client, CachedIdentityAuthority(inner))

        assert await ctx.drain_context_marks(chat, client) == 1
        await _settle()
        assert inner.calls == [OWNER]
        counts = context_minute(chat).snapshot()
        assert counts["scheduled"] == 1 and counts["ensured"] == 1

    asyncio.run(flow())


def test_a_repeated_owner_is_not_asked_again_inside_the_windows():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        client = _client(queue_app)
        inner = Recording()
        chat = _chat_app(client, CachedIdentityAuthority(inner))

        await _queue_beat(queue_app)
        assert await ctx.drain_context_marks(chat, client) == 1
        await _settle()
        assert inner.calls == [OWNER]

        # The same owner beats again inside the queue's window: no new mark.
        await _queue_beat(queue_app)
        assert await ctx.drain_context_marks(chat, client) == 0
        assert context_minute(queue_app).snapshot()["throttled"] == 1

        # The queue's window has passed (a later round marks again). The Chat host's
        # ensured window still holds, so the owner is not asked a second time.
        later = time.monotonic() + 10_000
        assert await _queue_beat_marks(queue_app, clock=lambda: later) is True
        assert await ctx.drain_context_marks(chat, client) == 1
        await _settle()
        assert inner.calls == [OWNER]
        assert context_minute(chat).snapshot()["throttled"] == 1

    asyncio.run(flow())


async def _queue_beat_marks(queue_app, *, clock):
    """A beat with a chosen clock on the queue's mark window; True when a mark was left."""
    before = context_minute(queue_app).snapshot()["marked"]
    await _queue_beat(queue_app, clock=clock)
    return context_minute(queue_app).snapshot()["marked"] == before + 1


def test_a_chat_host_without_an_authority_counts_unavailable_and_asks_nothing(caplog):
    caplog.set_level(logging.WARNING)

    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        await _queue_beat(queue_app)
        client = _client(queue_app)
        chat = _chat_app(client, None)
        assert await ctx.drain_context_marks(chat, client) == 1
        await _settle()
        counts = context_minute(chat).snapshot()
        assert counts["unavailable"] == 1 and counts["scheduled"] == 0

    asyncio.run(flow())
    reasons = [r.getMessage() for r in caplog.records
               if "pairing_connector_context=unavailable" in r.getMessage()]
    assert reasons == ["pairing_connector_context=unavailable reason=authority_missing"]


def test_the_background_loop_on_the_host_takes_the_marks_without_a_call():
    async def flow():
        connection = pairing.database()
        await _member_with_an_active_link(connection)
        queue_app = _queue_app(connection)
        await _queue_beat(queue_app)
        client = _client(queue_app)
        inner = Recording()
        chat = _chat_app(client, CachedIdentityAuthority(inner))
        task = asyncio.ensure_future(ctx.run_context_mark_drain(chat, client, interval=0.01))
        for _ in range(300):
            if inner.calls:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        await _settle()
        assert inner.calls == [OWNER]

    asyncio.run(flow())


def test_the_minute_line_names_the_process_that_counted_it(caplog):
    caplog.set_level(logging.WARNING)
    clock = Clock()
    queue_minute = ContextMinute(clock, proc="queue")
    queue_minute.count("marked")
    clock.now += 61
    queue_minute.count("throttled")
    queue_minute.flush()
    lines = [r.getMessage() for r in caplog.records if "pairing_connector_context_minute" in r.getMessage()]
    assert any("proc=queue" in line and "marked=1" in line for line in lines)
    assert all("proc=chat" not in line for line in lines)


def test_the_queue_and_the_host_name_the_same_mark_method():
    spec = importlib.util.spec_from_file_location("mq_internal_store_marks", QUEUE / "internal_store.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.CONTEXT_MARK_METHODS == QUEUE_CONTEXT_MARK_METHODS == frozenset({"take_connector_context_owners"})
