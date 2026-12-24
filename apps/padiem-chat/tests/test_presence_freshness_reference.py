"""The device_offline fix: a beat written while a request waits is fresh, not negative.

The gate's reference time was the request's start. A beat that landed during the
queue calls before the presence read is newer than that start, which the freshness
rule reads as a negative age and refuses. These tests pin the corrected reference:
a beat written before the read is measured against its own time; a stale receipt,
a receipt from after the read, a broker-source receipt, a missing row and a foreign
row keep the answers they had.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.mesh_presence_rule import freshness_reference as _freshness_reference
from app.pc_work_context import _mesh_presence_probe

DEVICE = "fixturedevice00000000000000000000000000000000000000gZbmfi$D62t1"


def _stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def _row(received: datetime, **changes):
    row = {"device_id": DEVICE, "connected": True, "received_at": _stamp(received),
           "source": "mesh", "credential_generation": None}
    row.update(changes)
    return row


class _Store:
    def __init__(self, receipt=None, error=None):
        self._receipt = receipt
        self._error = error

    async def load(self, *, device_id):
        if self._error is not None:
            raise self._error
        return self._receipt


def _request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(mesh_device_presence_store=store)))


async def _probe(receipt, *, requested):
    return await _mesh_presence_probe(_request(_Store(receipt)), device_id=DEVICE, now=requested)


def _requested_seconds_ago(seconds: float) -> datetime:
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)


@pytest.mark.asyncio
async def test_a_beat_written_while_the_request_waited_is_online():
    requested = _requested_seconds_ago(5)
    receipt = _row(datetime.now(timezone.utc) - timedelta(seconds=1))
    online, _row_read, load = await _probe(receipt, requested=requested)
    assert (online, load) == (True, "ok")


@pytest.mark.asyncio
async def test_a_fresh_beat_from_before_the_request_is_still_online():
    requested = _requested_seconds_ago(1)
    receipt = _row(datetime.now(timezone.utc) - timedelta(seconds=15))
    assert (await _probe(receipt, requested=requested))[0] is True


@pytest.mark.asyncio
async def test_a_stale_receipt_is_still_offline():
    requested = _requested_seconds_ago(1)
    receipt = _row(datetime.now(timezone.utc) - timedelta(seconds=200))
    assert (await _probe(receipt, requested=requested))[0] is False


@pytest.mark.asyncio
async def test_a_receipt_newer_than_the_read_is_still_refused():
    requested = _requested_seconds_ago(5)
    receipt = _row(datetime.now(timezone.utc) + timedelta(seconds=60))
    assert (await _probe(receipt, requested=requested))[0] is False


@pytest.mark.asyncio
async def test_a_broker_receipt_keeps_the_execution_rule():
    requested = _requested_seconds_ago(5)
    receipt = _row(datetime.now(timezone.utc) - timedelta(seconds=1), source="broker", credential_generation=7)
    assert (await _probe(receipt, requested=requested))[0] is False


@pytest.mark.asyncio
async def test_a_missing_or_foreign_row_keeps_the_unknown_answer():
    requested = _requested_seconds_ago(5)
    assert (await _probe(None, requested=requested))[0] is None
    foreign = _row(datetime.now(timezone.utc) - timedelta(seconds=1), device_id="someone-else")
    assert (await _probe(foreign, requested=requested))[0] is None


@pytest.mark.asyncio
async def test_a_failed_load_is_reported_and_unknown():
    request = _request(_Store(error=RuntimeError("queue unavailable")))
    online, row, load = await _mesh_presence_probe(request, device_id=DEVICE, now=_requested_seconds_ago(1))
    assert (online, row, load) == (None, None, "failed")


def test_the_reference_is_the_beat_only_when_the_beat_falls_inside_the_wait():
    requested = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
    read_at = datetime(2026, 11, 30, 12, 0, 9, tzinfo=timezone.utc)
    inside = {"received_at": "2026-11-30T12:00:03Z"}
    assert _freshness_reference(inside, requested=requested, read_at=read_at) == datetime(
        2026, 11, 30, 12, 0, 3, tzinfo=timezone.utc)
    before = {"received_at": "2026-11-30T11:59:50Z"}
    assert _freshness_reference(before, requested=requested, read_at=read_at) == requested
    after = {"received_at": "2026-11-30T12:00:20Z"}
    assert _freshness_reference(after, requested=requested, read_at=read_at) == requested
    unparsed = {"received_at": "not a time"}
    assert _freshness_reference(unparsed, requested=requested, read_at=read_at) == requested
