"""The helper's job table and its way out: take the jobs assigned to your own PC (#9124, step five).

Real Chat route, real direct-door middleware, real queue RPC, a real SQLite file, and the
executor's own poll and claim on the same database. The key verification is #9480's, the
door's checks are #9520's. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
import secrets
import time

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from starlette.applications import Starlette
from starlette.routing import Route

from test_9124_helper_door import (  # noqa: F401  (make_gate is the fixture)
    CONNECT_PATH, DOOR_HOST, DOOR_PORT, NODE, OTHER, OWNER, SECOND_NODE, Gate, make_gate,
)
from app.pc_device_key_wire import CONNECT_SIGNATURE_DOMAIN  # noqa: E402

import pc_helper_job_store  # noqa: E402
from app.direct_door import DirectDoorMiddleware  # noqa: E402
from app.mcp_device_selection import device_id6  # noqa: E402
from app.pc_device_key_wire import JOBS_SIGNATURE_DOMAIN, connect_message, jobs_message, report_message  # noqa: E402
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH, install_pc_helper_jobs  # noqa: E402
from pc_helper_job_store import attempt_nonce, attempt_nonce_sha256  # noqa: E402

TAKE = PC_HELPER_JOBS_TAKE_PATH
NOT_FOUND_TEXT = '{"ok":false,"error":{"code":"not_found"}}'
UNAVAILABLE_TEXT = '{"ok":false,"error":{"code":"pc_helper_door_unavailable"}}'
JOB_FIELDS = {"dispatch_id", "attempt", "lease_until", "kind", "command_text", "operation",
              "read_only", "expires_at"}
BODY = "echo staged-command-body"
PAST = "2026-01-01T00:00:00.000Z"
AUDIT = "pc_helper_job action="


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=60))


def _job_lines(text):
    return [line for line in text.splitlines() if line.startswith(AUDIT)]


def _refused(response):
    assert response.status_code == 404
    assert response.json() == {"ok": False, "error": {"code": "not_found"}}


def _empty(response, gate):
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "job": None, "server_time": int(gate.now.timestamp())}
    assert "no-store" in response.headers["Cache-Control"]


def _taken(response, gate, dispatch, *, attempt=1, text=BODY, read_only=False):
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"ok", "job", "server_time"} and body["ok"] is True
    assert body["server_time"] == int(gate.now.timestamp())
    job = body["job"]
    assert set(job) == JOB_FIELDS | ({"cancel_poll_url", "cancel_token"} if read_only else set())
    assert (job["dispatch_id"], job["attempt"], job["command_text"], job["kind"]) == (
        dispatch, attempt, text, "command")
    assert job["read_only"] is read_only and job["operation"] is None
    assert abs(job["lease_until"] - (time.time() + 60)) < 30
    assert "no-store" in response.headers["Cache-Control"]
    return job


# -- requests ---------------------------------------------------------------
def _headers(gate, key, body, *, offset=0, nonce=None, signer=None, message=None):
    sent_at = str(int(gate.now.timestamp()) + offset)
    nonce = nonce or secrets.token_hex(16)
    text = message(sent_at, nonce, body) if message else jobs_message(
        sent_at, nonce, hashlib.sha256(body).hexdigest())
    return {
        "X-Padiem-Device-Public-Key": key.public_key().public_bytes_raw().hex(),
        "X-Padiem-Device-Time": sent_at, "X-Padiem-Device-Nonce": nonce,
        "X-Padiem-Device-Proof": (signer or key).sign(text).hex(),
        "Content-Type": "application/json",
    }


#: A helper that takes the stop read and runs the read-only commands says both.
READS = {"X-Padiem-Device-Cancel": "1", "X-Padiem-Device-Commands-Level": "2"}


async def take(gate, key, node=NODE, says=None, **options):
    post = {name: options.pop(name) for name in ("peer", "forwarded") if name in options}
    body = options.pop("body", None) or gate.body(node)
    return await gate.post_door({**_headers(gate, key, body, **options), **(says or {})}, body, path=TAKE, **post)


# -- jobs and the executor's side ---------------------------------------------
def stage(gate, *, owner=OWNER, node=NODE, user_mode=1, kind="command", read_only=None,
          text=BODY, claimed=False, operation=None, age=0):
    dispatch = "dsp_" + secrets.token_hex(16)
    created = datetime.now(timezone.utc) - timedelta(seconds=age)
    gate.db.execute("""
        INSERT INTO oracle_mesh_dispatch (
            dispatch_id, user_id, run_id, command_id, tool_request_ref, request_id, revision_ref,
            evidence_ref, request_fingerprint, account_ref, workspace_ref, device_id, binding_ref,
            node_ref, root_ref, path_relative, file_path, kind, command_text, state, expires_at,
            created_at, user_mode, nonce_sha256, read_only
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (dispatch, owner, "run-" + dispatch, "cmd-" + dispatch, "tool-" + dispatch, dispatch,
          "rev", "evidence", "fingerprint", "account-ref", "workspace", node, "binding", node,
          "C:", "fixture.txt", "C:/fixture.txt", kind, text, "pending",
          (created + timedelta(minutes=10)).isoformat(), created.isoformat(), user_mode,
          secrets.token_hex(32) if claimed else None, read_only))
    if operation is not None:
        gate.db.execute(
            "INSERT INTO queue_background_dispatch(dispatch_id, background, job_operation_json) "
            "VALUES (?,?,?)", (dispatch, 1, json.dumps(operation, sort_keys=True)))
    return dispatch


async def assign(gate, dispatch):
    return await gate.client.call("assign_pc_helper_job", dispatch_id=dispatch)


def row(gate, dispatch):
    found = gate.db.execute(
        "SELECT state, attempt, nonce_sha256, lease_until, link_id, mesh_node_id "
        "FROM queue_helper_jobs WHERE dispatch_id=?", (dispatch,)).fetchone()
    return tuple(found) if found is not None else None


def claim_of(gate, dispatch):
    found = gate.db.execute(
        "SELECT state, nonce_sha256, claimed_until, termination FROM oracle_mesh_dispatch "
        "WHERE dispatch_id=?", (dispatch,)).fetchone()
    return tuple(found)


def expire(gate, dispatch):
    gate.db.execute("UPDATE oracle_mesh_dispatch SET claimed_until=? WHERE dispatch_id=?", (PAST, dispatch))
    gate.db.execute("UPDATE queue_helper_jobs SET lease_until=? WHERE dispatch_id=?", (PAST, dispatch))


async def executor_poll(gate):
    found = await gate.queue.state.history_store.oldest_pending_oracle_mesh_dispatch()
    return found["dispatch_id"] if found else None


async def executor_claim(gate, dispatch, nonce_sha256="e" * 64):
    return await gate.queue.state.history_store.claim_oracle_mesh_dispatch(
        dispatch_id=dispatch, nonce_sha256=nonce_sha256)


async def jobs_gate(make_gate, **flags):
    gate = make_gate(queue_jobs=True, chat_jobs=True, **flags)
    return gate, await gate.enrolled()


@pytest.mark.parametrize("state,expiry", [("done", "2099-01-01T00:00:00Z"),
                                         ("failed", "2099-01-01T00:00:00Z"),
                                         ("pending", "2000-01-01T00:00:00Z")])
def test_signed_helper_cancel_token_follows_dispatch_lifecycle(make_gate, state, expiry):
    from app.oracle_mesh_poll import ORACLE_MESH_READ_CANCEL_POLL_PATH, oracle_mesh_read_cancel_poll
    from app.queue_store_proxy import QueueForwardingHistoryStore
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        gate.chat.router.routes.append(Route(ORACLE_MESH_READ_CANCEL_POLL_PATH,
                                             oracle_mesh_read_cancel_poll, methods=["POST"]))
        gate.chat.state.history_store = QueueForwardingHistoryStore(object(), gate.client)
        try:
            dispatch = stage(gate)
            assert await assign(gate, dispatch) == {"outcome": "assigned"}
            body = gate.body()
            headers = _headers(gate, key, body)
            headers["X-Padiem-Device-Cancel"] = "1"
            response = await gate.post_door(headers, body, path=TAKE)
            assert response.status_code == 200, response.text
            job = response.json()["job"]
            assert job["dispatch_id"] == dispatch
            assert job["cancel_poll_url"] == "https://chat.invalid" + ORACLE_MESH_READ_CANCEL_POLL_PATH
            payload = {"dispatch_id": dispatch, "token": job["cancel_token"]}
            active = await gate.post_front(ORACLE_MESH_READ_CANCEL_POLL_PATH, json=payload)
            assert active.status_code == 200 and active.json() == {"ok": True, "cancelled": False}
            assert await gate.queue.state.history_store.cancel_oracle_mesh_dispatches_for_run(
                user_id=OWNER, run_id="run-" + dispatch) == 1
            assert claim_of(gate, dispatch)[0] == "pending"
            stopped = await gate.post_front(ORACLE_MESH_READ_CANCEL_POLL_PATH, json=payload)
            assert stopped.status_code == 200 and stopped.json() == {"ok": True, "cancelled": True}
            gate.db.execute("UPDATE oracle_mesh_dispatch SET state=?, expires_at=? WHERE dispatch_id=?",
                            (state, expiry, dispatch))
            assert tuple(gate.db.execute("SELECT state, expires_at FROM oracle_mesh_dispatch "
                                         "WHERE dispatch_id=?", (dispatch,)).fetchone()) == (state, expiry)
            _refused(await gate.post_front(ORACLE_MESH_READ_CANCEL_POLL_PATH, json=payload))
        finally:
            await gate.client.aclose()
    _run(run())


def test_opted_in_helper_receives_cancel_fields_for_its_leased_job(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        body = gate.body()
        headers = _headers(gate, key, body)
        headers["X-Padiem-Device-Cancel"] = "1"
        response = await gate.post_door(headers, body, path=TAKE)
        job = response.json()["job"]
        assert job["dispatch_id"] == dispatch
        assert job["cancel_poll_url"] == "https://chat.invalid/api/claw/connector/mesh-reads/cancel-poll"
        assert job["cancel_token"] == gate.queue.state.oracle_mesh_return_source.cancel_check_token(dispatch)
        await gate.client.aclose()
    _run(run())


@pytest.mark.parametrize("cancel_poll,header", [(True, None), (False, "1"), (True, "0")])
def test_cancel_fields_absent_without_both_switch_and_opt_in(make_gate, cancel_poll, header):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=cancel_poll)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        body = gate.body()
        headers = _headers(gate, key, body)
        if header is not None:
            headers["X-Padiem-Device-Cancel"] = header
        response = await gate.post_door(headers, body, path=TAKE)
        job = _taken(response, gate, dispatch)
        from app.pc_helper_jobs import _answer
        expected = _answer({"outcome": "taken", "job": job, "server_time": int(gate.now.timestamp())})
        assert response.content == expected.body
        await gate.client.aclose()
    _run(run())


def test_cancel_token_is_only_in_its_leased_job_not_logs_or_other_jobs(make_gate, capsys, caplog):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        other_key = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        first = stage(gate)
        second = stage(gate, owner=OTHER, node=SECOND_NODE)
        await assign(gate, first)
        await assign(gate, second)
        stolen_body = gate.body()
        stolen_headers = _headers(gate, other_key, stolen_body)
        stolen_headers["X-Padiem-Device-Cancel"] = "1"
        _refused(await gate.post_door(stolen_headers, stolen_body, path=TAKE))
        body = gate.body()
        headers = _headers(gate, key, body)
        headers["X-Padiem-Device-Cancel"] = "1"
        result = await gate.post_door(headers, body, path=TAKE)
        job = result.json()["job"]
        token = job["cancel_token"]
        assert job["dispatch_id"] == first
        other_body = gate.body(SECOND_NODE)
        other_headers = _headers(gate, other_key, other_body)
        other_headers["X-Padiem-Device-Cancel"] = "1"
        other_result = await gate.post_door(other_headers, other_body, path=TAKE)
        assert other_result.json()["job"]["dispatch_id"] == second
        assert token not in other_result.text
        assert token not in capsys.readouterr().out
        assert token not in caplog.text
        for table in ("queue_helper_jobs", "oracle_mesh_dispatch"):
            for record in gate.db.execute(f"SELECT * FROM {table}"):
                assert token not in str(tuple(record))
        await gate.client.aclose()
    _run(run())


def test_a_helper_takes_the_job_assigned_to_its_own_pc(make_gate, capsys):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        assert await assign(gate, dispatch) == {"outcome": "assigned"}
        link = (await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE))["link_id"]
        assert row(gate, dispatch)[:2] == ("assigned", 0) and row(gate, dispatch)[4] == link
        _taken(await take(gate, key), gate, dispatch)
        state, attempt, digest, lease, held_by, pc = row(gate, dispatch)
        assert (state, attempt, held_by, pc) == ("leased", 1, link, NODE)
        assert digest == attempt_nonce_sha256(dispatch, 1, link) and lease
        claimed = claim_of(gate, dispatch)
        assert claimed[:2] == ("pending", digest) and claimed[2] == lease
        _empty(await take(gate, key), gate)
        lines = _job_lines(capsys.readouterr().out)
        assert [line.split(" ")[1:3] for line in lines] == [
            ["action=assign", "result=assigned"], ["action=take", "result=taken"],
            ["action=take", "result=empty"]]
        await gate.client.aclose()

    _run(run())


def test_the_job_carries_its_operation_and_a_read_flag(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        dispatch = stage(gate, read_only=1, operation={"op": "session"})
        await take(gate, key, says=READS)
        await assign(gate, dispatch)
        job = (await take(gate, key, says=READS)).json()["job"]
        assert job["operation"] == {"op": "session"} and job["read_only"] is True
        await gate.client.aclose()

    _run(run())


def test_nothing_assigned_is_an_answer_not_a_refusal_and_an_unassigned_job_is_never_handed_out(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        _empty(await take(gate, key), gate)
        waiting = stage(gate)
        _empty(await take(gate, key), gate)
        assert row(gate, waiting) is None and claim_of(gate, waiting)[1] is None
        assert await executor_poll(gate) == waiting
        await gate.client.aclose()

    _run(run())


def test_the_oldest_assigned_job_goes_first_and_the_pc_console_line_is_kept(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        first, second = stage(gate, age=30), stage(gate, age=10)
        for dispatch in (second, first):
            await assign(gate, dispatch)
        _taken(await take(gate, key), gate, first)
        # The second write waits for the PC's console while the first holds it.
        _empty(await take(gate, key), gate)
        assert row(gate, second)[:2] == ("assigned", 0)
        await gate.client.aclose()

    _run(run())


def test_helper_user_mode_commands_cannot_jump_by_id(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        first, second = stage(gate, age=30), stage(gate, age=10)
        await assign(gate, first)
        await assign(gate, second)
        link = row(gate, first)[4]
        history = gate.queue.state.history_store
        assert await history.claim_for_helper_link(
            dispatch_id=second, nonce_sha256="later", link_id=link) is None
        assert await history.claim_for_helper_link(
            dispatch_id=first, nonce_sha256="first", link_id=link) is not None
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (first,))
        assert await history.claim_for_helper_link(
            dispatch_id=second, nonce_sha256="later", link_id=link) is not None
        await gate.client.aclose()

    _run(run())


def test_unassigned_user_mode_commands_join_executor_fifo(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        first, second = stage(gate, age=30), stage(gate, age=10)
        assert not await executor_claim(gate, second)
        assert await executor_claim(gate, first)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (first,))
        assert await executor_claim(gate, second)
        await gate.client.aclose()

    _run(run())


def test_waiting_commands_on_different_sides_do_not_block_each_other(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        helper_first = stage(gate, age=40)
        executor_second = stage(gate, age=30)
        await assign(gate, helper_first)
        assert await executor_claim(gate, executor_second)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (executor_second,))
        executor_first = stage(gate, age=20)
        helper_second = stage(gate, age=10)
        await assign(gate, helper_second)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (helper_first,))
        link = row(gate, helper_second)[4]
        assert await gate.queue.state.history_store.claim_for_helper_link(
            dispatch_id=helper_second, nonce_sha256="helper", link_id=link) is not None
        assert claim_of(gate, executor_first)[1] is None
        await gate.client.aclose()

    _run(run())


# -- who may take what ------------------------------------------------------------
def test_a_key_takes_only_its_own_pcs_jobs_and_never_names_another_pc(make_gate):
    async def run():
        gate, alpha = await jobs_gate(make_gate)
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        mine, theirs = stage(gate), stage(gate, owner=OTHER, node=SECOND_NODE)
        await assign(gate, mine)
        await assign(gate, theirs)
        _refused(await take(gate, alpha, SECOND_NODE))
        _refused(await take(gate, beta, NODE))
        _refused(await take(gate, alpha, "node//never-paired"))
        assert row(gate, mine)[:2] == ("assigned", 0) and row(gate, theirs)[:2] == ("assigned", 0)
        _taken(await take(gate, alpha), gate, mine)
        _taken(await take(gate, beta, SECOND_NODE), gate, theirs)
        await gate.client.aclose()

    _run(run())


def test_two_accounts_on_one_pc_each_take_only_their_own_link_jobs(make_gate):
    async def run():
        gate, first = await jobs_gate(make_gate)
        second = await gate.enrolled(owner=OTHER, node=NODE)
        # Both accounts share one physical PC. Stage the second account's job
        # first so the FIFO lets its link take it; the first account's claim
        # then waits for the one console, exactly as the comment below says.
        for_second, for_first = stage(gate, owner=OTHER, age=20), stage(gate, age=10)
        await assign(gate, for_first)
        await assign(gate, for_second)
        links = {user: (await gate.pairing.link_for(user_id=user, mesh_node_id=NODE))["link_id"]
                 for user in (OWNER, OTHER)}
        assert row(gate, for_first)[4] == links[OWNER] and row(gate, for_second)[4] == links[OTHER]
        _taken(await take(gate, second), gate, for_second)
        _empty(await take(gate, second), gate)
        # One physical PC has one console line, whoever's link the next write belongs to
        # (the executor's own rule): the first account's write waits until the second's ends.
        _empty(await take(gate, first), gate)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (for_second,))
        _taken(await take(gate, first), gate, for_first)
        await gate.client.aclose()

    _run(run())


def test_a_job_of_another_account_is_not_assigned_to_this_link(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        stranger = stage(gate, owner="account-nobody")
        assert await assign(gate, stranger) == {"outcome": "unknown"}
        assert row(gate, stranger) is None
        await gate.client.aclose()

    _run(run())


def test_a_revoked_link_and_a_rotated_key_take_nothing(make_gate):
    async def run():
        gate, old = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        gate.now += timedelta(seconds=2)
        current = await gate.enrolled()
        _refused(await take(gate, old))
        assert row(gate, dispatch)[:2] == ("assigned", 0)
        live = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        assert await gate.pairing.revoke_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        _refused(await take(gate, current))
        await gate.client.aclose()

    _run(run())


def test_replay_stale_time_and_borrowed_signatures_are_refused(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        body = gate.body()
        headers = _headers(gate, key, body)
        _refused(await take(gate, key, offset=-121))
        _refused(await take(gate, key, offset=121))
        _refused(await take(gate, key, signer=Ed25519PrivateKey.generate()))
        _refused(await take(gate, Ed25519PrivateKey.generate()))
        # A connect signature, a report signature and the jobs text over another path.
        _refused(await take(gate, key, message=lambda at, nonce, raw: connect_message(
            at, nonce, hashlib.sha256(raw).hexdigest())))
        _refused(await take(gate, key, message=lambda at, nonce, raw: report_message(
            "dsp_" + "0" * 32, 1, at, nonce, hashlib.sha256(raw).hexdigest())))
        _refused(await take(gate, key, message=lambda at, nonce, raw: "\n".join((
            JOBS_SIGNATURE_DOMAIN, "POST", CONNECT_PATH, at, nonce,
            hashlib.sha256(raw).hexdigest())).encode("ascii")))
        _refused(await take(gate, key, message=lambda at, nonce, raw: "\n".join((
            CONNECT_SIGNATURE_DOMAIN, "POST", TAKE, at, nonce,
            hashlib.sha256(raw).hexdigest())).encode("ascii")))
        assert row(gate, dispatch)[:2] == ("assigned", 0)
        _taken(await gate.post_door(headers, body, path=TAKE), gate, dispatch)
        # The same signed request again is a replay, even though a job could be taken.
        second = stage(gate)
        await assign(gate, second)
        _refused(await gate.post_door(headers, body, path=TAKE))
        assert row(gate, second)[:2] == ("assigned", 0)
        await gate.client.aclose()

    _run(run())


def test_a_take_signature_cannot_connect_and_a_connect_signature_cannot_take(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        body = gate.body()
        wrong_door = _headers(gate, key, body)
        _refused(await gate.post_door(wrong_door, body, path=CONNECT_PATH))
        connect = gate.headers(key, body)
        _refused(await gate.post_door(connect, body, path=TAKE))
        await gate.client.aclose()

    _run(run())


def test_malformed_requests_and_the_front_never_reach_the_table(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        good_body = gate.body()
        good = _headers(gate, key, good_body)
        cases = [
            (dict(good, **{"X-Padiem-Device-Public-Key": "zz" * 32}), good_body),
            (dict(good, **{"X-Padiem-Device-Nonce": "short"}), good_body),
            ({k: v for k, v in good.items() if k != "X-Padiem-Device-Proof"}, good_body),
        ]
        for body in (b"not json", b"[]", b'{"node": 7}', b"{}",
                     json.dumps({"node": NODE, "limit": 5}).encode()):
            cases.append((_headers(gate, key, body), body))
        for headers, body in cases:
            _refused(await gate.post_door(headers, body, path=TAKE))
        too_big = b'{"node": "' + b"a" * 2048 + b'"}'
        assert (await gate.post_door(_headers(gate, key, too_big), too_big, path=TAKE)).status_code == 413
        _refused(await gate.post_front(TAKE, headers=good, content=good_body))
        sibling = await gate.post_door(good, good_body, path=TAKE + "/x")
        assert (sibling.status_code, sibling.text) == (404, "Not Found")
        assert row(gate, dispatch)[:2] == ("assigned", 0) and gate.count("pc_device_key_nonces") == 0
        await gate.client.aclose()

    _run(run())


# -- the switches --------------------------------------------------------------------
@pytest.mark.parametrize("flags,status,text", [
    ({"queue_jobs": True, "chat_jobs": False}, 404, "Not Found"),
    ({"queue_jobs": False, "chat_jobs": True}, 503, UNAVAILABLE_TEXT),
    ({"queue_jobs": True, "chat_jobs": True, "chat_door": False}, 404, "Not Found"),
    ({"queue_jobs": True, "chat_jobs": True, "queue_door": False}, 503, UNAVAILABLE_TEXT),
    ({"queue_jobs": True, "chat_jobs": True, "device_keys": False}, 404, "Not Found"),
    ({"queue_jobs": False, "chat_jobs": False}, 404, "Not Found"),
])
def test_the_jobs_door_stays_shut_unless_its_switch_the_door_and_the_device_keys_are_on(
        make_gate, flags, status, text):
    async def run():
        gate = make_gate(**flags)
        key = Ed25519PrivateKey.generate()
        if flags.get("device_keys", True):
            key = await gate.enrolled()
        response = await take(gate, key)
        assert (response.status_code, response.text) == (status, text)
        assert gate.count("pc_device_key_nonces") == 0
        await gate.client.aclose()

    _run(run())


def test_the_jobs_switch_off_builds_no_table_use_and_no_route(make_gate, capsys):
    async def run():
        gate = make_gate()
        assert gate.queue.state.pc_helper_job_store is None
        assert gate.queue.state.history_store.helper_jobs is None
        assert not hasattr(gate.chat.state, "pc_helper_jobs_enabled")
        assert gate.count("queue_helper_jobs") == 0
        for env in ({}, {"MESH_QUEUE_PC_HELPER_JOBS": "off"}, {"MESH_QUEUE_PC_HELPER_JOBS": "ON-ish"}):
            app = Starlette(routes=[Route("/known", lambda request: None, methods=["GET"])])
            app.state.pc_helper_door_enabled = True
            before = list(app.router.routes)
            assert install_pc_helper_jobs(app, env) is False
            assert list(app.router.routes) == before and not hasattr(app.state, "pc_helper_jobs_enabled")
        app = Starlette()
        assert install_pc_helper_jobs(app, {"MESH_QUEUE_PC_HELPER_JOBS": "on"}) is False
        assert not app.router.routes
        out = capsys.readouterr().out
        assert out.count("pc_helper_jobs=off reason=helper_door_off") == 1
        await gate.client.aclose()

    _run(run())


def test_a_queue_with_the_jobs_switch_but_no_door_composes_nothing_and_says_so(make_gate, capsys):
    async def run():
        gate = make_gate(queue_door=False, queue_jobs=True)
        assert gate.queue.state.pc_helper_job_store is None
        assert gate.queue.state.history_store.helper_jobs is None
        assert "pc_helper_jobs=off reason=helper_door_off" in capsys.readouterr().out
        await gate.client.aclose()

    _run(run())


def test_with_the_switch_off_the_executor_sees_a_leftover_assignment_as_it_always_did(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        assert await executor_poll(gate) is None and await executor_claim(gate, dispatch) is False
        off = make_gate(reopen=True)
        assert off.queue.state.history_store.helper_jobs is None
        assert await executor_poll(off) == dispatch
        assert await executor_claim(off, dispatch) is True
        await gate.client.aclose()
        await off.client.aclose()

    _run(run())


# -- one job, one owner ---------------------------------------------------------------------
def test_an_assigned_job_is_not_the_executors_and_a_claimed_job_is_not_assigned(make_gate, capsys):
    async def run():
        gate, key = await jobs_gate(make_gate)
        # The executor's own job is on another PC, so the first PC's console line stays free.
        mine, theirs = stage(gate, age=20), stage(gate, node=SECOND_NODE, age=10)
        await assign(gate, mine)
        # The executor polls: it is offered the job nobody assigned, never the assigned one.
        assert await executor_poll(gate) == theirs
        assert await executor_claim(gate, mine) is False
        assert claim_of(gate, mine)[1] is None
        assert await executor_claim(gate, theirs) is True
        capsys.readouterr()
        # And the claimed one can no longer be given to the helper.
        assert await assign(gate, theirs) == {"outcome": "unknown"}
        assert row(gate, theirs) is None
        assert "pc_helper_job action=assign result=refused reason=already_claimed" in capsys.readouterr().out
        # The helper's own take leaves the executor out the whole lease.
        _taken(await take(gate, key), gate, mine)
        assert await executor_claim(gate, mine) is False
        assert await executor_poll(gate) is None
        await gate.client.aclose()

    _run(run())


@pytest.mark.parametrize("stager,reason", [
    (lambda gate: "dsp_" + "f" * 32, "unknown_job"),
    (lambda gate: stage(gate, user_mode=0), "not_a_user_mode_command"),
    (lambda gate: stage(gate, kind="read"), "not_a_user_mode_command"),
    (lambda gate: stage(gate, claimed=True), "already_claimed"),
    (lambda gate: stage(gate, owner="account-nobody"), "no_live_link"),
    (lambda gate: stage(gate, node="node//unpaired"), "no_live_link"),
])
def test_only_a_never_claimed_user_mode_command_with_a_live_link_is_assigned(
        make_gate, capsys, stager, reason):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        dispatch = stager(gate)
        capsys.readouterr()
        assert await assign(gate, dispatch) == {"outcome": "unknown"}
        assert row(gate, dispatch) is None
        assert f"result=refused reason={reason} " in capsys.readouterr().out
        await gate.client.aclose()

    _run(run())


def test_a_job_is_assigned_once_and_a_stopped_or_finished_job_is_not_assigned(make_gate, capsys):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        assert await assign(gate, dispatch) == {"outcome": "assigned"}
        capsys.readouterr()
        assert await assign(gate, dispatch) == {"outcome": "unknown"}
        assert "reason=already_assigned" in capsys.readouterr().out
        stopped = stage(gate)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET termination='cancelled' WHERE dispatch_id=?", (stopped,))
        assert await assign(gate, stopped) == {"outcome": "unknown"}
        finished = stage(gate)
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='done' WHERE dispatch_id=?", (finished,))
        assert await assign(gate, finished) == {"outcome": "unknown"}
        assert row(gate, stopped) is None and row(gate, finished) is None
        await gate.client.aclose()

    _run(run())


def test_the_helper_never_takes_what_it_was_not_given_even_when_the_job_is_its_pcs(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        claimed_by_executor = stage(gate)
        assert await executor_claim(gate, claimed_by_executor) is True
        gate.db.execute("INSERT INTO queue_helper_jobs(dispatch_id, link_id, mesh_node_id, state, "
                        "attempt, assigned_at) SELECT ?, link_id, mesh_node_id, 'assigned', 0, ? "
                        "FROM pc_device_links WHERE user_id=? AND mesh_node_id=?",
                        (claimed_by_executor, PAST, OWNER, NODE))
        # An assignment row for a job the executor already holds is ended, not taken over.
        _empty(await take(gate, key), gate)
        assert row(gate, claimed_by_executor)[0] == "ended"
        executors_nonce = claim_of(gate, claimed_by_executor)[1]
        assert executors_nonce == "e" * 64
        await gate.client.aclose()

    _run(run())


def test_the_helper_claim_gate_itself_refuses_a_job_that_is_not_owned_by_that_link(make_gate):
    async def run():
        gate, _key = await jobs_gate(make_gate)
        await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        history = gate.queue.state.history_store
        link = (await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE))["link_id"]
        other_link = (await gate.pairing.link_for(user_id=OTHER, mesh_node_id=SECOND_NODE))["link_id"]
        unassigned, assigned = stage(gate, age=20), stage(gate, age=30)
        await assign(gate, assigned)
        digest = "d" * 64
        for dispatch, held_by in ((unassigned, link), (assigned, other_link)):
            assert await history.claim_for_helper_link(
                dispatch_id=dispatch, nonce_sha256=digest, link_id=held_by) is None
            assert claim_of(gate, dispatch)[1] is None
        assert await history.claim_for_helper_link(
            dispatch_id=assigned, nonce_sha256=digest, link_id=link) is not None
        assert claim_of(gate, assigned)[1] == digest
        await gate.client.aclose()

    _run(run())


def test_the_helper_and_the_executor_race_for_one_assigned_job_and_exactly_one_wins(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        outcomes = await asyncio.gather(take(gate, key), executor_claim(gate, dispatch))
        assert outcomes[1] is False
        assert outcomes[0].json()["job"]["dispatch_id"] == dispatch
        assert claim_of(gate, dispatch)[1] == attempt_nonce_sha256(
            dispatch, 1, row(gate, dispatch)[4])
        await gate.client.aclose()

    _run(run())


def test_two_takes_of_one_job_at_the_same_moment_give_it_to_exactly_one(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        entered, release, inside = asyncio.Event(), asyncio.Event(), []

        async def hold():
            inside.append(1)
            if len(inside) >= 2:
                entered.set()
            await release.wait()

        gate.door_store._hold = hold
        both = [asyncio.create_task(take(gate, key)) for _ in range(2)]
        await entered.wait()
        release.set()
        answers = await asyncio.gather(*both)
        jobs = sorted(1 if answer.json()["job"] else 0 for answer in answers)
        assert jobs == [0, 1] and all(answer.status_code == 200 for answer in answers)
        assert row(gate, dispatch)[:2] == ("leased", 1)
        await gate.client.aclose()

    _run(run())


# -- the lease runs out -----------------------------------------------------------------------
def test_a_write_whose_lease_ran_out_is_settled_and_taken_by_nobody_again(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        dispatch = stage(gate)
        await assign(gate, dispatch)
        _taken(await take(gate, key), gate, dispatch)
        expire(gate, dispatch)
        # A lost response is not repaired by a second run: the executor's #7562 rule.
        _empty(await take(gate, key), gate)
        assert claim_of(gate, dispatch)[0] == "failed" and claim_of(gate, dispatch)[3] == "no_reply"
        assert row(gate, dispatch)[:2] == ("ended", 1)
        assert await executor_poll(gate) is None and await executor_claim(gate, dispatch) is False
        await gate.client.aclose()

    _run(run())


def test_a_read_is_taken_again_as_a_new_attempt_and_the_first_attempt_keeps_its_own_result(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        dispatch = stage(gate, read_only=1)
        await assign(gate, dispatch)
        link = (await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE))["link_id"]
        _taken(await take(gate, key, says=READS), gate, dispatch, read_only=True)
        first_digest = attempt_nonce_sha256(dispatch, 1, link)
        assert claim_of(gate, dispatch)[1] == first_digest
        _empty(await take(gate, key, says=READS), gate)
        expire(gate, dispatch)
        _taken(await take(gate, key, says=READS), gate, dispatch, attempt=2, read_only=True)
        second_digest = attempt_nonce_sha256(dispatch, 2, link)
        assert claim_of(gate, dispatch)[1] == second_digest != first_digest
        assert row(gate, dispatch)[:3] == ("leased", 2, second_digest)
        # The replaced attempt was kept by the existing trigger (#9146) ...
        kept = gate.db.execute(
            "SELECT COUNT(*) FROM oracle_mesh_result_attempts WHERE dispatch_id=? AND nonce_sha256=?",
            (dispatch, first_digest)).fetchone()[0]
        assert kept == 1
        # ... so the first attempt's late result lands in its own history, not on the current one.
        history = gate.queue.state.history_store
        late = await history.consume_oracle_mesh_dispatch(
            dispatch_id=dispatch, nonce=attempt_nonce(dispatch, 1, link), node_ref=NODE,
            result_receipt={"content_sha256": "a" * 64, "content_bytes": 3, "fingerprint": "f" * 64,
                            "termination": "exited", "exit_code": 0})
        assert late["claim"] == "first"
        disposition = gate.db.execute(
            "SELECT disposition FROM oracle_mesh_result_attempts WHERE dispatch_id=? AND nonce_sha256=?",
            (dispatch, first_digest)).fetchone()[0]
        assert disposition == "history"
        assert claim_of(gate, dispatch)[:2] == ("pending", second_digest)
        await gate.client.aclose()

    _run(run())


@pytest.mark.parametrize("helper_first", [True, False])
def test_after_a_read_lease_runs_out_the_other_side_may_take_it_and_only_one_does(make_gate, helper_first):
    async def run():
        gate, key = await jobs_gate(make_gate, cancel_poll=True)
        dispatch = stage(gate, read_only=1)
        await assign(gate, dispatch)
        _taken(await take(gate, key, says=READS), gate, dispatch, read_only=True)
        link = row(gate, dispatch)[4]
        assert await executor_claim(gate, dispatch) is False
        expire(gate, dispatch)
        if helper_first:
            _taken(await take(gate, key, says=READS), gate, dispatch, attempt=2, read_only=True)
            assert await executor_claim(gate, dispatch) is False
            assert claim_of(gate, dispatch)[1] == attempt_nonce_sha256(dispatch, 2, link)
        else:
            assert await executor_claim(gate, dispatch) is True
            _empty(await take(gate, key, says=READS), gate)
            assert row(gate, dispatch)[:2] == ("ended", 1)
            assert claim_of(gate, dispatch)[1] == "e" * 64
        await gate.client.aclose()

    _run(run())


def test_a_job_goes_back_to_the_executor_when_its_link_is_gone_and_stops_when_it_is_stopped(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        waiting, stopped = stage(gate, age=20), stage(gate, age=10)
        await assign(gate, waiting)
        await assign(gate, stopped)
        assert await executor_poll(gate) is None
        gate.db.execute("UPDATE oracle_mesh_dispatch SET state='failed', termination='cancelled' "
                        "WHERE dispatch_id=?", (stopped,))
        live = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        assert await gate.pairing.revoke_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        assert await executor_poll(gate) == waiting
        assert row(gate, waiting)[0] == "ended" and row(gate, stopped)[0] == "ended"
        assert await executor_claim(gate, waiting) is True
        await gate.client.aclose()

    _run(run())


# -- budgets and the audit -------------------------------------------------------------------------
def test_each_door_has_its_own_budget_per_pc_and_neither_uses_up_the_other(make_gate, monkeypatch):
    async def run():
        monkeypatch.setattr(pc_helper_job_store, "TAKES_PER_WINDOW", 3)
        gate, key = await jobs_gate(make_gate)
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        for _ in range(6):
            assert (await gate.connect(key)).status_code == 200
        assert (await gate.connect(key)).status_code == 429
        # The connect door is used up for this PC; the jobs door still has its own turns.
        for _ in range(3):
            _empty(await take(gate, key), gate)
        limited = await take(gate, key)
        assert limited.status_code == 429 and 1 <= int(limited.headers["Retry-After"]) <= 60
        assert (await gate.connect(key)).status_code == 429
        _empty(await take(gate, beta, SECOND_NODE), gate)
        gate.now += timedelta(seconds=60)
        _empty(await take(gate, key), gate)
        assert (await gate.connect(key)).status_code == 200
        await gate.client.aclose()

    _run(run())


def test_a_pc_has_a_cap_on_takes_answered_at_the_same_time(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        entered, release, inside = asyncio.Event(), asyncio.Event(), []

        async def hold():
            inside.append(1)
            if len(inside) >= 2:
                entered.set()
            await release.wait()

        gate.door_store._hold = hold
        held = [asyncio.create_task(take(gate, key)) for _ in range(2)]
        await entered.wait()
        third = await take(gate, key)
        assert third.status_code == 429 and third.headers["Retry-After"] == "1"
        release.set()
        assert [r.status_code for r in await asyncio.gather(*held)] == [200, 200]
        await gate.client.aclose()

    _run(run())


def test_failures_at_the_jobs_door_share_the_sources_budget_with_the_connect_door(make_gate):
    async def run():
        gate, key = await jobs_gate(make_gate)
        wrong = Ed25519PrivateKey.generate()
        for _ in range(10):
            _refused(await take(gate, wrong, forwarded="198.51.100.1"))
        assert (await take(gate, key, forwarded="198.51.100.1")).status_code == 429
        assert (await gate.connect(key, forwarded="198.51.100.1")).status_code == 429
        _empty(await take(gate, key, forwarded="198.51.100.2"), gate)
        await gate.client.aclose()

    _run(run())


def test_the_audit_names_every_outcome_and_carries_no_key_nonce_signature_or_command(make_gate, capsys):
    async def run():
        gate, key = await jobs_gate(make_gate)
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        dispatch = stage(gate, text="SECRET-COMMAND-BODY-9124")
        await assign(gate, dispatch)
        link = row(gate, dispatch)[4]
        capsys.readouterr()
        body = gate.body()
        headers = _headers(gate, key, body)
        replies = [
            await gate.post_door(headers, body, path=TAKE),
            await gate.post_door(headers, body, path=TAKE),
            await take(gate, beta, NODE), await take(gate, key, offset=-500),
            await take(gate, Ed25519PrivateKey.generate()),
        ]
        seen = capsys.readouterr()
        lines = _job_lines(seen.out)
        assert len(lines) == len(replies)
        reasons = [line.split(" reason=")[1].split(" ")[0] for line in lines]
        assert reasons == ["leased", "replay", "wrong_pc", "stale_time", "unknown_or_revoked_key"]
        assert lines[0].startswith(AUDIT + "take result=taken reason=leased device=" + device_id6(NODE))
        assert lines[0].endswith(" attempt=1")
        everything_said = "\n".join([seen.out, seen.err] + [r.text for r in replies[1:]]
                                    + [str(dict(r.headers)) for r in replies])
        secrets_here = (
            "SECRET-COMMAND-BODY-9124", key.private_bytes_raw().hex(),
            key.public_key().public_bytes_raw().hex(), headers["X-Padiem-Device-Proof"],
            headers["X-Padiem-Device-Nonce"], attempt_nonce(dispatch, 1, link),
            attempt_nonce_sha256(dispatch, 1, link),
        )
        assert not any(item in everything_said for item in secrets_here)
        assert NODE not in "\n".join(lines) and SECOND_NODE not in "\n".join(lines)
        await gate.client.aclose()

    _run(run())


# -- what Chat lets through ----------------------------------------------------------------------------
def test_chat_hands_over_exactly_the_job_fields_and_refuses_a_malformed_answer(make_gate):
    async def run():
        gate = make_gate(queue_jobs=True, chat_jobs=True)
        key = await gate.enrolled()
        good = {
            "dispatch_id": "dsp_" + "1" * 32, "attempt": 1, "lease_until": 1790000000, "kind": "command",
            "command_text": "x", "operation": None, "read_only": False,
            "expires_at": "2026-12-06T02:00:00.000Z"}
        calls = []

        class Queue:
            def __init__(self, outcome):
                self.outcome = outcome

            async def call(self, method, **arguments):
                calls.append((method, sorted(arguments)))
                if isinstance(self.outcome, Exception):
                    raise self.outcome
                return self.outcome

        async def ask(outcome):
            gate.chat.state.queue_client = Queue(outcome)
            return await take(gate, key)

        extra = await ask({"outcome": "taken", "server_time": 5, "job": {
            **good, "user_id": "account-alpha", "run_id": "run-1"}})
        assert extra.status_code == 200 and set(extra.json()["job"]) == JOB_FIELDS
        for broken in ({**good, "attempt": 0}, {**good, "attempt": True}, {**good, "lease_until": "soon"},
                       {**good, "read_only": 1}, {**good, "dispatch_id": ""}, {**good, "operation": []},
                       {name: value for name, value in good.items() if name != "kind"}, None, "job"):
            _refused(await ask({"outcome": "taken", "server_time": 5, "job": broken}))
        _refused(await ask({"outcome": "taken", "server_time": 0, "job": good}))
        _refused(await ask({"outcome": "unknown"}))
        _refused(await ask({"outcome": "connected", "pc": "x", "server_time": 5}))
        assert (await ask("not a dict")).text == UNAVAILABLE_TEXT
        assert (await ask(RuntimeError("queue down"))).text == UNAVAILABLE_TEXT
        waiting = await ask({"outcome": "limited", "retry_after": 7})
        assert waiting.status_code == 429 and waiting.headers["Retry-After"] == "7"
        assert {method for method, _ in calls} == {"take_pc_helper_job"}
        assert all(names == ["body_sha256", "device_proof", "node"] for _, names in calls)
        await gate.client.aclose()

    _run(run())
