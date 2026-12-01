"""The Chat host asks no PC anything on its own: no update round, a drive list only on a look.

Every test ends after one await or one call; nothing waits on a clock.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from _support.claw_device_directory import Binding, fact, get, make_app
from app import pc_helper_maintenance_host as host
from app.lifespan_hooks import LifespanHooks
from app.pc_probe_switch import PC_PROBE_SWITCH, pc_probe_enabled

AUTO = "PADIEM_PC_HELPER_AUTO_UPDATE_ENABLED"
DISK = {"path": "C:/", "name": "Windows", "kind": "fixed",
        "free_bytes": 128 * 1024**3, "total_bytes": 256 * 1024**3}


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "on", " on "])
def test_only_an_explicit_yes_brings_the_probing_rounds_back(value):
    assert pc_probe_enabled({PC_PROBE_SWITCH: value}) is True


@pytest.mark.parametrize("env", [{}, {PC_PROBE_SWITCH: ""}, {PC_PROBE_SWITCH: "0"},
                                 {PC_PROBE_SWITCH: "off"}, None])
def test_absence_and_anything_else_is_the_new_behaviour(env):
    assert pc_probe_enabled(env) is False


@pytest.mark.parametrize("env,wanted", [
    ({}, False),
    ({AUTO: "1"}, False),                      # the update switch alone no longer starts the round
    ({PC_PROBE_SWITCH: "on"}, False),          # the probe switch alone has nothing to update with
    ({AUTO: "1", PC_PROBE_SWITCH: "on"}, True),
])
def test_the_update_round_needs_both_switches(env, wanted):
    assert host.maintenance_timer_wanted(env) is wanted


def test_with_the_probe_off_the_update_round_is_not_installed_and_says_so(caplog):
    hooks = LifespanHooks()
    app = SimpleNamespace(router=SimpleNamespace(lifespan_context=hooks))
    with caplog.at_level(logging.WARNING):
        host.install_maintenance_timer(app, env={AUTO: "1"}, db=None, process_lock=None)
    assert hooks.on_startup == hooks.on_shutdown == []
    assert "pc_maintenance_timer skipped=pc_probe_off" in caplog.text


def test_with_the_switch_on_the_update_round_is_installed_as_before():
    hooks = LifespanHooks()
    app = SimpleNamespace(router=SimpleNamespace(lifespan_context=hooks))
    host.install_maintenance_timer(app, env={AUTO: "1", PC_PROBE_SWITCH: "on"},
                                   db=object(), process_lock=object())
    assert len(hooks.on_startup) == 1 and len(hooks.on_shutdown) == 1


class Drives:
    """A drive store that records who asked for a refresh."""

    def __init__(self, snapshots, *, fail=False):
        self.snapshots, self.asked, self.fail = snapshots, [], fail

    async def load_drives(self, *, device_id):
        return self.snapshots.get(device_id)

    async def request_drive_refresh(self, *, device_id):
        self.asked.append(device_id)
        if self.fail:
            raise RuntimeError("synthetic queue failure")
        return True


def connected(device):
    now = datetime.now(timezone.utc)
    row = fact(device)
    row["session"] = {
        "session_id": "sess_" + device, "binding_ref": "bind_" + device, "device_id": device,
        "account_ref": row["binding"]["account_ref"], "workspace_ref": row["binding"]["workspace_ref"],
        "credential_generation": 1, "issued_at": (now - timedelta(minutes=5)).isoformat(),
        "expires_at": (now + timedelta(minutes=35)).isoformat(),
    }
    row["heartbeat_last_seen_at"] = (now - timedelta(seconds=2)).isoformat()
    return row


def snapshot(device, age_seconds):
    stamp = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
    return {"device_id": device, "drives": [DISK], "received_at": stamp}


def listing(rows, store):
    app, settings = make_app(Binding(rows))
    app.state.mesh_device_drive_store = store
    return get(app, settings)


def test_looking_at_a_connected_pc_without_a_list_asks_for_one():
    store = Drives({})
    response = listing([connected("office")], store)
    assert response.status_code == 200
    assert store.asked == ["office"]
    assert response.json()["devices"][0]["drivesStatus"] == "pending"


def test_a_list_under_ten_minutes_old_is_reused_and_nobody_is_asked():
    store = Drives({"office": snapshot("office", 599)})
    response = listing([connected("office")], store)
    assert store.asked == []
    assert response.json()["devices"][0]["drivesStatus"] == "ready"


def test_a_list_over_ten_minutes_old_is_shown_and_asked_for_again():
    store = Drives({"office": snapshot("office", 601)})
    response = listing([connected("office")], store)
    assert store.asked == ["office"]
    assert response.json()["devices"][0]["drivesStatus"] == "ready"


def test_a_pc_that_is_not_connected_is_never_asked_for():
    store = Drives({})
    response = listing([fact("office")], store)  # paired, not connected
    assert response.status_code == 200
    assert store.asked == []


def test_a_failing_request_never_hides_the_device():
    store = Drives({}, fail=True)
    response = listing([connected("office")], store)
    assert response.status_code == 200
    assert [row["deviceId"] for row in response.json()["devices"]] == ["office"]
    assert store.asked == ["office"]
