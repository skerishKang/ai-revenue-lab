"""#9422: the supervisor's epoch marker must not track periodic heartbeat ticks."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from kagent.local_agent_mesh_failover import (
    MeshFailoverDecision,
    MeshFailoverSupervisor,
)


class Controller:
    fault_streak = 0
    restore_streak = 0


class Presence:
    def is_connected(self, device_id):
        return False


def decision(epoch, *, changed=False):
    return MeshFailoverDecision(
        active_target="oracle", route_target="oracle", epoch=epoch,
        changed=changed, events=(), reason="test",
    )


def test_epoch_changed_at_updates_only_when_epoch_changes():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "state.json"
        timestamps = iter((1000.0, 1001.0, 1002.0))
        supervisor = MeshFailoverSupervisor(
            controller=Controller(), heartbeat_path=str(Path(folder) / "hb"),
            presence=Presence(), device_id="test",
            state_path=str(path), local_target="oracle",
            now=lambda: next(timestamps),
        )

        def write(value):
            supervisor._persist(
                value, com2_restored=False, com2_device_connected=False,
                heartbeat_age=None,
            )
            return json.loads(path.read_text(encoding="utf-8"))

        # Existing installations cannot be given a fictional old switch time.
        first = write(decision(33))
        assert first["epoch_changed_at"] is None
        second = write(decision(34, changed=True))
        assert second["epoch_changed_at"] == 1001.0
        third = write(decision(34))
        assert third["epoch_changed_at"] == 1001.0
        assert third["ts"] == 1002.0
