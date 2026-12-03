"""#94: a call that names no `device` goes to the token's default PC.

The token keeps the PC it was issued for. When that PC re-registers under a new
node id (same name, same id6), the old id is no longer an active link, so the
default must follow the owner's current PC for the same id6 - and nothing else:
ambiguity, an offline replacement, a missing replacement or another owner's PC
is refused with the candidates named by name and id6, never guessed.

Every wait here is synchronous over in-memory fakes; no test waits on a clock.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.mcp_device_selection import McpDeviceRefusal
from app.mcp_gateway_dispatch import dispatch_mcp_tool
from app.mcp_gateway_execution import execute_mcp_pc_tool
from _support.account_selection import build_app
from _support.mcp_gateway_account import setup

OLD_DEFAULT = "node//pc-old-a1b2c3"   # the token's bound PC; no longer an active link
NEW_DEFAULT = "node//pc-new-a1b2c3"   # the same PC, re-registered; id6 a1b2c3
SECOND_NEW = "node//pc-second-a1b2c3"  # a second live PC with the same id6
STUDIO = "node//studio-second"        # an ordinary, unrelated PC
NEW_LABEL = "사무실 PC"
STUDIO_LABEL = "작업실 PC"


class Pairing:
    """One owner's active links; a revoked link is not listed (as in the store)."""

    def __init__(self, owner, devices):
        self.owner = owner
        self.devices = list(devices)

    async def links_for_owner(self, *, user_id):
        if user_id != self.owner:
            return []
        return [{"mesh_node_id": device_id, "label": label, "roots": [{"path": "C:/Documents"}]}
                for device_id, label in self.devices]

    async def link_for(self, *, user_id, mesh_node_id):
        if user_id == self.owner and mesh_node_id in dict(self.devices):
            return {"mesh_node_id": mesh_node_id, "roots": [{"path": "C:/Documents"}]}
        return None


class Presence:
    def __init__(self, online_devices):
        self.online_devices = set(online_devices)

    async def load(self, device_id):
        if device_id not in self.online_devices:
            return None
        return {"device_id": device_id, "connected": True, "source": "mesh",
                "credential_generation": None,
                "received_at": (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat()}


class RecordingExecutor:
    def __init__(self):
        self.calls = []

    async def __call__(self, request, principal, name, arguments, *, approval=None):
        self.calls.append({"device_id": principal["device_id"], "name": name})
        return {"status": "completed", "answer": "확인했습니다."}


def _app(store, owner, devices, online=()):
    app = build_app(store.db if hasattr(store, "db") else None)
    app.state.mcp_gateway_store = store
    app.state.pc_device_pairing_store = Pairing(owner, devices)
    app.state.mesh_device_presence_store = Presence(online)
    return app


def _token(store, db, owner, device_id, *, scope=None, scope_json=None):
    token = asyncio.run(store.issue_token(user_id=owner, device_id=device_id, name="시험 AI"))
    if scope is not None:
        asyncio.run(db.prepare(
            "UPDATE padiem_mcp_tokens SET device_scope=?, device_scope_json=? WHERE id=?"
        ).bind(scope, scope_json, token["id"]).run())
    return token["id"]


def _principal(owner, device_id, token_id, *, scope=None, scope_json=None):
    return {"owner_id": owner, "device_id": device_id, "token_id": token_id,
            "name": "시험 AI", "device_scope": scope, "device_scope_json": scope_json}


def _run(app, principal, name, arguments):
    executor = RecordingExecutor()
    app.state.mcp_gateway_executor = executor
    request = SimpleNamespace(app=app)
    outcome = asyncio.run(dispatch_mcp_tool(request, principal, name, arguments))
    return outcome, executor


@pytest.fixture
def owner_db():
    db, owner, _other, store = setup()
    return db, owner, store


# -- the default PC was re-registered: the owner's current PC is the default --

@pytest.mark.parametrize("scope, scope_json", [
    ("all", None),
    ("selected", None),   # the consent's chosen list is filled in below
    (None, None),         # a legacy single-PC token
])
def test_a_default_replaced_by_the_owners_current_pc_goes_to_that_pc(owner_db, scope, scope_json):
    db, owner, store = owner_db
    if scope == "selected":
        scope_json = json.dumps([OLD_DEFAULT])
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (STUDIO, STUDIO_LABEL)],
               online=[NEW_DEFAULT, STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT, scope=scope, scope_json=scope_json)
    principal = _principal(owner, OLD_DEFAULT, token, scope=scope, scope_json=scope_json)
    outcome, executor = _run(app, principal, "pc_list", {"path": "docs"})
    assert outcome["status"] == "completed", outcome
    assert [call["device_id"] for call in executor.calls] == [NEW_DEFAULT]


def test_a_replaced_default_outside_the_selected_scope_is_refused(owner_db):
    db, owner, store = owner_db
    scope_json = json.dumps([STUDIO])  # the consent picked another PC, not this token's default
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (STUDIO, STUDIO_LABEL)],
               online=[NEW_DEFAULT, STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT, scope="selected", scope_json=scope_json)
    principal = _principal(owner, OLD_DEFAULT, token, scope="selected", scope_json=scope_json)
    outcome, executor = _run(app, principal, "pc_list", {"path": "docs"})
    assert outcome["status"] == "denied" and outcome["code"] == "device_not_in_token_scope"
    assert executor.calls == []


def test_a_replaced_default_that_is_offline_is_refused_with_its_name_and_id6(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL)], online=[])
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list", {"path": "docs"})
    assert outcome["status"] == "denied" and outcome["code"] == "device_offline"
    assert NEW_LABEL in outcome["answer"] and "a1b2c3" in outcome["answer"]
    assert NEW_DEFAULT not in outcome["answer"] and OLD_DEFAULT not in outcome["answer"]
    assert executor.calls == []


def test_two_current_pcs_with_the_default_id6_are_ambiguous_and_both_are_named(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (SECOND_NEW, STUDIO_LABEL)],
               online=[NEW_DEFAULT, SECOND_NEW])
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list", {"path": "docs"})
    assert outcome["status"] == "denied" and outcome["code"] == "device_ambiguous"
    assert NEW_LABEL in outcome["answer"] and STUDIO_LABEL in outcome["answer"]
    assert "a1b2c3" in outcome["answer"]
    assert executor.calls == []


def test_a_default_with_no_current_pc_is_refused_and_lists_the_linked_pcs(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(STUDIO, STUDIO_LABEL)], online=[STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list", {"path": "docs"})
    assert outcome["status"] == "denied" and outcome["code"] == "default_device_unavailable"
    assert STUDIO_LABEL in outcome["answer"] and "second" in outcome["answer"]
    assert STUDIO not in outcome["answer"]
    assert executor.calls == []


def test_a_default_never_resolves_to_another_owners_pc(owner_db):
    db, owner, store = owner_db
    other_owner = "usr_" + "c" * 32
    app = _app(store, owner, [], online=[])
    app.state.pc_device_pairing_store = _TwoOwners(owner, other_owner, NEW_DEFAULT)
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list", {"path": "docs"})
    assert NEW_DEFAULT not in [call["device_id"] for call in executor.calls]
    assert outcome["status"] == "denied" and outcome["code"] == "default_device_unavailable"
    assert executor.calls == []


class _TwoOwners(Pairing):
    def __init__(self, owner, other_owner, foreign_device):
        super().__init__(owner, [])
        self.other_owner = other_owner
        self.foreign = foreign_device

    async def links_for_owner(self, *, user_id):
        if user_id == self.other_owner:
            return [{"mesh_node_id": self.foreign, "label": NEW_LABEL, "roots": []}]
        return []


def test_a_job_follow_up_keeps_the_job_own_pc_and_skips_the_default(owner_db):
    # A job id names the PC that started the job (docs: 작업 ID 후속 호출). The
    # default PC is not consulted, so the ownership refusal stays the answer.
    db, owner, store = owner_db
    app = _app(store, owner, [], online=[])
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_read",
                             {"job_id": "dsp_" + "b" * 32})
    assert outcome.get("code") != "default_device_unavailable"
    assert all(call["device_id"] == OLD_DEFAULT for call in executor.calls)


def test_control_an_explicit_device_id6_already_reaches_the_current_pc(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL)], online=[NEW_DEFAULT])
    token = _token(store, db, owner, OLD_DEFAULT, scope="all")
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token, scope="all"), "pc_list",
                             {"path": "docs", "device": "a1b2c3"})
    assert outcome["status"] == "completed", outcome
    assert [call["device_id"] for call in executor.calls] == [NEW_DEFAULT]


def test_pc_devices_marks_the_current_pc_that_replaced_the_default_as_default(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (STUDIO, STUDIO_LABEL)],
               online=[NEW_DEFAULT, STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT)
    request = SimpleNamespace(app=app)
    outcome = asyncio.run(execute_mcp_pc_tool(
        request, _principal(owner, OLD_DEFAULT, token), "pc_devices", {}))
    by_name = {item["name"]: item for item in outcome["devices"]}
    assert by_name[NEW_LABEL]["default"] is True
    assert by_name[STUDIO_LABEL]["default"] is False


# -- the explicit device names the same PC the token was issued for (CTO 2026-12-03) --


@pytest.mark.parametrize("picker", ["id6", "label"])
@pytest.mark.parametrize("scope, scope_json", [(None, None), ("selected", json.dumps([OLD_DEFAULT]))])
def test_an_explicit_device_for_the_replaced_pc_of_a_token_is_allowed(owner_db, picker, scope, scope_json):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (STUDIO, STUDIO_LABEL)],
               online=[NEW_DEFAULT, STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT, scope=scope, scope_json=scope_json)
    principal = _principal(owner, OLD_DEFAULT, token, scope=scope, scope_json=scope_json)
    value = {"id6": "a1b2c3", "label": NEW_LABEL}[picker]
    outcome, executor = _run(app, principal, "pc_list", {"path": "docs", "device": value})
    assert outcome["status"] == "completed", outcome
    assert [call["device_id"] for call in executor.calls] == [NEW_DEFAULT]


def test_an_explicit_other_owner_pc_is_refused_as_not_linked(owner_db):
    db, owner, store = owner_db
    other = "usr_" + "c" * 32
    app = _app(store, owner, [], online=[])
    app.state.pc_device_pairing_store = _TwoOwners(owner, other, NEW_DEFAULT)
    token = _token(store, db, owner, OLD_DEFAULT)
    for value in ("a1b2c3", STUDIO_LABEL):
        outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list",
                                 {"path": "docs", "device": value})
        assert outcome["status"] == "denied" and outcome["code"] == "device_not_linked", value
        assert executor.calls == []


def test_an_explicit_replaced_pc_outside_a_selected_scope_is_refused(owner_db):
    db, owner, store = owner_db
    scope_json = json.dumps([STUDIO])  # the token holds other PCs, not the one it was issued for
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (STUDIO, STUDIO_LABEL)],
               online=[NEW_DEFAULT, STUDIO])
    token = _token(store, db, owner, OLD_DEFAULT, scope="selected", scope_json=scope_json)
    principal = _principal(owner, OLD_DEFAULT, token, scope="selected", scope_json=scope_json)
    outcome, executor = _run(app, principal, "pc_list", {"path": "docs", "device": "a1b2c3"})
    assert outcome["status"] == "denied" and outcome["code"] == "device_not_in_token_scope"
    assert executor.calls == []


def test_an_explicit_id6_matching_two_current_pcs_stays_ambiguous(owner_db):
    db, owner, store = owner_db
    app = _app(store, owner, [(NEW_DEFAULT, NEW_LABEL), (SECOND_NEW, STUDIO_LABEL)],
               online=[NEW_DEFAULT, SECOND_NEW])
    token = _token(store, db, owner, OLD_DEFAULT)
    outcome, executor = _run(app, _principal(owner, OLD_DEFAULT, token), "pc_list",
                             {"path": "docs", "device": "a1b2c3"})
    assert outcome["status"] == "denied" and outcome["code"] == "device_ambiguous"
    assert executor.calls == []
