"""#10144 follow-up: lane_status and job liveness read the presence receipt on both store shapes.

With ``PC_QUEUE_BACKEND=com2`` the presence store is the keyword-only queue proxy. Both
``oracle_mesh_poll.oracle_mesh_read_lane_status`` and ``pc_job_liveness._beat`` used to call its
``load`` with a positional device id, so the call raised ``TypeError``, the exception was turned
into ``row = None``, and lane_status beats were always empty. The local D1 store accepts either call
shape; the queue proxy only accepts keyword arguments. Both real stores are exercised here.
"""
from __future__ import annotations

import asyncio
import importlib.util
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from _support.migrated_db_template import fill_empty_connection
from _support.oracle_mesh_read_return_state import (
    History,
    Request,
    SECRET,
    call,
    setup_auth,
    state,
)

ROOT = Path(__file__).resolve().parents[3]
QUEUE = ROOT / "apps" / "padiem-mesh-queue"
MIGRATIONS = ROOT / "apps" / "padiem-chat" / "migrations"
sys.path.insert(0, str(QUEUE))

from app import oracle_mesh_read_return_routes as routes  # noqa: E402
from app import pc_job_liveness  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.mesh_device_presence_store import D1MeshDevicePresenceStore  # noqa: E402
from app.queue_store_proxy import (  # noqa: E402
    QueueBackedPresenceStore,
    QueueStoreClient,
)

CHANNEL = "synthetic-lane-channel-secret"
SERVICE = "synthetic-lane-service-secret"
PC_ONLINE = "pc-online@mesh"
PC_OFFLINE = "pc-offline@mesh"
PC_UNSEEN = "pc-unseen@mesh"


def _queue_module(name: str):
    unique = "mesh_queue_%s_lane_status_10144" % name
    module = sys.modules.get(unique)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(unique, QUEUE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[unique] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(unique, None)
        raise
    return module


class World:
    """One deployment shape: the local D1 store, or the com2 queue proxy over the real queue."""

    def __init__(self, shape: str):
        self.connection = sqlite3.connect(":memory:", isolation_level=None,
                                          check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        if shape == "local":
            fill_empty_connection(self.connection, MIGRATIONS)
            self.presence = D1MeshDevicePresenceStore(SqliteD1(self.connection))
            self.queue = None
        else:
            # PC_QUEUE_BACKEND=com2: the real queue service answers the proxies.
            _queue_module("schema").apply(self.connection)
            self.queue = _queue_module("service").create_app(
                connection=self.connection, channel_secret=CHANNEL, service_secret=SERVICE,
                legacy_map_lane=False)
            client = QueueStoreClient(
                origin="https://queue.invalid", service_secret=SERVICE,
                client_factory=lambda **kwargs: httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=self.queue), **kwargs))
            self.presence = QueueBackedPresenceStore(client)

    async def beat(self, device_id: str, connected: bool) -> None:
        assert await self.presence.upsert(
            device_id=device_id, connected=connected, received_at=datetime.now(timezone.utc),
            credential_generation=None, source="mesh") is True


def _lane_status_read(presence, device_ids):
    return call(
        routes.oracle_mesh_read_lane_status,
        Request({"device_ids": device_ids},
                state(history=History(), presence=presence), secret=SECRET),
    )


@pytest.mark.parametrize("shape", ["local", "com2"])
def test_lane_status_includes_presence_beats_from_the_real_store(shape, monkeypatch):
    setup_auth(monkeypatch)
    world = World(shape)

    async def seed():
        await world.beat(PC_ONLINE, True)
        await world.beat(PC_OFFLINE, False)

    asyncio.run(seed())
    status, body, _ = _lane_status_read(
        world.presence, [PC_ONLINE, PC_OFFLINE, PC_UNSEEN])
    assert status == 200, body
    beats = body["beats"]
    assert [beat["device_id"] for beat in beats] == [PC_ONLINE, PC_OFFLINE, PC_UNSEEN]
    assert beats[0]["seen"] is True
    assert beats[0]["connected"] is True
    assert isinstance(beats[0]["received_at"], str) and beats[0]["received_at"]
    assert beats[1]["seen"] is True
    assert beats[1]["connected"] is False
    assert isinstance(beats[1]["received_at"], str) and beats[1]["received_at"]
    assert beats[2] == {
        "device_id": PC_UNSEEN, "connected": None, "received_at": None, "seen": False,
    }


@pytest.mark.parametrize("shape", ["local", "com2"])
def test_job_liveness_beat_reads_the_real_store(shape):
    world = World(shape)

    async def seed():
        await world.beat(PC_ONLINE, True)

    asyncio.run(seed())
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        mesh_device_presence_store=world.presence)))

    async def go():
        beat = await pc_job_liveness._beat(request, PC_ONLINE)
        assert isinstance(beat, dict)
        assert beat["device_id"] == PC_ONLINE
        assert beat["connected"] is True

    asyncio.run(go())
