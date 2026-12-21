"""Shared doubles for the 1단계-① PC connection-state tests."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

OWNER = "usr_" + "a" * 32
OTHER = "usr_" + "b" * 32
NODE = "node//state-pc-01"

READY_STATE = {
    "task_present": True,
    "install_dir_present": True,
    "pipe_open": True,
    "interactive_session": True,
    "helper_build": "9f2acb5916c0",
}
MISSING_STATE = {
    "task_present": False,
    "install_dir_present": False,
    "pipe_open": False,
    "interactive_session": True,
    "helper_build": None,
}


class PresenceStore:
    def __init__(self, row=None, *, error=None):
        self.row = row
        self.error = error

    def load(self, *, device_id):
        if self.error is not None:
            raise self.error
        if isinstance(self.row, dict) and self.row.get("device_id") == device_id:
            return dict(self.row)
        return None


class DriveStore:
    def __init__(self, helper_row=None, *, helper_error=None):
        self.helper_row = helper_row
        self.helper_error = helper_error
        self.helper_calls = []

    def load_helper_ready(self, *, device_id, include_versions=False):
        self.helper_calls.append((device_id, include_versions))
        if self.helper_error is not None:
            raise self.helper_error
        if (isinstance(self.helper_row, dict)
                and self.helper_row.get("device_id") == device_id):
            return dict(self.helper_row)
        return None

    async def load_drives(self, *, device_id):
        return None


class PairingStore:
    def __init__(self, links=None, *, links_error=None, list_error=None):
        self.links = list(links or [])
        self.links_error = links_error
        self.list_error = list_error

    async def links_for_owner(self, *, user_id):
        if self.links_error is not None:
            raise self.links_error
        return [
            dict(link) for link in self.links
            if link.get("user_id") == user_id
            and link.get("state") == "active"
            and not link.get("paused") and not link.get("paused_at")
        ]

    async def list_links(self, *, user_id):
        if self.list_error is not None:
            raise self.list_error
        # list_links serves owner-scoped public rows without user_id.
        return [
            {key: value for key, value in link.items() if key != "user_id"}
            for link in self.links if link.get("user_id") == user_id
        ]


class SelectionStore:
    def __init__(self, value=None):
        self.value = value

    def load(self, *, owner_id, workspace_id):
        assert isinstance(owner_id, str) and owner_id
        assert isinstance(workspace_id, str) and workspace_id
        return self.value


def _link(**overrides):
    link = {
        "link_id": "pclink_" + "0" * 32,
        "user_id": OWNER,
        "mesh_node_id": NODE,
        "device_kind": "pc",
        "state": "active",
        "label": "작업 PC",
        "paused": False,
        "paused_at": None,
        "superseded_at": None,
    }
    link.update(overrides)
    return link


def _presence_row(now, *, age=5.0, source="mesh", generation=None, connected=True):
    stamp = now - timedelta(seconds=age)
    return {
        "device_id": NODE,
        "connected": connected,
        "source": source,
        "credential_generation": generation,
        "received_at": stamp.isoformat(),
        "last_connected_at": stamp.isoformat(),
    }


def _helper_row(now, state=None, *, age=5.0):
    return {
        "device_id": NODE,
        "state": dict(READY_STATE if state is None else state),
        "received_at": (now - timedelta(seconds=age)).isoformat(),
    }


def _request(*, pairing=None, presence=None, drive=None, selection=None, mesh=True):
    mesh_source = (
        SimpleNamespace(configured=True, execution_mode="mesh") if mesh else None
    )
    state = SimpleNamespace(
        pc_device_pairing_store=pairing,
        mesh_device_presence_store=presence,
        mesh_device_drive_store=drive,
        claw_pc_device_selection_store=selection,
        oracle_mesh_return_source=mesh_source,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def _owner(_request, uid):
    assert uid
    return SimpleNamespace(session_id="session-1"), "subject-1", "workspace-1"


async def _true():
    return True
