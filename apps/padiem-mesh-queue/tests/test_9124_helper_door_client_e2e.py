"""#9124 step 7 - helper 0.4's own connect client against the real door (#9520).

The client code is the helper's (apps/claw-connect/claw_connect/helper_door_client.py). The
door is the real one: the Chat route, the direct-door middleware, the queue RPC and a real
SQLite file, with the key enrolled through the real #9480 claim (the ``Gate`` of
test_9124_helper_door.py). The only stand-in is the wire: the helper's ``post`` is carried
in process, and the ``Date`` header uvicorn puts on every answer is added from the door's
clock. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from datetime import timedelta
import email.utils
import hashlib
import logging
from pathlib import Path
import secrets
import sys
import threading

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

QUEUE = Path(__file__).resolve().parents[1]
for _path in (QUEUE, QUEUE.with_name("padiem-chat")):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))
# The helper's package goes last, so it can never shadow a queue or Chat module.
if str(QUEUE.with_name("claw-connect")) not in sys.path:
    sys.path.append(str(QUEUE.with_name("claw-connect")))

import pc_device_key_store  # noqa: E402
import pc_helper_door_store  # noqa: E402
from schema import open_queue  # noqa: E402

from app import pc_device_key_wire as wire  # noqa: E402
from app.mcp_device_selection import device_id6  # noqa: E402
from claw_connect import helper_door_client as helper  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import (  # noqa: E402
    CONNECTED, REFUSED, THROTTLED, UNREACHABLE, DoorAnswer, HelperDoorClient,
)
from test_9124_helper_door import (  # noqa: E402
    AUDIT_PREFIX, DOOR_HOST, DOOR_PORT, NODE, SECOND_NODE, Gate, _audit_lines,
)

HELPER_LOG = "claw_connect.helper_door_client"


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


@pytest.fixture
def door_gate(tmp_path):
    with ExitStack() as resources:
        db = resources.enter_context(closing(open_queue(str(tmp_path / "queue.sqlite3"))[0]))
        yield lambda **flags: Gate(tmp_path, db, **flags)


def _dated(app, gate):
    """The ``Date`` header uvicorn adds to every answer, read from the door's clock."""
    async def dated(scope, receive, send):
        async def sending(message):
            if message["type"] == "http.response.start":
                stamp = email.utils.formatdate(gate.now.timestamp(), usegmt=True).encode("ascii")
                message = {**message, "headers": [*message.get("headers", []), (b"date", stamp)]}
            await send(message)
        await app(scope, receive, sending)
    return dated


class Wire:
    """The helper's ``post``: one HTTPS request to the direct door, carried in process."""

    def __init__(self, gate, loop, *, dated=True, forwarded="203.0.113.7"):
        self.gate, self.loop, self.forwarded = gate, loop, forwarded
        self.app = _dated(gate.door, gate) if dated else gate.door
        self.sent: list[tuple[dict, bytes]] = []
        self.lose_answers = 0

    async def send(self, path, headers, body):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, client=("127.0.0.1", 443)),
            base_url=f"https://{DOOR_HOST}:{DOOR_PORT}",
        ) as http:
            return await http.post(path, headers={**headers, "CF-Connecting-IP": self.forwarded},
                                   content=body)

    def __call__(self, path, headers, body):
        self.sent.append((dict(headers), body))
        response = asyncio.run_coroutine_threadsafe(
            self.send(path, headers, body), self.loop).result(timeout=30)
        if self.lose_answers:
            self.lose_answers -= 1
            raise ConnectionResetError("the answer was lost on the way back")
        return DoorAnswer(response.status_code,
                          {name.lower(): value for name, value in response.headers.items()},
                          response.content)


def _device(private, node=NODE):
    return DeviceKey(node=node, seed=private.private_bytes_raw())


def _client(gate, key, post, *, skew=0, spread=lambda: 0.0):
    return HelperDoorClient(key=key, post=post, clock=lambda: gate.now.timestamp() + skew,
                            spread=spread)


async def _knock(client):
    return await asyncio.to_thread(client.knock)


async def _keep_running(gate, client, *, hours):
    """The helper's own loop, with each pause passing on the door's clock instead of a real one."""
    start, knocks = gate.now, []
    real_knock = client.knock

    def knock():
        knocks.append((gate.now, real_knock()))
        return knocks[-1][1]

    def pause(seconds):
        gate.now += timedelta(seconds=seconds)
        # A helper that stopped pacing would knock forever; stop it and let the checks fail.
        return gate.now - start > timedelta(hours=hours) or len(knocks) > hours * 60 + 1

    client.knock = knock
    await asyncio.to_thread(client.run, threading.Event(), wait=pause)
    return knocks


def _helper_lines(caplog):
    return [record.getMessage() for record in caplog.records if record.name == HELPER_LOG]


def _reasons(text):
    return [line.split(" reason=")[1].split(" ")[0] for line in _audit_lines(text)]


# -- the helper speaks the door's words ----------------------------------------------------
def test_the_helper_speaks_the_doors_own_words_and_paces_inside_its_budget():
    assert helper.CONNECT_PATH == wire.CONNECT_PATH
    assert helper.CONNECT_SIGNATURE_DOMAIN == wire.CONNECT_SIGNATURE_DOMAIN
    assert (helper.PUBLIC_KEY_HEADER, helper.TIME_HEADER, helper.NONCE_HEADER, helper.PROOF_HEADER) == (
        wire.REPORT_PUBLIC_HEADER, wire.REPORT_TIME_HEADER, wire.REPORT_NONCE_HEADER,
        wire.CONNECT_PROOF_HEADER)
    for _ in range(16):
        sent_at, nonce = str(1_765_000_000 + secrets.randbelow(10**6)), secrets.token_hex(16)
        digest = hashlib.sha256(secrets.token_bytes(40)).hexdigest()
        assert helper.connect_message(sent_at, nonce, digest) == wire.connect_message(sent_at, nonce, digest)
    assert helper.DOOR_FAILURE_LIMIT == pc_device_key_store.FAILURE_LIMIT
    assert helper.DOOR_FAILURE_WINDOW_SECONDS == pc_device_key_store.FAILURE_WINDOW_SECONDS
    # The shortest pause the helper ever takes keeps one PC inside its connect budget.
    spacing = pc_helper_door_store.BUDGET_WINDOW_SECONDS / pc_helper_door_store.CONNECTS_PER_WINDOW
    assert helper.FIRST_WAIT >= spacing and helper.RECONFIRM_AFTER >= spacing


# -- connect --------------------------------------------------------------------------------
def test_the_helpers_own_client_connects_and_hears_its_own_pc(door_gate, capsys):
    async def run():
        gate = door_gate()
        client = _client(gate, _device(await gate.enrolled()), Wire(gate, asyncio.get_running_loop()))
        knock = await _knock(client)
        assert (knock.outcome, knock.pc) == (CONNECTED, device_id6(NODE))
        assert client.next_wait(knock) == helper.RECONFIRM_AFTER
        assert gate.count("pc_device_key_nonces") == 1
        await gate.client.aclose()

    _run(run())
    lines = _audit_lines(capsys.readouterr().out)
    assert len(lines) == 1
    assert lines[0].startswith(f"{AUDIT_PREFIX}accepted reason=verified device={device_id6(NODE)} source=")


@pytest.mark.parametrize("flags, outcome", [
    ({"chat_door": False}, REFUSED),     # Chat's switch off: the path is an unknown path
    ({"device_keys": False}, REFUSED),   # no device keys: the door is never installed
    ({"queue_door": False}, UNREACHABLE),  # only Chat on: the queue has nothing to answer with
])
def test_a_door_that_is_off_is_waited_for_quietly_on_the_doors_budget(door_gate, capsys, caplog, flags, outcome):
    caplog.set_level(logging.INFO, logger=HELPER_LOG)

    async def run():
        gate = door_gate(**flags)
        private = await gate.enrolled() if flags.get("device_keys", True) else Ed25519PrivateKey.generate()
        client = _client(gate, _device(private), Wire(gate, asyncio.get_running_loop()))
        knocks = await _keep_running(gate, client, hours=1)
        assert {knock.outcome for _, knock in knocks} == {outcome}
        moments = [moment for moment, _ in knocks]
        gaps = [(later - earlier).total_seconds() for earlier, later in zip(moments, moments[1:])]
        assert gaps[:5] == [60, 120, 240, 480, 600] and set(gaps[5:]) == {600}
        assert gate.count("pc_device_key_nonces") == 0
        await gate.client.aclose()

    _run(run())
    assert _audit_lines(capsys.readouterr().out) == []
    word = "refused" if outcome == REFUSED else "unreachable"
    assert _helper_lines(caplog) == [f"helper_door state=waiting reason={word} next=60s"]


# -- refusals the door makes, and what the helper does with them ------------------------------
def test_after_a_rotation_the_old_key_waits_and_the_new_key_connects(door_gate, capsys):
    async def run():
        gate = door_gate()
        loop = asyncio.get_running_loop()
        old = await gate.enrolled()
        gate.now += timedelta(seconds=2)
        new = await gate.enrolled()
        stale = _client(gate, _device(old), Wire(gate, loop))
        knock = await _knock(stale)
        assert knock.outcome == REFUSED and stale.next_wait(knock) == helper.FIRST_WAIT
        assert (await _knock(_client(gate, _device(new), Wire(gate, loop)))).outcome == CONNECTED
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out) == ["rotated_key", "verified"]


def test_another_pcs_key_is_refused_even_when_it_names_this_pc(door_gate, capsys):
    async def run():
        gate = door_gate()
        await gate.enrolled()
        other = await gate.enrolled(node=SECOND_NODE)
        knock = await _knock(_client(gate, _device(other, NODE), Wire(gate, asyncio.get_running_loop())))
        assert knock.outcome == REFUSED
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out) == ["wrong_pc"]


def test_a_lost_answer_is_retried_as_a_new_request_never_replayed(door_gate, capsys):
    async def run():
        gate = door_gate()
        post = Wire(gate, asyncio.get_running_loop())
        client = _client(gate, _device(await gate.enrolled()), post)
        post.lose_answers = 1
        assert (await _knock(client)).outcome == UNREACHABLE
        assert (await _knock(client)).outcome == CONNECTED
        (first, body), (second, _) = post.sent
        assert first[helper.NONCE_HEADER] != second[helper.NONCE_HEADER]
        # What sending the very same request again would have met: the door's replay refusal.
        again = await post.send(helper.CONNECT_PATH, first, body)
        assert again.status_code == 404
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out) == ["verified", "verified", "replay"]


@pytest.mark.parametrize("dated, outcomes, reasons", [
    (True, [REFUSED, CONNECTED], ["stale_time", "verified"]),
    (False, [REFUSED, REFUSED], ["stale_time", "stale_time"]),
])
def test_a_pc_clock_ten_minutes_off_takes_the_doors_time_from_its_answer(door_gate, capsys, dated, outcomes, reasons):
    async def run():
        gate = door_gate()
        post = Wire(gate, asyncio.get_running_loop(), dated=dated)
        client = _client(gate, _device(await gate.enrolled()), post, skew=-600)
        assert [(await _knock(client)).outcome for _ in outcomes] == outcomes
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out) == reasons


def test_past_its_pcs_budget_the_helper_waits_as_long_as_the_door_says(door_gate, capsys):
    async def run():
        gate = door_gate()
        client = _client(gate, _device(await gate.enrolled()), Wire(gate, asyncio.get_running_loop()))
        knocks = [await _knock(client) for _ in range(pc_helper_door_store.CONNECTS_PER_WINDOW + 1)]
        assert [knock.outcome for knock in knocks] == [CONNECTED] * pc_helper_door_store.CONNECTS_PER_WINDOW + [THROTTLED]
        assert knocks[-1].retry_after == pc_helper_door_store.BUDGET_WINDOW_SECONDS
        assert client.next_wait(knocks[-1]) == max(helper.FIRST_WAIT, pc_helper_door_store.BUDGET_WINDOW_SECONDS)
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out)[-1] == "pc_budget"


def test_a_source_already_turned_away_is_waited_out_never_past_one_window(door_gate, capsys):
    async def run():
        gate = door_gate()
        await gate.enrolled()
        gate.now += timedelta(seconds=30)
        # Ten refused helpers behind one address, then a good one behind the same address.
        client = _client(gate, _device(Ed25519PrivateKey.generate()), Wire(gate, asyncio.get_running_loop()))
        outcomes = [(await _knock(client)).outcome for _ in range(pc_device_key_store.FAILURE_LIMIT)]
        assert set(outcomes) == {REFUSED}
        knock = await _knock(client)
        assert knock.outcome == THROTTLED
        assert 0 < knock.retry_after <= pc_device_key_store.FAILURE_WINDOW_SECONDS
        assert client.next_wait(knock) == max(helper.FIRST_WAIT, min(knock.retry_after, helper.LONGEST_WAIT))
        await gate.client.aclose()

    _run(run())
    assert _reasons(capsys.readouterr().out)[-1] == "source_throttled"


# -- hours of it -------------------------------------------------------------------------------
def test_a_refused_helper_left_running_for_hours_never_trips_the_source_budget(door_gate, capsys, caplog):
    caplog.set_level(logging.DEBUG, logger=HELPER_LOG)

    async def run():
        gate = door_gate()
        await gate.enrolled()
        client = _client(gate, _device(Ed25519PrivateKey.generate()), Wire(gate, asyncio.get_running_loop()),
                         spread=lambda: 0.999)
        knocks = await _keep_running(gate, client, hours=3)
        assert {knock.outcome for _, knock in knocks} == {REFUSED}
        window = timedelta(seconds=pc_device_key_store.FAILURE_WINDOW_SECONDS)
        for start, _ in knocks:
            assert sum(1 for moment, _ in knocks if start <= moment < start + window) < pc_device_key_store.FAILURE_LIMIT
        await gate.client.aclose()
        return client, knocks

    client, knocks = _run(run())
    reasons = _reasons(capsys.readouterr().out)
    assert len(reasons) == len(knocks) and "source_throttled" not in reasons
    assert _helper_lines(caplog) == ["helper_door state=waiting reason=refused next=119s"]
    assert NODE not in caplog.text and client._key.public_hex not in caplog.text


def test_a_connected_helper_left_running_confirms_once_a_window_and_is_never_limited(door_gate, capsys):
    async def run():
        gate = door_gate()
        client = _client(gate, _device(await gate.enrolled()), Wire(gate, asyncio.get_running_loop()))
        knocks = await _keep_running(gate, client, hours=2)
        assert {knock.outcome for _, knock in knocks} == {CONNECTED}
        moments = [moment for moment, _ in knocks]
        assert {(later - earlier).total_seconds() for earlier, later in zip(moments, moments[1:])} == {
            helper.RECONFIRM_AFTER}
        await gate.client.aclose()
        return knocks

    knocks = _run(run())
    reasons = _reasons(capsys.readouterr().out)
    assert reasons == ["verified"] * len(knocks)
