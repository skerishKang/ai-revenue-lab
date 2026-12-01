"""PR-B: the first member link, from a typed claim to its first tagged beat.

A typed claim leaves a pending link. Beats before the install tag find no active
link and never run the ensure. The first beat that carries the tag activates the
link, and the same beat's directory answer is that active link, so the owner's
connector context is ensured once. Repeats inside the window do not ensure again.

Real sqlite with migration 072, the real store and the real presence receipt path.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).parent))

import _support.pc_device_pairing as pairing              # noqa: E402
from _support import pc_read_dispatch as lane             # noqa: E402

from app import oracle_mesh_presence as presence          # noqa: E402
from app import pairing_owner_connector_context as ctx    # noqa: E402
from app.identity_call_cache import CachedIdentityAuthority  # noqa: E402
from app.mesh_device_presence_store import D1MeshDevicePresenceStore  # noqa: E402
from app.pairing_context_minute import context_minute      # noqa: E402
from app.pc_device_pairing_store import derive_install_tag  # noqa: E402

NODE = "node/meshdomain/member-pc-01"


class RecordingAuthority:
    def __init__(self):
        self.calls = []

    async def ensure_connector_context_for_product_user(self, *, product_user_id):
        self.calls.append(product_user_id)


async def _drain():
    while ctx._BACKGROUND:
        await asyncio.sleep(0)


def _request(state):
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _link_states(store):
    rows = store.db.conn.execute(
        "SELECT state FROM pc_device_links WHERE user_id=?", (lane.OWNER,)).fetchall()
    return [row[0] for row in rows]


async def _first_member_flow(monkeypatch):
    state = lane._state(monkeypatch)
    store = pairing.store()
    issued = await store.issue_code(user_id=lane.OWNER, issued_at=pairing._now())
    tag = derive_install_tag(issued["code"])
    state.pc_device_pairing_store = store
    state.mesh_device_presence_store = D1MeshDevicePresenceStore(
        pairing.RealSQLiteD1(store.db.conn))
    inner = RecordingAuthority()
    state.control_plane_identity_authority = CachedIdentityAuthority(inner)
    request = _request(state)
    source = state.oracle_mesh_return_source

    # The typed claim: the code is spent and a pending link waits for the tag.
    await store.redeem_code(
        code=issued["code"], mesh_node_id=NODE, label=None,
        now=pairing._now(), verified=False,
    )
    assert _link_states(store) == ["pending_verification"]

    # Waiting: a beat before the tag finds no active link, so nothing is ensured.
    await presence._record_mesh_presence(
        request, source, [{"device_id": NODE, "connected": True, "agent_name": None}])
    await _drain()
    assert inner.calls == []
    assert context_minute(request.app).snapshot()["no_link"] == 1

    # The first tagged beat activates the link; the same beat's directory answer
    # is that active link, so the owner is ensured once.
    await presence._record_mesh_presence(
        request, source,
        [{"device_id": NODE, "connected": True, "agent_name": f"PADIEM {tag}"}])
    await _drain()
    assert _link_states(store) == ["active"]
    assert inner.calls == [lane.OWNER]
    counts = context_minute(request.app).snapshot()
    assert counts["scheduled"] == 1 and counts["ensured"] == 1

    # The paired PC repeats its tag on every beat; the window holds the repeats.
    await presence._record_mesh_presence(
        request, source,
        [{"device_id": NODE, "connected": True, "agent_name": f"PADIEM {tag}"}])
    await _drain()
    assert inner.calls == [lane.OWNER]
    assert context_minute(request.app).snapshot()["throttled"] == 1


def test_the_first_tagged_beat_after_a_typed_claim_ensures_the_owner_once(monkeypatch):
    asyncio.run(_first_member_flow(monkeypatch))
