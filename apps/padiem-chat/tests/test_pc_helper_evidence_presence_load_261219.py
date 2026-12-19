"""#10142: the helper report ask reads the PC presence receipt on both store shapes.

In operation with ``PC_QUEUE_BACKEND=com2`` the presence store is the keyword-only queue proxy.
``pc_helper_evidence._connected`` used to call its ``load`` with a positional device id, so every
look raised ``TypeError``, the failure was logged as swallowed, and the helper report was never
asked for. The local D1 store accepts either call shape; the queue proxy only accepts keyword
arguments. Both real stores are exercised here with true and false receipts, and the helper ask is
checked to follow the connection answer.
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

ROOT = Path(__file__).resolve().parents[3]
QUEUE = ROOT / "apps" / "padiem-mesh-queue"
MIGRATIONS = ROOT / "apps" / "padiem-chat" / "migrations"
sys.path.insert(0, str(QUEUE))

from app import pc_helper_evidence as evidence  # noqa: E402
from app.d1_sqlite import SqliteD1  # noqa: E402
from app.mesh_device_presence_store import D1MeshDevicePresenceStore  # noqa: E402
from app.queue_store_proxy import (  # noqa: E402
    QueueBackedPresenceStore,
    QueueStoreClient,
)

CHANNEL = "synthetic-helper-channel-secret"
SERVICE = "synthetic-helper-service-secret"
PC = "node//synthetic-pc-one"


def _queue_module(name: str):
    unique = "mesh_queue_%s_helper_connected_10142" % name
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

    async def beat(self, connected: bool) -> None:
        assert await self.presence.upsert(
            device_id=PC, connected=connected, received_at=datetime.now(timezone.utc),
            credential_generation=None, source="mesh") is True


class RecordingDrive:
    def __init__(self, verdict: str = "fresh"):
        self.verdict = verdict
        self.asked: list[str] = []

    async def load_helper_ready(self, *, device_id):
        return None

    async def request_helper_refresh(self, *, device_id, **_extra):
        self.asked.append(device_id)
        return self.verdict


def _state(world: World, drive: RecordingDrive):
    return SimpleNamespace(
        mesh_device_presence_store=world.presence,
        mesh_device_drive_store=drive,
    )


@pytest.mark.parametrize("shape", ["local", "com2"])
def test_connected_reads_true_and_false_receipts_from_the_real_store(shape):
    world = World(shape)
    state = _state(world, RecordingDrive())

    async def go():
        await world.beat(True)
        assert await evidence._connected(state, PC) is True
        await world.beat(False)
        assert await evidence._connected(state, PC) is False

    asyncio.run(go())


@pytest.mark.parametrize("shape", ["local", "com2"])
def test_helper_report_is_asked_for_only_when_connected(shape):
    world = World(shape)
    drive = RecordingDrive()
    state = _state(world, drive)

    async def go():
        await world.beat(True)
        assert await evidence.ensure_helper_report(state, PC, wait=False) is True
        assert drive.asked == [PC]
        await world.beat(False)
        assert await evidence.ensure_helper_report(state, PC, wait=False) is False
        assert drive.asked == [PC]

    asyncio.run(go())
