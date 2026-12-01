"""Drive lists on demand: asked for by a person, reused for ten minutes, read by the executor."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import httpx

from app.mesh_device_drive_routes import MESH_DEVICE_DRIVE_TARGETS_PATH
from app.queue_store_proxy import QueueBackedDriveStore, QueueStoreClient
from test_mesh_device_drives import (
    DEVICE, DRIVE, OTHER, SERVICE, app_and_db, link, post,
)


def proxy_for(app):
    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)

    return QueueBackedDriveStore(QueueStoreClient(
        origin="https://queue.invalid", service_secret=SERVICE, client_factory=factory))


async def targets(app):
    return (await post(app, {}, path=MESH_DEVICE_DRIVE_TARGETS_PATH)).json()


def test_nobody_is_requested_until_a_person_asks():
    async def run():
        app, db = app_and_db()
        link(db)
        assert await targets(app) == {"ok": True, "device_ids": [DEVICE], "requested": []}
    asyncio.run(run())


def test_a_request_reaches_the_executor_once_and_is_cleared_by_the_report():
    async def run():
        app, db = app_and_db()
        link(db)
        proxy = proxy_for(app)
        assert await proxy.request_drive_refresh(device_id=DEVICE) is True
        assert (await targets(app))["requested"] == [DEVICE]
        # An open screen asking again does not queue a second read.
        assert await proxy.request_drive_refresh(device_id=DEVICE) is False
        assert (await targets(app))["requested"] == [DEVICE]
        # The executor's report ends the request and starts the ten-minute reuse.
        assert (await post(app, {"device_id": DEVICE, "drives": [DRIVE]})).status_code == 200
        assert (await targets(app))["requested"] == []
        assert await proxy.request_drive_refresh(device_id=DEVICE) is False
        assert (await targets(app))["requested"] == []
    asyncio.run(run())


def test_only_an_active_paired_pc_can_be_requested_through_the_targets_door():
    async def run():
        app, db = app_and_db()
        link(db)
        proxy = proxy_for(app)
        assert await proxy.request_drive_refresh(device_id=OTHER) is True
        assert (await targets(app))["requested"] == []
        assert (await targets(app))["device_ids"] == [DEVICE]
    asyncio.run(run())


def test_the_list_is_reused_for_ten_minutes_then_asked_for_again():
    async def run():
        app, db = app_and_db()
        link(db)
        store = app.state.mesh_device_drive_store
        proxy = proxy_for(app)
        assert (await post(app, {"device_id": DEVICE, "drives": [DRIVE]})).status_code == 200
        stamp = datetime.now(timezone.utc)
        for minutes, expected in ((9, False), (11, True)):
            store._drive_asked.clear()
            store._drive_requests.clear()
            store._now = lambda minutes=minutes: stamp + timedelta(minutes=minutes)
            assert await proxy.request_drive_refresh(device_id=DEVICE) is expected
    asyncio.run(run())


def test_an_unanswered_request_is_forgotten_and_not_repeated_at_once():
    async def run():
        app, db = app_and_db()
        link(db)
        store = app.state.mesh_device_drive_store
        proxy = proxy_for(app)
        base = datetime.now(timezone.utc)
        store._now = lambda: base
        assert await proxy.request_drive_refresh(device_id=DEVICE) is True
        store._now = lambda: base + timedelta(seconds=60)
        assert (await targets(app))["requested"] == [DEVICE]
        assert await proxy.request_drive_refresh(device_id=DEVICE) is False
        store._now = lambda: base + timedelta(seconds=121)
        assert (await targets(app))["requested"] == []  # forgotten after two rounds
        assert await proxy.request_drive_refresh(device_id=DEVICE) is True  # asked again later
    asyncio.run(run())
