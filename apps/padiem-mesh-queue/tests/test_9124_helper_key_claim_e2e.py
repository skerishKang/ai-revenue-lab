"""#9124 - helper 0.4 receives its key from the real issuance and connects with it.

The helper's own code (``claw_connect.helper_device_registration``) claims against the real Chat
route, queue and SQLite file of #9480 (the ``Gate`` of test_9124_helper_door.py); the key it
keeps then connects at the real door (#9520). Only the key file is a stand-in, because it is
Windows ACL and DPAPI. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from pathlib import Path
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
