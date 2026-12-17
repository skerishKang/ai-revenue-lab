"""#9986 — the owner's active PC links are re-read before a read intent is queued.

These cases used to close test_oracle_mesh_read_return.py; they live in their own
test file so both files stay under the #9347 test file size guard, with the same
assertions and the shared scaffold imported from a non-test module.
"""
from __future__ import annotations

from _support.oracle_mesh_read_return_state import (
    DEVICE, History, Identity, NODE, OWNER, Request, _mapping, call, consent,
    intent_body, setup_auth, state,
)
from _support.pc_owner_crosscheck import verified_4139_owner  # noqa: F401 (autouse fixture)
from app import oracle_mesh_read_return_routes as routes


class _MutableOwnerLinks:
    def __init__(self, devices, *, fail=False):
        self.devices = list(devices)
        self.fail = fail

    async def list_helper_update_preferences(self, *, user_id):
        if self.fail:
            raise OSError("synthetic link store failure")
        if user_id != OWNER:
            return []
        return [{"link_id": "link-" + d, "mesh_node_id": d} for d in self.devices]


def test_read_intent_foreign_pc_link_is_not_queued(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    links = _MutableOwnerLinks([DEVICE, NODE])
    st = state(
        mesh=_mapping(device="device-2", node="node-2"),
        history=history,
        identity=Identity(consent(device="device-2")),
        links=links,
    )
    status, result, _ = call(
        routes.oracle_mesh_read_request,
        Request(intent_body(device_id="device-2"), st),
    )
    assert status == 409
    assert result["error"]["code"] == "pc_connection_required"
    assert history.rows == {}


def test_read_intent_link_paused_after_strict_scope_is_not_queued(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    links = _MutableOwnerLinks([DEVICE, NODE])

    class _BreakingIdentity(Identity):
        def __init__(self):
            super().__init__(consent())
            self.scope_reads = 0

        async def resolve_connector_owner_scope(self, *, session_id):
            value = await super().resolve_connector_owner_scope(session_id=session_id)
            self.scope_reads += 1
            if self.scope_reads >= 2:
                links.devices = []
            return value

    st = state(history=history, identity=_BreakingIdentity(), links=links)
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st),
    )
    assert status == 409
    assert result["error"]["code"] == "pc_connection_required"
    assert history.rows == {}


def test_read_intent_link_store_failure_is_503_not_missing_link(monkeypatch):
    setup_auth(monkeypatch)
    history = History()
    st = state(
        history=history,
        links=_MutableOwnerLinks([DEVICE, NODE], fail=True),
    )
    status, result, _ = call(
        routes.oracle_mesh_read_request, Request(intent_body(), st),
    )
    assert status == 503
    assert result["error"]["code"] == "oracle_mesh_device_directory_unavailable"
    assert history.rows == {}
