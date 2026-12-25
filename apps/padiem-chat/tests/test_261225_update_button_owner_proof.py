"""The update buttons reach a PC that only its owner's link names.

The target check admits such a PC only when the caller hands on the owner it has already proved. The
buttons did not, so a member whose PC is not in the deployment's own ownership list was refused before any
command was made. Here the target check, the grant and the directory lookup are the real ones.
"""
import asyncio
from types import SimpleNamespace

import pytest

from app import pc_file_exchange_routes as files
from app import pc_helper_update_routes as routes
from app.chat_pc_drive import _check_mesh_grant
from app.oracle_mesh_read_return_routes import EXECUTION_MODE_MESH
from app.pc_file_exchange_routes import _dispatch_target as REAL_TARGET_CHECK
from _support.update_routes_fixture import DEVICE, LINK, body, setup  # noqa: F401


class Source:
    """The deployment's Mesh source: configured, and its ownership list names nobody here."""

    configured = True
    execution_mode = EXECUTION_MODE_MESH

    def command_target(self, *, account_ref, device_id=None):
        return None

    def command_target_matches(self, *, account_ref, device_id=None):
        return []


class Identity:
    async def resolve_connector_owner_scope(self, *, session_id):
        return {"account_ref": "account", "workspace_ref": "workspace"}


@pytest.fixture
def linked(setup, monkeypatch):  # noqa: F811
    """The fixture's PC, known to the server through the active links of the accounts in ``owners`` only."""
    req, store, sent = setup

    def link_of(user):
        return LINK if user == "alice" else LINK + "-" + user

    async def links_for_owner(*, user_id):
        return [{"link_id": link_of(user_id), "mesh_node_id": DEVICE, "user_id": user_id, "state": "active",
                 "roots": ["C:/"]}] if user_id in store.owners else []

    async def preferences(*, user_id):
        return [{**store.row, "link_id": link_of(user_id)}] if user_id in store.owners else []

    async def owner(request):
        return SimpleNamespace(session_id="session-" + request.user, tenant_id="tenant"), request.user, "workspace"

    store.links_for_owner, store.list_helper_update_preferences = links_for_owner, preferences
    req.app.state.oracle_mesh_return_source = Source()
    req.app.state.control_plane_identity_authority = Identity()
    monkeypatch.setattr(files, "_owner", owner)
    monkeypatch.setattr(files, "_dispatch_target", REAL_TARGET_CHECK)
    return req, store, sent


def press(req, user, payload):
    req.user, req.payload = user, payload
    req.path_params = {"link_id": LINK if user == "alice" else LINK + "-" + user}
    return asyncio.run(routes.change_update(req))


@pytest.mark.parametrize("payload", [{"action": "update"}, {"action": "auto", "enabled": False}])
def test_a_pc_only_its_owners_link_names_is_reached(linked, payload):
    req, _, sent = linked
    session = SimpleNamespace(session_id="session-alice", tenant_id="tenant")
    # Why it was refused: without the owner handed on, the grant looks only at the deployment's own list.
    assert asyncio.run(_check_mesh_grant(req, session, device_id=DEVICE)) is False
    answer = press(req, "alice", payload)
    assert answer.status_code == 200 and body(answer) == {"ok": True, "state": "applied"}, answer.body
    assert [call["files_target"]["node_ref"] for call in sent] == [DEVICE]


def test_every_account_linked_to_a_shared_pc_reaches_it_and_nobody_else_does(linked):
    req, store, sent = linked
    store.owners = ["alice", "bob"]
    for user in ("alice", "bob"):
        answer = press(req, user, {"action": "update"})
        assert answer.status_code == 200 and body(answer) == {"ok": True, "state": "applied"}
    assert [call["trusted_owner"][1] for call in sent] == ["alice", "bob"]
    # Each account reads only the result of its own command.
    assert req.app.state.history_store.readers == ["alice", "bob"]
    assert press(req, "carol", {"action": "update"}).status_code == 404
    store.owners = ["bob"]  # alice's link is gone
    assert press(req, "alice", {"action": "update"}).status_code == 404
    assert len(sent) == 2
