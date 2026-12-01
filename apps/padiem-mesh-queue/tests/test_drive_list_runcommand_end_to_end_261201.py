"""A person's look at the drive list becomes exactly one ordinary remote command to that PC.

The queue app, its SQLite tables, the Chat store proxy, the reporter, the drive source and the
executor's command helper are the production code; only the command port (the MeshCentral
socket) and the clock are fakes. Each test ends after a fixed number of rounds.
"""
from __future__ import annotations

import asyncio
import base64
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

import httpx

from app.mesh_device_drive_routes import MESH_DEVICE_DRIVE_TARGETS_PATH
from app.queue_store_proxy import QueueBackedDriveStore, QueueStoreClient
from kagent import local_agent_mesh_drive_inventory as inventory
from kagent.local_agent_mesh_drive_command import (
    DRIVE_COMMAND_SCRIPT, DRIVE_MARKER, MeshDriveCommandSource, run_drive_command,
)
from kagent.local_agent_mesh_drive_reporter import MeshDriveReporter
from kagent.local_agent_pc_probe import PcProbeStats
from test_mesh_device_drives import CHANNEL, DEVICE, DRIVE, SERVICE, app_and_db, link, post

ROUNDS = 5


class FakePort:
    def __init__(self):
        self.calls = []
        self.fail = False

    def run_command(self, *, node_ref, command, timeout_seconds=None, reap_idle_on_timeout=True):
        self.calls.append({"node_ref": node_ref, "command": command})
        if self.fail:
            return SimpleNamespace(termination="no_reply", exit_code=None, output=b"")
        encoded = base64.b64encode(json.dumps([DRIVE]).encode("utf-8")).decode("ascii")
        return SimpleNamespace(termination="no_exit_code", exit_code=None,
                               output=("banner\r\n" + DRIVE_MARKER + encoded + "\r\n").encode())


def rig():
    app, db = app_and_db()
    link(db)
    port = FakePort()
    executor = SimpleNamespace(_command_port=port, _console_lock=lambda node: __import__("contextlib").nullcontext())
    clock = [0.0]

    def channel(path, body):
        response = asyncio.run(post(app, body, channel=CHANNEL, path=path))
        return response.status_code, response.json()

    reporter = MeshDriveReporter(
        post=channel, on_demand=True, clock=lambda: clock[0],
        source=MeshDriveCommandSource(run=lambda node: run_drive_command(executor, node)))

    def factory(**kwargs):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)

    proxy = QueueBackedDriveStore(QueueStoreClient(
        origin="https://queue.invalid", service_secret=SERVICE, client_factory=factory))
    return app, db, port, reporter, proxy, clock


def test_one_request_is_one_command_and_the_list_is_reused_for_ten_minutes():
    app, db, port, reporter, proxy, clock = rig()
    store = app.state.mesh_device_drive_store
    base = datetime.now(timezone.utc)
    store._now = lambda: base

    async def ask():
        return await proxy.request_drive_refresh(device_id=DEVICE)

    # Nobody looked: every round sends the PC nothing.
    for _ in range(ROUNDS):
        assert reporter.tick() == 0
        clock[0] += 30
    assert port.calls == []

    # One look: one command, one stored list.
    assert asyncio.run(ask()) is True
    assert reporter.tick() == 1
    assert len(port.calls) == 1
    assert port.calls[0]["node_ref"] == DEVICE and port.calls[0]["command"] == DRIVE_COMMAND_SCRIPT
    assert db.execute("SELECT count(*) FROM mesh_device_drives").fetchone()[0] == 1

    # The screen keeps asking every thirty seconds for nine minutes: zero more commands.
    for _ in range(ROUNDS * 3):
        clock[0] += 30
        store._now = lambda: base + timedelta(seconds=clock[0])
        assert asyncio.run(ask()) is False
        assert reporter.tick() == 0
    assert len(port.calls) == 1

    # After ten minutes the next look is a new request and a new single command.
    clock[0] += 600
    store._now = lambda: base + timedelta(seconds=clock[0])
    assert asyncio.run(ask()) is True
    assert reporter.tick() == 1
    assert len(port.calls) == 2


def test_a_failed_read_is_not_repeated_inside_the_same_request():
    app, db, port, reporter, proxy, clock = rig()
    store = app.state.mesh_device_drive_store
    base = datetime.now(timezone.utc)
    store._now = lambda: base + timedelta(seconds=clock[0])
    port.fail = True
    assert asyncio.run(proxy.request_drive_refresh(device_id=DEVICE)) is True
    assert reporter.tick() == 0
    for _ in range(3):  # the queue still lists the PC for two minutes
        clock[0] += 30
        store._now = lambda: base + timedelta(seconds=clock[0])
        assert reporter.tick() == 0
    assert len(port.calls) == 1
    assert db.execute("SELECT count(*) FROM mesh_device_drives").fetchone()[0] == 0  # not an empty list
    # Two minutes on, a new look asks again and the PC answers.
    clock[0] += 31
    store._now = lambda: base + timedelta(seconds=clock[0])
    port.fail = False
    assert asyncio.run(proxy.request_drive_refresh(device_id=DEVICE)) is True
    assert reporter.tick() == 1
    assert len(port.calls) == 2


def test_no_agent_console_expression_is_ever_sent():
    app, db, port, reporter, proxy, clock = rig()
    stats = PcProbeStats()
    never = patch.object(inventory.subprocess, "run", side_effect=AssertionError("console bridge started"))
    bridge = patch.object(inventory.MeshDriveInventorySource, "__init__",
                          side_effect=AssertionError("console bridge built"))
    with never, bridge, patch("kagent.local_agent_mesh_drive_command.STATS", stats):
        assert asyncio.run(proxy.request_drive_refresh(device_id=DEVICE)) is True
        assert reporter.tick() == 1
    command = port.calls[0]["command"]
    assert "eval" not in command.lower() and "PADIEM_REQUEST_ID" not in command
    assert "console" not in command.lower()
    # One remote command, no console expression: the pc_probe line says so.
    assert stats.take_line().endswith("sent=0 downloads=0 drive_on_demand=1")
