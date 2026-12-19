"""#9124: an already-linked PC receives its own key through a one-use direct ticket.

The queue store, its store door and the Chat-side proxy are the real ones on a real SQLite
file. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from pathlib import Path
import sys

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from starlette.applications import Starlette
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).parent))

from schema import open_queue  # noqa: E402
from test_9124_helper_door import NODE, OTHER, OWNER, SECOND_NODE, Gate  # noqa: E402


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


@pytest.fixture
def make_gate(tmp_path):
    path = str(tmp_path / "queue.sqlite3")
    with ExitStack() as resources:
        db = resources.enter_context(closing(open_queue(path)[0]))
        yield lambda **flags: Gate(tmp_path, db, **flags)


async def _linked(gate, *, owner=OWNER, node=NODE, managed=True):
    """One active link made the way the old install made it, plus its helper device id."""
    issued = await gate.pairing.issue_code(user_id=owner, issued_at=gate.now)
    await gate.pairing.complete_claim_from_observation(
        agent_name=issued["install_tag"], mesh_node_id=node, now=gate.now)
    row = gate.db.execute(
        "SELECT link_id FROM pc_device_links WHERE user_id=? AND mesh_node_id=?",
        (owner, node)).fetchone()
    if managed:
        await gate.pairing.set_managed(link_id=row[0], by_user_id=owner, managed=True,
                                       now=gate.now)
    return row[0], issued["install_tag"]


def _registration():
    wrap = X25519PrivateKey.generate()
    return wrap, {"wrap_public": wrap.public_key().public_bytes_raw().hex(),
                  "source_sha256": "b" * 64}


def test_an_active_link_receives_its_key_from_the_direct_ticket(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        sealed = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        assert set(sealed) == {"handle", "expires_at", "link_id"}
        wrap, registration = _registration()
        issued = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=device_id, registration=registration,
            now=gate.now)
        assert issued["outcome"] == "issued" and issued["node"] == NODE
        assert set(issued["device_key"]) == {"version", "ephemeral_public", "nonce", "ciphertext"}
        keys = gate.db.execute("SELECT link_id FROM pc_device_keys WHERE link_id=?",
                               (link_id,)).fetchall()
        assert len(keys) == 1
        assert wrap is not None
    _run(run())


def test_the_switch_off_refuses_every_ticket(make_gate):
    async def run():
        gate = make_gate(direct_migration=False)
        link_id, device_id = await _linked(gate)
        sealed = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        assert sealed is None
        wrap, registration = _registration()
        refused = await gate.pairing.claim_direct_migration(
            handle="c" * 64, device_id=device_id, registration=registration, now=gate.now)
        assert refused == {"outcome": "unknown"}
        assert wrap is not None
    _run(run())


def test_another_pcs_device_id_opens_nothing(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        _other_link, other_device_id = await _linked(gate, node=SECOND_NODE)
        assert await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=other_device_id, now=gate.now) is None
        sealed = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        wrap, registration = _registration()
        refused = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=other_device_id, registration=registration,
            now=gate.now)
        assert refused == {"outcome": "unknown"}
        assert wrap is not None
    _run(run())


def test_a_link_without_the_managed_mark_or_of_another_account_is_refused(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate, managed=False)
        assert await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now) is None
        managed_id, managed_device = await _linked(gate)
        assert await gate.pairing.seal_direct_migration_ticket(
            user_id=OTHER, link_id=managed_id, device_id=managed_device, now=gate.now) is None
    _run(run())


def test_an_expired_or_spent_ticket_is_refused(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        expired = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        later = gate.now + __import__("datetime").timedelta(minutes=11)
        wrap, registration = _registration()
        refused = await gate.pairing.claim_direct_migration(
            handle=expired["handle"], device_id=device_id, registration=registration, now=later)
        assert refused == {"outcome": "unknown"}
        sealed = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        first = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=device_id, registration=registration, now=gate.now)
        assert first["outcome"] == "issued"
        again = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=device_id, registration=registration, now=gate.now)
        assert again == {"outcome": "unknown"}
        assert wrap is not None
    _run(run())


def _chat(gate):
    from app import pc_device_pairing_routes as routes

    chat = Starlette(routes=[
        Route(routes.PC_DIRECT_MIGRATION_PATH, routes.pc_direct_migration, methods=["POST"]),
        Route(routes.PC_PAIRING_CLAIM_PATH, routes.pc_pairing_claim, methods=["POST"]),
    ])
    chat.state.pc_device_keys_enabled = True
    chat.state.pc_device_pairing_store = gate.pairing
    return chat, routes


def test_the_owner_route_answers_only_with_a_session_and_a_linked_device_id(make_gate):
    async def run():
        from unittest import mock
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        chat, routes = _chat(gate)
        url = routes.PC_DIRECT_MIGRATION_PATH.replace("{link_id}", link_id)
        transport = httpx.ASGITransport(app=chat)
        async with httpx.AsyncClient(transport=transport, base_url="https://chat.invalid") as client:
            with mock.patch.object(routes, "current_user_id", return_value=None):
                anonymous = await client.post(url, json={"device_id": device_id})
            assert anonymous.status_code == 401
            with mock.patch.object(routes, "current_user_id", return_value=OWNER):
                wrong = await client.post(url, json={"device_id": "pd-00000000"})
                assert wrong.status_code == 404
                assert wrong.json()["ok"] is False
                assert wrong.json()["error"]["code"] == "pc_device_key_unavailable"
                sealed = await client.post(url, json={"device_id": device_id})
                assert sealed.status_code == 200, sealed.text
                handle = sealed.json()["activation"].split(".")[0]
                wrap = X25519PrivateKey.generate()
                claimed = await client.post(routes.PC_PAIRING_CLAIM_PATH, json={
                    "direct_handle": handle, "install_tag": device_id,
                    "device_key_wrap_public": wrap.public_key().public_bytes_raw().hex(),
                })
                assert claimed.status_code == 201, claimed.text
                assert claimed.json()["node"] == NODE
                again = await client.post(routes.PC_PAIRING_CLAIM_PATH, json={
                    "direct_handle": handle, "install_tag": device_id,
                    "device_key_wrap_public": wrap.public_key().public_bytes_raw().hex(),
                })
                assert again.status_code == 404
    _run(run())


def test_a_link_paused_after_sealing_takes_no_key(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        sealed = await gate.pairing.seal_direct_migration_ticket(
            user_id=OWNER, link_id=link_id, device_id=device_id, now=gate.now)
        gate.db.execute("UPDATE pc_device_links SET paused_at=? WHERE link_id=?",
                        ("2026-12-06T02:00:00.000Z", link_id))
        gate.db.commit()
        wrap, registration = _registration()
        refused = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=device_id, registration=registration,
            now=gate.now)
        assert refused == {"outcome": "unknown"}
        assert wrap is not None
    _run(run())


def test_the_old_update_path_hands_the_pc_only_its_own_ticket(make_gate):
    async def run():
        gate = make_gate(direct_migration=True)
        link_id, device_id = await _linked(gate)
        _unlinked_link, other_device_id = await _linked(gate, node=SECOND_NODE)
        assert await gate.pairing.seal_direct_migration_ticket_for_device(
            device_id=other_device_id + "0", now=gate.now) is None
        sealed = await gate.pairing.seal_direct_migration_ticket_for_device(
            device_id=device_id, now=gate.now)
        assert set(sealed) == {"handle", "expires_at", "link_id"}
        assert sealed["link_id"] == link_id
        wrap, registration = _registration()
        issued = await gate.pairing.claim_direct_migration(
            handle=sealed["handle"], device_id=device_id, registration=registration,
            now=gate.now)
        assert issued["outcome"] == "issued" and issued["node"] == NODE
        assert await gate.pairing.seal_direct_migration_ticket_for_device(
            device_id=device_id, now=gate.now) is None
        assert wrap is not None
    _run(run())


def test_the_old_update_path_issues_nothing_while_the_switch_is_off_or_the_link_unmanaged(make_gate):
    async def run():
        off = make_gate(direct_migration=False)
        _link, device_id = await _linked(off)
        assert await off.pairing.seal_direct_migration_ticket_for_device(
            device_id=device_id, now=off.now) is None
        gate = make_gate(direct_migration=True)
        _plain, plain_device = await _linked(gate, node=SECOND_NODE, managed=False)
        assert await gate.pairing.seal_direct_migration_ticket_for_device(
            device_id=plain_device, now=gate.now) is None
    _run(run())
