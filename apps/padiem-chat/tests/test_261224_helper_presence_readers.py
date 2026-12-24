"""Every reader of "is this PC connected" follows the one choice between the two records.

The row for a PC on the direct path comes from ``choose_presence``. The screen, the PC choice in
a conversation, the device list tool, the directory panel and the check before a job is sent are
asked about the same row and must answer alike; none of them may bring the PC back online from
old-path evidence.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import mcp_device_selection
from app.claw_local_access_source import CanonicalClawLocalAccessTruthSource, mesh_presence_facts
from app.mesh_presence_rule import MESH_PRESENCE_MAX_AGE_SECONDS, choose_presence, judged_by_helper
from app.pc_connection_state import (
    STATE_OFFLINE, STATE_PREPARING, STATE_READY, resolve_pc_connection_state,
)
from app.pc_device_pairing_routes import _presence_view
from app.pc_job_liveness import PC_OFFLINE, RUNNING_QUIET, liveness_fields
from app.pc_presence_instant import pc_online_now
from app.pc_work_context import _mesh_presence_probe
from kagent.local_agent_pairing import DeviceLifecycle
from _support.pc_connection_state import (
    NODE, OWNER, DriveStore, PairingStore, PresenceStore, _helper_row, _link, _presence_row, _request,
)

pytestmark = pytest.mark.asyncio
LIMIT = MESH_PRESENCE_MAX_AGE_SECONDS


def direct_row(now, *, asked_ago, receipt=None):
    return choose_presence(
        receipt, device_id=NODE, direct=True, now=now,
        asked_at=None if asked_ago is None else now - timedelta(seconds=asked_ago))


class QueuePresence(PresenceStore):
    """The queue-backed store answers asynchronously, as in production."""

    async def load(self, *args, **kwargs):
        return super().load(*args, **kwargs)


class AskedDrive(DriveStore):
    """The old path would answer at once: a reader that asks it is caught."""

    asked = 0

    async def request_helper_refresh(self, *, device_id):
        type(self).asked += 1
        return "fresh"


async def answers(row, now, monkeypatch):
    request = _request(pairing=PairingStore([_link()]), presence=QueuePresence(row),
                       drive=AskedDrive(_helper_row(now)))

    async def targets(_request, _owner):
        return [{"device_id": NODE, "label": "PC", "id6": "abc123"}]

    monkeypatch.setattr(mcp_device_selection, "_owner_targets", targets)
    state = await resolve_pc_connection_state(request, owner_id=OWNER, link=_link(), now=now)
    job = await liveness_fields(
        request, device_id=NODE, now=now,
        dispatch={"claimed": True, "claimed_until": (now + timedelta(seconds=30)).isoformat()})
    return {
        "screen": state.online,
        "maintenance": (await _presence_view(PresenceStore(row), device_id=NODE, now=now))["online"],
        "conversation": (await _mesh_presence_probe(request, device_id=NODE, now=now))[0],
        "device_list": (await mcp_device_selection.owner_devices(request, owner_id=OWNER))[0]["online"],
        "before_sending": await pc_online_now(request.app.state, NODE, now=now),
        "running_job": {RUNNING_QUIET: True, PC_OFFLINE: False}[job["code"]],
    }


@pytest.mark.parametrize("asked_ago,agent_says,expected", [
    (5, None, True), (LIMIT - 5, None, True), (5, False, True),
    (LIMIT + 5, True, False), (None, True, False), (LIMIT + 5, None, False),
])
async def test_all_readers_give_the_helpers_answer(monkeypatch, asked_ago, agent_says, expected):
    now = datetime.now(timezone.utc)
    receipt = None if agent_says is None else {**_presence_row(now), "connected": agent_says}
    AskedDrive.asked = 0
    found = await answers(direct_row(now, asked_ago=asked_ago, receipt=receipt), now, monkeypatch)
    assert set(found.values()) == {expected}, found
    assert AskedDrive.asked == 0


async def test_an_old_pc_keeps_its_receipt_untouched():
    now = datetime.now(timezone.utc)
    for receipt in (None, _presence_row(now), _presence_row(now, age=LIMIT + 1)):
        chosen = choose_presence(receipt, device_id=NODE, direct=False, asked_at=now, now=now)
        assert chosen is receipt and not judged_by_helper(chosen)


async def test_a_clock_step_never_reads_as_the_future():
    now = datetime.now(timezone.utc)
    assert direct_row(now, asked_ago=-30)["connected"] is True


async def test_the_last_contact_is_the_helpers_own_when_it_is_known():
    now = datetime.now(timezone.utc)
    receipt = {**_presence_row(now), "last_connected_at": "2026-12-01T00:00:00Z"}
    assert direct_row(now, asked_ago=None, receipt=receipt)["last_connected_at"] == "2026-12-01T00:00:00Z"
    known = direct_row(now, asked_ago=600, receipt=receipt)["last_connected_at"]
    assert datetime.fromisoformat(known.replace("Z", "+00:00")) == now - timedelta(seconds=600)


@pytest.mark.parametrize("asked_ago,expected", [(5, STATE_READY), (LIMIT + 5, STATE_OFFLINE)])
async def test_a_working_helper_is_ready_without_an_old_path_report(asked_ago, expected):
    now = datetime.now(timezone.utc)
    request = _request(pairing=PairingStore([_link()]), drive=DriveStore(None),
                       presence=PresenceStore(direct_row(now, asked_ago=asked_ago)))
    state = await resolve_pc_connection_state(request, owner_id=OWNER, link=_link(), now=now)
    assert state.state == expected
    # The same PC without a key still waits for that report.
    old = _request(pairing=PairingStore([_link()]), drive=DriveStore(None),
                   presence=PresenceStore(_presence_row(now)))
    assert (await resolve_pc_connection_state(
        old, owner_id=OWNER, link=_link(), now=now)).state == STATE_PREPARING


async def test_an_older_session_does_not_overrule_a_silent_helper():
    now = datetime.now(timezone.utc)
    binding = {"device_id": NODE, "account_ref": OWNER, "workspace_ref": "workspace",
               "binding_ref": "binding", "credential_generation": 1,
               "issued_at": (now - timedelta(hours=1)).isoformat(),
               "credential_expires_at": (now + timedelta(hours=1)).isoformat()}
    session = {"session_id": "session", "binding_ref": "binding", "device_id": NODE,
               "account_ref": OWNER, "workspace_ref": "workspace",
               "issued_at": (now - timedelta(minutes=5)).isoformat(),
               "expires_at": (now + timedelta(minutes=5)).isoformat()}
    facts = {"canonical_state": "paired_offline", "binding": binding, "session": session,
             "heartbeat_last_seen_at": (now - timedelta(seconds=5)).isoformat()}
    judge = CanonicalClawLocalAccessTruthSource._canonical_state
    assert judge(facts, now=now) is DeviceLifecycle.ONLINE
    for asked_ago, expected in ((LIMIT + 5, DeviceLifecycle.PAIRED_OFFLINE), (5, DeviceLifecycle.ONLINE)):
        block = mesh_presence_facts(direct_row(now, asked_ago=asked_ago), binding)
        assert judge({**facts, "mesh_presence": block}, now=now) is expected
