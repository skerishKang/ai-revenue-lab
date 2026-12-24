"""A PC on the direct path is connected while its own helper keeps asking (#9124).

Real queue, real signed takes and reports through the real doors, a real SQLite file. Every
answer is read the way Chat reads it: ``load`` over the queue's own RPC, judged by the one
online rule. The remote management agent's receipt is written beside it to show that it no
longer decides for such a PC, and still decides for every other one.
"""
from __future__ import annotations

from datetime import timedelta
import hashlib
from pathlib import Path
import sys

import pytest

_HELPER = str(Path(__file__).resolve().parents[2] / "claw-connect")
if _HELPER not in sys.path:
    sys.path.insert(0, _HELPER)

from test_9124_helper_jobs import (  # noqa: F401  (make_gate is the fixture)
    NODE, OTHER, OWNER, SECOND_NODE, _headers, _run, assign, jobs_gate, make_gate, stage, take,
)

from app.mesh_presence_rule import MESH_PRESENCE_MAX_AGE_SECONDS, judged_by_helper, presence_online
from app.pc_device_key_wire import report_message
from app.queue_store_proxy import QueueBackedPresenceStore
from claw_connect.helper_door_client import FIRST_WAIT

LIMIT = MESH_PRESENCE_MAX_AGE_SECONDS
IDLE = 20  # an idle helper asks about this often


async def receipt(gate, node=NODE, *, connected=True):
    """What the executor writes from the remote management agent, over the same store."""
    await QueueBackedPresenceStore(gate.client).upsert(
        device_id=node, connected=connected, received_at=gate.now,
        credential_generation=None, source="mesh", account_refs=[OWNER])


async def seen(gate, node=NODE):
    row = await QueueBackedPresenceStore(gate.client).load(device_id=node)
    return presence_online(row, device_id=node, now=gate.now), row


async def online(gate, node=NODE):
    return (await seen(gate, node))[0]


def wait(gate, seconds):
    gate.now += timedelta(seconds=seconds)


def reborn(make_gate, gate):
    """The queue started again on the same database, at the same moment."""
    again = make_gate(queue_jobs=True, chat_jobs=True, reopen=True)
    again.now = gate.now
    return again


def scenario(body):
    def test(make_gate):
        async def run():
            gate, key = await jobs_gate(make_gate)
            try:
                await body(gate, key, make_gate)
            finally:
                await gate.client.aclose()
        _run(run())
    test.__doc__ = body.__doc__
    return test


@scenario
async def test_a_pc_whose_helper_asks_is_online_without_any_receipt(gate, key, _make):
    assert await online(gate) is False
    for _ in range(12):
        assert (await take(gate, key)).status_code == 200
        wait(gate, IDLE)
        assert await online(gate) is True
    assert gate.count("mesh_device_presence") == 0


@scenario
async def test_a_pc_that_is_switched_off_reads_offline_and_keeps_its_last_contact(gate, key, _make):
    await take(gate, key)
    asked = gate.now
    wait(gate, LIMIT)
    assert await online(gate) is True
    wait(gate, 1)
    now_online, row = await seen(gate)
    assert now_online is False
    assert row["last_connected_at"] == asked.isoformat().replace("+00:00", "Z")


@scenario
async def test_a_pc_that_wakes_up_is_online_at_its_first_ask(gate, key, _make):
    await take(gate, key)
    wait(gate, 8 * 3600)
    assert await online(gate) is False
    await take(gate, key)
    assert await online(gate) is True


@scenario
async def test_the_longest_rest_after_one_failed_ask_does_not_flicker(gate, key, _make):
    # One interval, then the helper's first rest at its longest: 60 seconds plus up to 60 more.
    await take(gate, key)
    for _ in range(int(IDLE + 2 * FIRST_WAIT) // 10):
        wait(gate, 10)
        assert await online(gate) is True
    await take(gate, key)
    assert await online(gate) is True


@scenario
async def test_a_queue_restart_keeps_a_running_pc_online(gate, key, make):
    await take(gate, key)
    wait(gate, 15)
    again = reborn(make, gate)
    try:
        assert await online(again) is True
        # The helper rests after the failed ask; the restored time still carries it.
        wait(again, 140)
        assert await online(again) is True
        wait(again, LIMIT)
        assert await online(again) is False
    finally:
        await again.client.aclose()


@scenario
async def test_another_pc_asking_does_not_shorten_the_window(gate, key, _make):
    # Every ask clears the used signatures that ran out, this PC's among them.
    second = await gate.enrolled(node=SECOND_NODE)
    await take(gate, key)
    wait(gate, 150)
    await take(gate, second, SECOND_NODE)
    assert await online(gate) is True and await online(gate, SECOND_NODE) is True
    wait(gate, 60)
    assert await online(gate) is False and await online(gate, SECOND_NODE) is True


@scenario
async def test_only_the_helper_off_is_offline_whatever_the_agent_says(gate, key, _make):
    await take(gate, key)
    for _ in range(20):
        wait(gate, IDLE)
        await receipt(gate)
    now_online, row = await seen(gate)
    assert now_online is False and judged_by_helper(row)
    assert row["account_refs"] == [OWNER]


@scenario
async def test_the_agent_off_does_not_turn_a_working_helper_offline(gate, key, _make):
    await take(gate, key)
    await receipt(gate, connected=False)
    assert await online(gate) is True


@scenario
async def test_a_busy_helper_that_only_reports_stays_online(gate, key, _make):
    dispatch = stage(gate)
    await assign(gate, dispatch)
    assert (await take(gate, key)).json()["job"]["dispatch_id"] == dispatch
    body = b"piece"
    for seq in range(1, 13):
        wait(gate, IDLE)
        headers = _headers(gate, key, body, message=lambda at, nonce, raw, seq=seq: report_message(
            dispatch, str(seq), at, nonce, hashlib.sha256(raw).hexdigest()))
        proof = headers.pop("X-Padiem-Device-Proof")
        verdict = await gate.pairing_store.device_keys.authorize_report(
            dispatch_id=dispatch, seq=str(seq), body_sha256=hashlib.sha256(body).hexdigest(),
            device_proof={"public": headers["X-Padiem-Device-Public-Key"],
                          "sent_at": headers["X-Padiem-Device-Time"],
                          "nonce": headers["X-Padiem-Device-Nonce"], "signature": proof,
                          "source_sha256": "a" * 64})
        assert verdict == {"outcome": "verified"}
    assert await online(gate) is True


@scenario
async def test_a_refused_ask_and_a_mere_knock_say_nothing(gate, key, _make):
    stranger = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
    assert (await take(gate, stranger, NODE)).status_code == 404
    assert (await gate.connect(key)).status_code == 200
    assert await online(gate) is False and await online(gate, SECOND_NODE) is False


@scenario
async def test_another_members_pc_is_judged_by_its_own_helper_only(gate, key, _make):
    await gate.enrolled(owner=OTHER, node=SECOND_NODE)
    await take(gate, key)
    assert await online(gate) is True
    assert await online(gate, SECOND_NODE) is False


@scenario
async def test_a_pc_without_a_key_is_judged_by_its_receipt_as_before(gate, _key, _make):
    issued = await gate.pairing.issue_code(user_id=OTHER, issued_at=gate.now)
    await gate.pairing.complete_claim_from_observation(
        agent_name=issued["install_tag"], mesh_node_id=SECOND_NODE, now=gate.now)
    assert await online(gate, SECOND_NODE) is False
    await receipt(gate, SECOND_NODE)
    now_online, row = await seen(gate, SECOND_NODE)
    assert now_online is True and not judged_by_helper(row)
    wait(gate, LIMIT + 1)
    assert await online(gate, SECOND_NODE) is False


@pytest.mark.parametrize("change", ["state='revoked'", "device_keys_disabled=1"])
def test_a_disconnected_pc_or_a_forbidden_key_leaves_the_direct_path(make_gate, change):
    async def run():
        gate, key = await jobs_gate(make_gate)
        await take(gate, key)
        assert await online(gate) is True
        gate.db.execute("UPDATE pc_device_links SET %s WHERE mesh_node_id=?" % change, (NODE,))
        now_online, row = await seen(gate)
        assert now_online is False and row is None
        assert (await take(gate, key)).status_code == 404
        await gate.client.aclose()
    _run(run())


def test_without_the_jobs_door_every_pc_keeps_its_receipt(make_gate):
    async def run():
        gate = make_gate()
        await gate.enrolled()
        await receipt(gate)
        now_online, row = await seen(gate)
        assert now_online is True and not judged_by_helper(row)
        await gate.client.aclose()
    _run(run())
