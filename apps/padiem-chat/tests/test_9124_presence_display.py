"""#9124 display: a PC whose newest beat says connected is shown online, whichever source recorded it.

Access and execution keep the strict Mesh-only judgment, and the tests pin that too. Fakes and real
SQLite rows; no real PC and no import from another test module. Every call is bounded.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app import mcp_device_selection as selection
from app.claw_local_access_source import mesh_presence_connected, mesh_presence_online

DEVICE = "pc@mesh+9"
NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)


def _row(source, connected, age, *, device=DEVICE, generation=None, now=NOW):
    return {"device_id": device, "connected": connected, "source": source,
            "credential_generation": generation,
            "received_at": (now - timedelta(seconds=age)).isoformat()}


@pytest.mark.parametrize("source,generation,source_ok", [
    ("mesh", None, True), ("broker", 3, False), ("mesh", 7, False),
])
@pytest.mark.parametrize("age,connected,time_ok", [
    (0, True, True), (180, True, True), (181, True, False), (-1, True, False), (5, False, False),
])
def test_display_uses_the_same_mesh_only_rule_as_access(
    source, generation, source_ok, age, connected, time_ok,
):
    row = _row(source, connected, age, generation=generation)
    expected = source_ok and time_ok
    assert mesh_presence_connected(row, device_id=DEVICE, now=NOW) is expected
    assert mesh_presence_online(row, device_id=DEVICE, now=NOW) is expected


def test_display_refuses_a_foreign_device_a_malformed_device_or_an_unknown_source():
    assert not mesh_presence_connected(_row("broker", True, 5, generation=3), device_id="other@pc+1", now=NOW)
    assert not mesh_presence_connected(_row("mesh", True, 5, device="other@pc+1"), device_id=DEVICE, now=NOW)
    assert not mesh_presence_connected(_row("broker", True, 5, generation=3), device_id="not-a-pc", now=NOW)
    assert not mesh_presence_connected(_row("legacy", True, 5), device_id=DEVICE, now=NOW)
    assert not mesh_presence_connected(None, device_id=DEVICE, now=NOW)


def test_access_judgment_keeps_the_mesh_only_rule():
    broker = _row("broker", True, 5, generation=3)
    assert mesh_presence_online(broker, device_id=DEVICE, now=NOW) is False
    assert mesh_presence_online(_row("mesh", True, 5), device_id=DEVICE, now=NOW) is True


def test_device_listing_uses_the_one_mesh_online_rule(monkeypatch):
    class Presence:
        def __init__(self, row):
            self.row = row

        def load(self, *, device_id):
            return self.row if device_id == DEVICE else None

    async def owner_targets(request, owner_id):
        return [{"device_id": DEVICE, "label": "label", "id6": "123456"}]

    monkeypatch.setattr(selection, "_owner_targets", owner_targets)

    def online(row):
        # owner_devices reads the clock itself, so the beat must be stamped against the real now.
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
            mesh_device_presence_store=Presence(row))))
        listed, = asyncio.run(selection.owner_devices(request, owner_id="owner"))
        return listed["online"]

    real = datetime.now(timezone.utc)
    assert online(_row("mesh", True, 5, now=real)) is True
    assert online(_row("mesh", True, 400, now=real)) is False
    assert online(_row("mesh", False, 5, now=real)) is False
    assert online(_row("mesh", True, 5, generation=7, now=real)) is False
    assert online(_row("broker", True, 5, generation=3, now=real)) is False
    assert online(None) is False
