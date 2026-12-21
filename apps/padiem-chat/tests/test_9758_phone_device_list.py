"""#9758 item 4: phone rows in the Chat device directory.

The phone enrollment (#10050) registers the phone in the canonical Broker
device directory. These tests pin the device list API and the client-side
projection for a PC-only account, a phone with a PC, a phone alone, and the
phone switch off. Platform facts come from existing data only: the Android
SAF profile enrichment (#5080) already used by BrokerDeviceDirectorySource.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace

import httpx

from app import connector_txt_read_routes as txt_routes
from app.auth import SESSION_COOKIE, create_session_token
from app.claw_device_directory_routes import CLAW_PC_SELECT_PATH
from app.connector_owner_runtime_mount import compose_owner_enrollment_from_worker
from app.pc_work_context import _broker_devices
from app.worker_config import (
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME as IDENTITY_BINDING,
    LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME as BROKER_BINDING,
)
from _support.claw_device_directory import (
    BASE,
    Binding,
    OWNER,
    WORKSPACE,
    fact,
    get,
    make_app,
)
from _support.claw_local_handoff import module_source


class PhoneBinding(Binding):
    def __init__(self, rows, profiles=()):
        super().__init__(rows)
        self.profiles = list(profiles)
        self.profile_calls = []

    async def android_saf_profiles(self, payload):
        self.profile_calls.append(dict(payload))
        return list(self.profiles)


class DriveStore:
    def __init__(self):
        self.loaded = []
        self.refreshed = []

    async def load_drives(self, *, device_id):
        self.loaded.append(device_id)
        return None

    async def request_drive_refresh(self, *, device_id):
        self.refreshed.append(device_id)
        return False


def phone_profile(device_id):
    return {
        "binding_ref": "bind_" + device_id, "device_id": device_id,
        "platform": "android", "capabilities": ["local.filesystem.read"],
        "read_suffix": ".txt", "folder_count": 2,
    }


def post_select(app, settings, device_id):
    async def perform():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=BASE) as client:
            client.cookies.set(
                SESSION_COOKIE,
                create_session_token(
                    settings, OWNER, canonical_session_id="session_test_a",
                ),
            )
            return await client.post(
                CLAW_PC_SELECT_PATH, headers={"Origin": BASE},
                json={"device_id": device_id},
            )
    return asyncio.run(perform())


def test_pc_only_directory_is_unchanged():
    binding = PhoneBinding([fact("pc-1")])
    app, settings = make_app(binding)
    data = get(app, settings).json()
    assert data["devices"] == [{
        "deviceId": "pc-1", "deviceName": None, "platform": None,
        "state": "OFFLINE", "usable": False, "revoked": False, "expired": False,
    }]
    assert binding.profile_calls == [{
        "account_ref": OWNER, "workspace_ref": WORKSPACE,
    }]


def test_phone_and_pc_rows_show_platform_and_hide_pc_only_actions():
    binding = PhoneBinding(
        [fact("pc-1"), fact("phone-1")],
        profiles=[phone_profile("phone-1")],
    )
    drives = DriveStore()
    app, settings = make_app(binding)
    app.state.mesh_device_drive_store = drives
    data = get(app, settings).json()
    assert data["available"] is True
    rows = {row["deviceId"]: row for row in data["devices"]}
    assert rows["pc-1"] == {
        "deviceId": "pc-1", "deviceName": None, "platform": None,
        "state": "OFFLINE", "usable": False, "revoked": False, "expired": False,
        "drivesStatus": "pending",
    }
    assert rows["phone-1"] == {
        "deviceId": "phone-1", "deviceName": None, "platform": "android",
        "state": "OFFLINE", "usable": False, "revoked": False, "expired": False,
        "capabilities": ["local.filesystem.read"], "readSuffix": ".txt",
        "folderCount": 2,
    }
    assert "executable" not in rows["phone-1"]
    assert "selectable" not in rows["phone-1"]
    assert "drivesStatus" not in rows["phone-1"]
    assert drives.loaded == ["pc-1"]
    app.state.pc_device_pairing_store = SimpleNamespace(links_for_owner=lambda user_id: [{
        "user_id": user_id, "mesh_node_id": "phone-1", "state": "active",
        "device_kind": "phone",
    }])
    refused = post_select(app, settings, "phone-1")
    assert refused.status_code == 409
    assert refused.json()["ok"] is False


def test_linked_phone_row_gets_android_platform_and_no_pc_flags():
    binding = PhoneBinding([])
    app, settings = make_app(binding)
    links = [
        {"mesh_node_id": "phone-1", "label": "내 휴대폰", "device_kind": "phone"},
        {"mesh_node_id": "pc-1", "label": "집 PC", "device_kind": "pc"},
    ]
    app.state.pc_device_pairing_store = SimpleNamespace(
        links_for_owner=lambda user_id: links,
    )
    drives = DriveStore()
    app.state.mesh_device_drive_store = drives
    data = get(app, settings).json()
    rows = {row["deviceId"]: row for row in data["devices"]}
    assert rows["phone-1"]["platform"] == "android"
    assert rows["phone-1"]["executable"] is False
    assert rows["phone-1"]["selectable"] is False
    assert "drivesStatus" not in rows["phone-1"]
    assert rows["pc-1"]["platform"] is None
    assert rows["pc-1"]["executable"] is True
    assert rows["pc-1"]["selectable"] is True
    assert drives.loaded == ["pc-1"]


def test_phone_only_directory_lists_phone_without_pc_target():
    binding = PhoneBinding(
        [fact("phone-1")], profiles=[phone_profile("phone-1")],
    )
    drives = DriveStore()
    app, settings = make_app(binding)
    app.state.mesh_device_drive_store = drives
    data = get(app, settings).json()
    assert [row["deviceId"] for row in data["devices"]] == ["phone-1"]
    assert data["devices"][0]["platform"] == "android"
    assert "drivesStatus" not in data["devices"][0]
    assert drives.loaded == []
    app.state.pc_device_pairing_store = SimpleNamespace(links_for_owner=lambda user_id: [{
        "user_id": user_id, "mesh_node_id": "phone-1", "state": "active",
        "device_kind": "phone",
    }])
    assert post_select(app, settings, "phone-1").status_code == 409
    connected_phone = {
        "deviceId": "phone-1", "state": "CONNECTED", "usable": True,
        "platform": "android",
    }
    assert _broker_devices([connected_phone]) == ([], set())


def test_phone_row_cannot_become_executable_pc_work_target():
    binding = PhoneBinding(
        [fact("phone-1")], profiles=[phone_profile("phone-1")],
    )
    app, settings = make_app(binding)
    assert get(app, settings).json()["devices"][0]["platform"] == "android"
    pc_row = {
        "deviceId": "pc-1", "state": "CONNECTED", "usable": True,
        "platform": None,
    }
    devices, paused = _broker_devices([pc_row])
    assert [device.device_id for device in devices] == ["pc-1"]
    assert paused == set()


class _Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        del session_id
        return {"account_ref": OWNER, "workspace_ref": WORKSPACE}


class _TxtBroker:
    configured = True

    def __init__(self, device_ids, android_ids):
        self._device_ids = list(device_ids)
        self._android_ids = set(android_ids)
        self.profile_calls = []

    async def owner_device_directory(self, *, account_ref, workspace_ref):
        del account_ref, workspace_ref
        return {
            "available": True,
            "devices": [
                {
                    "canonical_state": "paired_offline",
                    "binding": {
                        "binding_ref": "bind_" + device_id,
                        "device_id": device_id,
                        "account_ref": OWNER,
                        "workspace_ref": WORKSPACE,
                        "credential_generation": 1,
                    },
                }
                for device_id in self._device_ids
            ],
        }

    async def android_device_ids(self, *, account_ref, workspace_ref):
        del account_ref, workspace_ref
        return set(self._android_ids)

    async def resolve_device_binding(
        self, *, account_ref, workspace_ref, device_id,
    ):
        del account_ref, workspace_ref
        return {"binding_ref": "bind_" + device_id, "device_id": device_id}

    async def installed_txt_execution_profile(
        self, *, account_ref, workspace_ref, device_id, binding_ref,
    ):
        del account_ref, workspace_ref, binding_ref
        self.profile_calls.append(device_id)
        return r"C:\Python313\python.exe"


def _choose(monkeypatch, broker):
    async def verified(request):
        del request
        return SimpleNamespace(session_id="session-txt"), None

    monkeypatch.setattr(txt_routes, "_verified_owner_request", verified)
    state = SimpleNamespace(
        control_plane_identity_authority=_Identity(),
        connector_txt_read_source=broker,
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    return asyncio.run(txt_routes.choose_verified_txt_device(request))


def test_txt_execution_profile_is_never_queried_for_a_phone(monkeypatch):
    broker = _TxtBroker(["phone-1"], {"phone-1"})
    device, denial = _choose(monkeypatch, broker)
    assert device is None
    assert denial.status_code == 409
    assert json.loads(denial.body)["error"]["code"] == "txt_read_no_usable_device"
    assert broker.profile_calls == []


def test_txt_device_choice_skips_phone_and_keeps_pc(monkeypatch):
    broker = _TxtBroker(["phone-1", "pc-1"], {"phone-1"})
    device, denial = _choose(monkeypatch, broker)
    assert denial is None
    assert device == "pc-1"
    assert broker.profile_calls == ["pc-1"]


class _PrivateIdentity:
    _METHODS = (
        "grant_connector_enrollment_consent", "revoke_connector_enrollment_consent",
        "resolve_connector_enrollment_consent_for_device",
        "bind_connector_enrollment_challenge", "authorize_connector_enrollment_redeem",
    )

    def __getattr__(self, method):
        if method in self._METHODS:
            async def no_network(*args, **kwargs):
                raise AssertionError("private identity RPC is not needed for this test")
            return no_network
        raise AttributeError(method)


class _PrivateBroker:
    _METHODS = (
        "issue_enrollment_challenge", "get_enrollment_binding",
        "verify_enrollment_bootstrap", "redeem_enrollment", "revoke_binding",
    )

    def __getattr__(self, method):
        if method in self._METHODS:
            async def no_network(*args, **kwargs):
                raise AssertionError("private broker RPC is not needed for this test")
            return no_network
        raise AttributeError(method)


def test_phone_switch_off_keeps_ports_without_phone():
    env = {
        "PADIEM_CONNECTOR_OWNER_ENROLLMENT_ENABLED": "enabled",
        "PADIEM_CONNECTOR_GATEWAY_RELEASE_SCOPE":
            "isolated-operator-acceptance-4139",
        IDENTITY_BINDING: _PrivateIdentity(),
        BROKER_BINDING: _PrivateBroker(),
    }
    ports = compose_owner_enrollment_from_worker(env)
    assert ports is not None
    assert ports.phone is None


def _project(directory, selected=None):
    script = (
        "global.window=globalThis;\n"
        + module_source()
        + "\nconst f=window.PadiemClawLocalHandoff.deriveDeviceDirectory;\n"
        + "console.log(JSON.stringify(f("
        + json.dumps(directory, ensure_ascii=False)
        + "," + json.dumps(selected) + ")));"
    )
    with tempfile.TemporaryDirectory() as work_dir:
        script_path = Path(work_dir) / "projection.cjs"
        script_path.write_text(script, encoding="utf-8")
        result = subprocess.run(
            ["node", str(script_path)], capture_output=True, text=True,
            encoding="utf-8", check=True,
        )
    return json.loads(result.stdout)


def test_projection_never_makes_a_phone_a_pc_target_and_keeps_pc_unchanged():
    base = {
        "available": True, "ownerScoped": True,
    }
    phone = {
        "deviceId": "phone-1", "deviceName": "내 휴대폰",
        "platform": "android", "state": "CONNECTED", "usable": True,
        "executable": True, "selectable": True,
    }
    pc = {
        "deviceId": "pc-1", "deviceName": "집 PC",
        "platform": "Windows", "state": "CONNECTED", "usable": True,
        "executable": True, "selectable": True,
    }
    phone_only = _project({**base, "devices": [phone]}, "phone-1")
    assert phone_only["devices"][0]["executable"] is False
    assert phone_only["devices"][0]["selectable"] is False
    assert phone_only["canTarget"] is False

    mixed = _project({**base, "devices": [phone, pc]}, "pc-1")
    assert mixed["canTarget"] is True
    assert mixed["devices"][0]["platform"] == "android"
    assert mixed["devices"][1]["executable"] is True
    assert mixed["devices"][1]["selectable"] is True
