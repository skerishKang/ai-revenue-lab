"""#9124 - helper 0.4 receives its key from the real issuance and connects with it.

The helper's own code (``claw_connect.helper_device_registration``) claims against the real Chat
route, queue and SQLite file of #9480 (the ``Gate`` of test_9124_helper_door.py); the key it
keeps then connects at the real door (#9520). Only the key file is a stand-in, because it is
Windows ACL and DPAPI. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import ExitStack, closing
from datetime import timedelta
from pathlib import Path
import re
import sys

import httpx
import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
# The helper's package goes last, so it can never shadow a queue or Chat module.
if str(QUEUE.with_name("claw-connect")) not in sys.path:
    sys.path.append(str(QUEUE.with_name("claw-connect")))

from schema import open_queue  # noqa: E402

from app import pc_device_key_wire as wire  # noqa: E402
from app import pc_device_pairing_routes as routes  # noqa: E402
from app.mcp_connector_address import ConnectorAddress  # noqa: E402
from app.pc_device_pairing_store import PAIRING_CODE_TTL_SECONDS  # noqa: E402
from app.mcp_device_selection import device_id6  # noqa: E402
from app.pc_device_pairing_routes import PC_PAIRING_CLAIM_PATH  # noqa: E402
from claw_connect import helper_device_registration as registration  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import CONNECTED, DoorAnswer, HelperDoorClient  # noqa: E402
from test_9124_helper_door import DOOR_HOST, DOOR_PORT, NODE, OWNER, Gate  # noqa: E402


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


@pytest.fixture
def gate(tmp_path):
    with ExitStack() as resources:
        db = resources.enter_context(closing(open_queue(str(tmp_path / "queue.sqlite3"))[0]))
        yield lambda: Gate(tmp_path, db)


def test_the_helper_claims_in_the_issuances_own_words():
    assert registration.CLAIM_PATH == PC_PAIRING_CLAIM_PATH
    assert registration.WRAP_PUBLIC_FIELD == wire.WRAP_PUBLIC_FIELD
    assert registration.KEY_WRAP_CONTEXT == wire.KEY_WRAP_CONTEXT


def _bridge(gate, aloop, *, front):
    def post(path, headers, body):
        async def send():
            base = "https://chat.invalid" if front else f"https://{DOOR_HOST}:{DOOR_PORT}"
            peer = "192.0.2.9" if front else "127.0.0.1"
            extra = {} if front else {"CF-Connecting-IP": "203.0.113.7"}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gate.door, client=(peer, 443)),
                                         base_url=base) as http:
                return await http.post(path, headers={**headers, **extra}, content=body)
        answer = asyncio.run_coroutine_threadsafe(send(), aloop).result(timeout=30)
        return DoorAnswer(answer.status_code, {k.lower(): v for k, v in answer.headers.items()}, answer.content)
    return post


def test_a_helper_claims_its_key_and_the_node_and_connects_with_them(gate):
    async def run():
        aloop = asyncio.get_running_loop()
        system = gate()
        issued = await system.pairing.issue_code(user_id=OWNER, issued_at=system.now)
        front = _bridge(system, aloop, front=True)
        kept = []

        def claim():
            return registration.claim_device_key(
                code=issued["code"], install_token=issued["install_token"], post=front,
                store=lambda path, *, node, seed: kept.append((node, seed)))

        # Before the Mesh has seen the pairing the claim is pending and keeps nothing.
        assert await asyncio.to_thread(claim) == ("pending", None) and kept == []
        await system.pairing.complete_claim_from_observation(
            agent_name=issued["install_tag"], mesh_node_id=NODE, now=system.now)
        assert await asyncio.to_thread(claim) == ("issued", None)
        [(node, seed)] = kept
        assert node == NODE
        # The pairing is spent: a second claim with it is refused and keeps nothing more.
        assert await asyncio.to_thread(claim) == ("refused", None) and len(kept) == 1
        door = HelperDoorClient(key=DeviceKey(node=node, seed=seed), post=_bridge(system, aloop, front=False),
                                clock=lambda: system.now.timestamp(), spread=lambda: 0.0)
        knock = await asyncio.to_thread(door.knock)
        assert (knock.outcome, knock.pc) == (CONNECTED, device_id6(NODE))
        await system.client.aclose()

    _run(run())


@pytest.fixture
def install(gate, monkeypatch):
    system = gate()
    app = system.chat
    app.add_route(routes.PC_PAIRING_INSTALL_EXE_PATH, routes.pc_pairing_install_exe, methods=["POST"])
    app.add_route(routes.PC_PAIRING_INSTALL_FILE_PATH, routes.pc_pairing_install_file, methods=["POST"])
    app.add_route(routes.PC_PAIRING_PATH, routes.pc_pairing_list, methods=["GET"])
    app.state.pc_pairing_install_url = "https://agent.invalid/install"
    release = {"version": "0.3.0-rc1", "sha256": "a" * 64,
               "download_url": "https://downloads.invalid/pc-helper/0.3.0-rc1/padiem-user-helper.exe"}
    app.state.pc_pairing_user_helper_url = release["download_url"]
    app.state.pc_pairing_user_helper_sha256 = release["sha256"]
    # A new PC is given the recorded release, never the bare deployment value.
    system.db.execute(
        "INSERT INTO pc_helper_rollout (singleton, revision, plan_json, updated_at) VALUES (1, 1, ?, 'now')",
        (json.dumps({"stage": "all", "percent": 10, "stable": release, "target": release}),))
    system.db.commit()
    app.state.mcp_connector_address = ConnectorAddress(f"https://{DOOR_HOST}", True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: request.headers.get("x-test-user"))
    monkeypatch.setattr(routes, "_now", lambda: system.now)
    return system


async def _download(system, path=routes.PC_PAIRING_INSTALL_EXE_PATH, *, owner=OWNER, payload=None):
    return await system.post_front(path, json=payload or {}, headers={"x-test-user": owner})


async def _codes(system, owner=OWNER):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=system.door),
                                 base_url="https://chat.invalid") as http:
        response = await http.get(routes.PC_PAIRING_PATH, headers={"x-test-user": owner})
    assert response.status_code == 200
    return response.json()["codes"]


def _handle(response):
    assert response.status_code == 200
    assert response.headers.get("X-Padiem-Helper-Ticket") == "1"
    tag_match = re.search(rb"pd-[0-9a-f]{8}", response.content)
    assert tag_match is not None
    tag = tag_match[0].decode()
    stamp = response.headers["X-PC-Pairing-Expires-At"]
    match = re.search(rb"([0-9a-f]{64})\." + re.escape(stamp.encode()), response.content)
    assert match is not None
    handle = match[1].decode()
    assert handle not in str(response.headers)
    return {"install_tag": tag, "install_handle": handle}


@pytest.mark.parametrize("path", [routes.PC_PAIRING_INSTALL_EXE_PATH, routes.PC_PAIRING_INSTALL_FILE_PATH])
def test_install_ticket_download(install, path):
    async def run():
        state = install.chat.state
        for flag in (None, False):
            if flag is not None:
                state.pc_helper_install_ticket_enabled = flag
            original = await _download(install, path)
            assert original.status_code == 200
            assert "X-Padiem-Helper-Ticket" not in original.headers
            assert b"PADIEMTICKET:" not in original.content
            assert all("helper_direct" not in row for row in await _codes(install))
        state.pc_helper_install_ticket_enabled = True
        response = await _download(install, path)
        proof = _handle(response)
        code_id = response.headers["X-PC-Pairing-Code-Id"]
        codes = await _codes(install)
        assert [c["code_id"] for c in codes if c.get("helper_direct") == "waiting"] == [code_id]
        assert proof["install_handle"] not in str(codes)
        assert await _codes(install, "account-beta") == []
        await install.client.aclose()

    _run(run())


async def _activate(system):
    system.chat.state.pc_helper_install_ticket_enabled = True
    response = await _download(system)
    return response, _handle(response)


async def _observe(system, proof):
    await system.pairing.complete_claim_from_observation(
        agent_name=proof["install_tag"], mesh_node_id=NODE, now=system.now)


def _denied(response):
    assert response.status_code == 404
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "pc_device_key_unavailable"


def test_only_observed_owner_ticket_exchanges_once(install):
    async def run():
        response, proof = await _activate(install)
        pending = await install.post_front(registration.CLAIM_PATH, json=proof)
        assert pending.status_code == 409
        assert pending.json()["error"]["code"] == "pc_device_key_pending"
        await _observe(install, proof)
        _denied(await install.post_front(registration.CLAIM_PATH, json=proof,
                                        headers={"x-test-user": "account-beta"}))
        _denied(await install.post_front(registration.CLAIM_PATH, json={**proof, "install_tag": "pd-notmine"}))
        replies = await asyncio.gather(*(install.post_front(registration.CLAIM_PATH, json=proof)
                                         for _ in range(2)))
        assert sorted(reply.status_code for reply in replies) == [200, 404]
        reply = next(reply for reply in replies if reply.status_code == 200)
        assert "no-store" in reply.headers["cache-control"]
        ticket = reply.json()["ticket"]
        assert reply.json() == {"ok": True, "ticket": ticket, "door_origin": f"https://{DOOR_HOST}"}
        assert set(ticket) == {"code", "install_token", "expires_at"}
        assert ticket["expires_at"] == response.headers["X-PC-Pairing-Expires-At"]
        assert ticket["code"].encode() not in response.content
        assert ticket["install_token"].encode() in response.content
        assert install.db.execute("SELECT sealed FROM queue_helper_install_tickets").fetchone()[0] is None
        _denied(await install.post_front(registration.CLAIM_PATH, json=proof))
        await install.client.aclose()

    _run(run())


@pytest.mark.parametrize("expire", [False, True])
def test_expiry_or_revocation_excludes_the_actual_handoff(install, expire):
    async def run():
        response, proof = await _activate(install)
        await _observe(install, proof)
        if expire:
            install.now += timedelta(seconds=PAIRING_CODE_TTL_SECONDS)
        else:
            await install.pairing.revoke_install_token(
                user_id=OWNER, code_id=response.headers["X-PC-Pairing-Code-Id"], now=install.now)
        _denied(await install.post_front(registration.CLAIM_PATH, json=proof))
        assert (await _codes(install))[0]["helper_direct"] == "failed"
        assert install.count("pc_device_keys") == 0
        await install.client.aclose()

    _run(run())


def test_another_account_cannot_package_a_known_code_or_mix_credentials(install):
    async def run():
        install.chat.state.pc_helper_install_ticket_enabled = True
        issued = await install.pairing.issue_code(user_id=OWNER, issued_at=install.now)
        other = await install.pairing.issue_code(user_id="account-beta", issued_at=install.now)
        proof = {key: issued[key] for key in ("code", "install_token")}
        _denied(await _download(install, owner="account-beta", payload=proof))
        _denied(await _download(install, payload={**proof, "install_token": other["install_token"]}))
        assert install.count("queue_helper_install_tickets") == 0
        response = await _download(install, payload=proof)
        handle = _handle(response)
        assert issued["code"].encode() not in response.content
        assert response.headers["X-PC-Pairing-Code-Id"] == issued["code_id"]
        raw = install.db.execute("SELECT * FROM queue_helper_install_tickets").fetchone()
        for private in (*proof.values(), handle["install_handle"]):
            assert private not in str(tuple(raw))
            assert private not in str(await _codes(install))
        _denied(await _download(install, payload=proof))
        await install.client.aclose()

    _run(run())


@pytest.mark.parametrize("accepted", [True, False])
def test_only_this_keys_accepted_knock_confirms(install, accepted):
    from claw_connect.helper_install_ticket import claim_install_ticket

    async def run():
        loop = asyncio.get_running_loop()
        response, proof = await _activate(install)
        await _observe(install, proof)
        reply = await install.post_front(registration.CLAIM_PATH, json=proof)
        assert reply.status_code == 200
        ticket = reply.json()["ticket"]
        kept = []

        def claim():
            return claim_install_ticket(
                ticket, device_id=proof["install_tag"], now=install.now, enabled=True,
                post=_bridge(install, loop, front=True),
                store=lambda _, **fields: kept.append(DeviceKey(**fields)))

        assert await asyncio.to_thread(claim) == ("issued", None)
        assert await asyncio.to_thread(claim) == ("refused", None)
        key, = kept
        assert key.node == NODE
        assert (await _codes(install))[0]["helper_direct"] == "waiting"
        fake = await install.post_front(registration.CLAIM_PATH, json={**proof, "connected": True})
        assert fake.status_code == 400 and fake.json()["error"]["code"] == "pc_pairing_body_invalid"
        door = HelperDoorClient(key=key, post=_bridge(install, loop, front=False),
                                clock=lambda: install.now.timestamp())
        if not accepted:
            install.door_store._concurrent_per_pc = 0
        knock = await asyncio.to_thread(door.knock)
        assert knock.outcome == (CONNECTED if accepted else "throttled")
        failure = await install.post_front(registration.CLAIM_PATH, json={**proof, "failed": True})
        if accepted:
            _denied(failure)
        else:
            assert failure.status_code == 200 and failure.json() == {"ok": True}
        assert (await _codes(install))[0]["helper_direct"] == ("confirmed" if accepted else "failed")
        install.now += timedelta(seconds=PAIRING_CODE_TTL_SECONDS)
        assert (await _codes(install))[0]["helper_direct"] == ("confirmed" if accepted else "failed")
        assert await _codes(install, "account-beta") == []
        await install.client.aclose()

    _run(run())


@pytest.mark.parametrize("path", [routes.PC_PAIRING_INSTALL_EXE_PATH, routes.PC_PAIRING_INSTALL_FILE_PATH])
@pytest.mark.parametrize("accepted", [True, False])
def test_download_to_first_signed_connection_and_relaunch(install, path, accepted, monkeypatch):
    from claw_connect import helper_install_ticket as activation
    from app.pc_helper_door import install_pc_helper_door

    monkeypatch.setattr(activation, "WEB_URL", "https://chat.invalid/")
    switches = {"MESH_QUEUE_PC_HELPER_DOOR": "on", "PADIEM_PC_HELPER_INSTALL_TICKET_ENABLED": "true"}
    assert install_pc_helper_door(install.chat, switches) is True

    async def run():
        loop = asyncio.get_running_loop()
        response = await _download(install, path)
        proof = _handle(response)
        record = proof["install_handle"] + "." + response.headers["X-PC-Pairing-Expires-At"]
        assert response.content.count(record.encode()) == 1
        if not accepted:
            install.door_store._concurrent_per_pc = 0
        visits, saved, pauses = [], [], []

        def post_factory(host):
            assert host in ("chat.invalid", DOOR_HOST)
            send = _bridge(install, loop, front=host == "chat.invalid")

            def post(route, headers, body):
                answer = send(route, headers, body)
                visits.append((host, answer.status))
                return answer

            return post

        def observation(delay):
            pauses.append(delay)
            asyncio.run_coroutine_threadsafe(_observe(install, proof), loop).result(timeout=30)

        def start():
            return activation.activate_install(
                record.encode(), device_id=proof["install_tag"], now=lambda: install.now,
                post_factory=post_factory, store=lambda _, **fields: saved.append(DeviceKey(**fields)),
                load=lambda _: saved[0], wait=observation)

        assert await asyncio.to_thread(start) == (CONNECTED if accepted else "throttled")
        assert [status for host, status in visits if host == "chat.invalid"] == (
            [409, 200, 201] if accepted else [409, 200, 201, 200])
        assert len(pauses) == 1 and pauses[0] > 0
        assert await asyncio.to_thread(start) == "refused"
        assert visits[-1] == ("chat.invalid", 404)
        assert len(saved) == 1 and saved[0].node == NODE
        assert [status for host, status in visits if host == DOOR_HOST] == ([200] if accepted else [429])
        row, = await _codes(install)
        assert row["code_id"] == response.headers["X-PC-Pairing-Code-Id"]
        assert row["helper_direct"] == ("confirmed" if accepted else "failed")
        await install.client.aclose()

    _run(run())


def test_opened_ticket_cannot_be_registered_by_another_signed_in_account(install):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    async def run():
        _, proof = await _activate(install)
        await _observe(install, proof)
        reply = await install.post_front(registration.CLAIM_PATH, json=proof)
        assert reply.status_code == 200
        ticket = reply.json()["ticket"]
        payload = {key: ticket[key] for key in ("code", "install_token")}
        payload[registration.WRAP_PUBLIC_FIELD] = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        wrong = await install.post_front(registration.CLAIM_PATH, json=payload,
                                        headers={"x-test-user": "account-beta"})
        _denied(wrong)
        assert install.count("pc_device_keys") == 0
        right = await install.post_front(registration.CLAIM_PATH, json=payload, headers={"x-test-user": OWNER})
        assert right.status_code == 201 and right.json()["node"] == NODE
        assert install.count("pc_device_keys") == 1
        await install.client.aclose()

    _run(run())


@pytest.mark.parametrize("path", [routes.PC_PAIRING_INSTALL_EXE_PATH, routes.PC_PAIRING_INSTALL_FILE_PATH])
def test_ticket_download_checks_helper_before_issuing_anything(install, path):
    async def run():
        state = install.chat.state
        state.pc_pairing_user_helper_sha256 = None
        state.pc_helper_install_ticket_enabled = True
        refused = await _download(install, path)
        assert refused.status_code == 503
        assert refused.json()["error"]["code"] == "pc_pairing_unavailable"
        assert await _codes(install) == []
        assert install.count("queue_helper_install_tickets") == 0
        state.pc_helper_install_ticket_enabled = False
        legacy = await _download(install, path)
        assert legacy.status_code == 200 and "X-Padiem-Helper-Ticket" not in legacy.headers
        assert install.count("queue_helper_install_tickets") == 0
        await install.client.aclose()

    _run(run())


def test_previous_key_cannot_confirm_a_new_install_on_the_same_pc(install):
    async def run():
        previous = await install.enrolled()
        admitted, resume = asyncio.Event(), asyncio.Event()

        async def hold_after_authentication():
            admitted.set()
            await resume.wait()

        install.door_store._hold = hold_after_authentication
        in_flight = asyncio.create_task(install.connect(previous))
        await admitted.wait()
        install.now += timedelta(seconds=1)
        response, proof = await _activate(install)
        await _observe(install, proof)
        reply = await install.post_front(registration.CLAIM_PATH, json=proof)
        assert reply.status_code == 200
        ticket = reply.json()["ticket"]
        loop = asyncio.get_running_loop()
        saved = []
        issued = await asyncio.to_thread(
            registration.claim_device_key, code=ticket["code"], install_token=ticket["install_token"],
            post=_bridge(install, loop, front=True), store=lambda _, **fields: saved.append(DeviceKey(**fields)))
        assert issued == ("issued", None)
        # The old key's request passed authentication before rotation. Even a
        # successful reply on exactly the same node must not confirm the new key.
        resume.set()
        old = await in_flight
        assert old.status_code == 200 and old.json()["connected"] is True
        replay = await install.connect(previous)
        assert replay.status_code == 404 and replay.json()["error"]["code"] == "not_found"
        current, earlier = await _codes(install)
        assert current["code_id"] == response.headers["X-PC-Pairing-Code-Id"]
        assert current["helper_direct"] == "waiting" and "helper_direct" not in earlier
        door = HelperDoorClient(key=saved[0], post=_bridge(install, loop, front=False),
                                clock=lambda: install.now.timestamp())
        assert (await asyncio.to_thread(door.knock)).outcome == CONNECTED
        assert (await _codes(install))[0]["helper_direct"] == "confirmed"
        await install.client.aclose()

    _run(run())
