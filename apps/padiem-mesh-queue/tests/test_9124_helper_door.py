"""The helper's own door: connect with a per-PC key, get your own confirmation (#9124, step four).

Real Chat route, real direct-door middleware, real queue RPC and a real SQLite file; the key
verification is #9480's. Nothing here reaches a server, a PC or a secret.
"""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import secrets
import sys

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.with_name("padiem-chat")
for _path in (QUEUE, CHAT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from schema import open_queue  # noqa: E402
from service import create_app  # noqa: E402

from app.direct_door import DirectDoorMiddleware  # noqa: E402
from app.mcp_device_selection import device_id6  # noqa: E402
from app.oracle_mesh_helper_report import oracle_mesh_helper_report  # noqa: E402
from app.pc_device_key_wire import (  # noqa: E402
    CONNECT_PATH, CONNECT_SIGNATURE_DOMAIN, connect_message, report_message,
)
from app.pc_device_pairing_routes import pc_pairing_claim  # noqa: E402
from app.pc_helper_door import install_pc_helper_door  # noqa: E402
from app.pc_helper_jobs import PC_HELPER_JOBS_TAKE_PATH, install_pc_helper_jobs  # noqa: E402
from app.queue_store_proxy import QueueBackedPairingStore, QueueStoreClient, QueueUnavailable  # noqa: E402
from test_9124_pc_device_keys import _unwrap  # noqa: E402

REGISTER = "/api/pc/pairings/claim"
REPORT = "/api/claw/connector/mesh-reads/helper-report"
DOOR_HOST = "door.invalid"
DOOR_PORT = 9443
NOT_FOUND = {"ok": False, "error": {"code": "not_found"}}
OWNER, OTHER = "account-alpha", "account-beta"
NODE, SECOND_NODE = "node//paired-alpha", "node//paired-beta"
SWITCH_ON = {"MESH_QUEUE_PC_HELPER_DOOR": "on"}
AUDIT_PREFIX = "pc_helper_door result="


def _audit_lines(text):
    return [line for line in text.splitlines() if line.startswith(AUDIT_PREFIX)]


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=30))


class Gate:
    def __init__(self, tmp_path, db, *, device_keys=True, queue_door=True, chat_door=True,
                 queue_jobs=False, chat_jobs=False, cancel_poll=False, direct_migration=False):
        self.db = db
        self.now = datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc)
        self.channel = secrets.token_hex(32)
        service_proof = secrets.token_hex(32)
        self.queue = create_app(
            connection=db, legacy_map_lane=False, channel_secret=self.channel,
            service_secret=service_proof, pc_device_keys=device_keys, pc_helper_door=queue_door,
            pc_helper_jobs=queue_jobs, direct_migration=direct_migration,
            direct_door_origin="https://door.invalid",
            helper_report=True, cancel_poll=cancel_poll, public_base_url="https://chat.invalid",
            background_jobs_directory=str(tmp_path / "background-jobs"),
            output_directory=str(tmp_path / "outputs"),
        )
        self.pairing_store = self.queue.state.pc_device_pairing_store
        self.door_store = self.queue.state.pc_helper_door_store
        if self.pairing_store.device_keys is not None:
            self.pairing_store.device_keys._now = lambda: self.now
        if self.door_store is not None:
            self.door_store._now = lambda: self.now
        self.chat = Starlette(routes=[
            Route(REGISTER, pc_pairing_claim, methods=["POST"]),
            Route(REPORT, oracle_mesh_helper_report, methods=["POST"]),
        ])
        if device_keys:
            self.chat.state.pc_device_keys_enabled = True
        self.chat.state.oracle_mesh_return_source = self.queue.state.oracle_mesh_return_source
        self.client = QueueStoreClient(
            origin="https://queue.invalid", service_secret=service_proof,
            client_factory=lambda **options: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=self.queue), **options),
        )
        self.chat.state.queue_client = self.client
        self.pairing = QueueBackedPairingStore(self.client)
        self.chat.state.pc_device_pairing_store = self.pairing
        if chat_door:
            install_pc_helper_door(self.chat, SWITCH_ON)
        if chat_jobs:
            install_pc_helper_jobs(self.chat, {**SWITCH_ON, "MESH_QUEUE_PC_HELPER_JOBS": "on"})
        paths = {CONNECT_PATH} | (
            {PC_HELPER_JOBS_TAKE_PATH} if getattr(self.chat.state, "pc_helper_jobs_enabled", False)
            else set())
        self.door = DirectDoorMiddleware(self.chat, port=DOOR_PORT, doors={DOOR_HOST: paths})

    # -- transport ---------------------------------------------------------
    async def post_door(self, headers, content, *, peer="127.0.0.1", forwarded="203.0.113.7",
                        path=CONNECT_PATH):
        headers = dict(headers)
        if forwarded:
            headers.setdefault("CF-Connecting-IP", forwarded)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.door, client=(peer, 443)),
            base_url=f"https://{DOOR_HOST}:{DOOR_PORT}",
        ) as client:
            return await client.post(path, headers=headers, content=content)

    async def post_front(self, path, **kwargs):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.door, client=("192.0.2.9", 443)),
            base_url="https://chat.invalid",
        ) as client:
            return await client.post(path, **kwargs)

    # -- enrolment (the #9480 path, unchanged) ---------------------------------
    async def enrolled(self, *, owner=OWNER, node=NODE):
        issued = await self.pairing.issue_code(user_id=owner, issued_at=self.now)
        await self.pairing.complete_claim_from_observation(
            agent_name=issued["install_tag"], mesh_node_id=node, now=self.now)
        wrap = X25519PrivateKey.generate()
        response = await self.post_front(REGISTER, json={
            "code": issued["code"], "install_token": issued["install_token"],
            "device_key_wrap_public": wrap.public_key().public_bytes_raw().hex(),
        })
        return _unwrap(response, wrap)

    # -- one connect request ------------------------------------------------
    def body(self, node=NODE):
        return json.dumps({"node": node}).encode("utf-8")

    def headers(self, key, body, *, offset=0, nonce=None, signer=None, message=None):
        sent_at = str(int(self.now.timestamp()) + offset)
        nonce = nonce or secrets.token_hex(16)
        text = message(sent_at, nonce, body) if message else connect_message(
            sent_at, nonce, hashlib.sha256(body).hexdigest())
        return {
            "X-Padiem-Device-Public-Key": key.public_key().public_bytes_raw().hex(),
            "X-Padiem-Device-Time": sent_at, "X-Padiem-Device-Nonce": nonce,
            "X-Padiem-Device-Proof": (signer or key).sign(text).hex(),
            "Content-Type": "application/json",
        }

    async def connect(self, key, node=NODE, **options):
        post = {name: options.pop(name) for name in ("peer", "forwarded") if name in options}
        body = options.pop("body", None) or self.body(node)
        return await self.post_door(self.headers(key, body, **options), body, **post)

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@pytest.fixture
def make_gate(tmp_path):
    path = str(tmp_path / "queue.sqlite3")
    with ExitStack() as resources:
        db = resources.enter_context(closing(open_queue(path)[0]))

        def build(*, reopen=False, **flags):
            connection = resources.enter_context(closing(open_queue(path)[0])) if reopen else db
            return Gate(tmp_path, connection, **flags)

        yield build


def _refused(response):
    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def _connected(response, gate, node=NODE):
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": True, "connected": True, "pc": device_id6(node),
        "server_time": int(gate.now.timestamp()),
    }
    assert "no-store" in response.headers["Cache-Control"]


def test_a_helper_with_its_key_connects_and_is_told_its_own_pc(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        _connected(await gate.connect(key), gate)
        second_pc = await gate.enrolled(node=SECOND_NODE)
        _connected(await gate.connect(second_pc, SECOND_NODE), gate, SECOND_NODE)
        assert gate.count("pc_device_key_nonces") == 2
        await gate.client.aclose()

    _run(run())


def test_the_door_answers_only_on_the_direct_door(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        body = gate.body()
        headers = gate.headers(key, body)
        _refused(await gate.post_front(CONNECT_PATH, headers=headers, content=body))
        sibling = await gate.post_door(headers, body, path=CONNECT_PATH + "/x")
        assert (sibling.status_code, sibling.text) == (404, "Not Found")
        assert gate.count("pc_device_key_nonces") == 0
        _connected(await gate.connect(key), gate)
        await gate.client.aclose()

    _run(run())


@pytest.mark.parametrize("flags,status,text", [
    ({"chat_door": False}, 404, "Not Found"),
    ({"device_keys": False}, 404, "Not Found"),
    ({"queue_door": False}, 503, '{"ok":false,"error":{"code":"pc_helper_door_unavailable"}}'),
])
def test_door_stays_shut_unless_both_sides_and_the_device_keys_are_on(
        make_gate, flags, status, text):
    async def run():
        gate = make_gate(**flags)
        key = Ed25519PrivateKey.generate()
        if flags.get("device_keys", True):
            key = await gate.enrolled()
        response = await gate.connect(key)
        assert (response.status_code, response.text) == (status, text)
        assert gate.count("pc_device_key_nonces") == 0
        await gate.client.aclose()

    _run(run())


def test_switch_off_leaves_the_path_exactly_where_every_unknown_path_is(make_gate, capsys):
    async def run():
        for env in ({}, {"MESH_QUEUE_PC_HELPER_DOOR": "off"}, {"MESH_QUEUE_PC_HELPER_DOOR": "ON-ish"}):
            app = Starlette(routes=[Route("/known", lambda request: None, methods=["GET"])])
            app.state.pc_device_keys_enabled = True
            app.state.queue_client = object()
            before = list(app.router.routes)
            assert install_pc_helper_door(app, env) is False
            assert list(app.router.routes) == before
            assert not hasattr(app.state, "pc_helper_door_enabled")
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://chat.invalid") as client:
                unknown = await client.post("/api/pc/helper/unknown", content=b"{}")
                door = await client.post(CONNECT_PATH, content=b"{}")
            assert (door.status_code, door.text) == (unknown.status_code, unknown.text)
        # Door requested but the device keys are off: one line, nothing installed.
        app = Starlette()
        app.state.queue_client = object()
        assert install_pc_helper_door(app, SWITCH_ON) is False
        assert not hasattr(app.state, "pc_helper_door_enabled") and not app.router.routes
        assert "pc_helper_door=off reason=device_keys_off" in capsys.readouterr().out

    _run(run())


def test_queue_without_device_keys_composes_no_door_and_says_so_once(make_gate, capsys):
    async def run():
        gate = make_gate(device_keys=False, chat_door=False)
        assert gate.door_store is None
        assert capsys.readouterr().out.count("pc_helper_door=off reason=device_keys_off") == 1
        with pytest.raises(QueueUnavailable):
            await gate.client.call("connect_pc_helper", node=NODE, body_sha256="0" * 64,
                                   device_proof={})
        await gate.client.aclose()

    _run(run())


def test_a_key_of_another_pc_or_another_account_is_refused(make_gate):
    async def run():
        gate = make_gate()
        alpha = await gate.enrolled(owner=OWNER, node=NODE)
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        _refused(await gate.connect(alpha, SECOND_NODE))
        _refused(await gate.connect(beta, NODE))
        _refused(await gate.connect(alpha, "node//never-paired"))
        assert gate.count("pc_device_key_nonces") == 0
        _connected(await gate.connect(alpha, NODE), gate)
        _connected(await gate.connect(beta, SECOND_NODE), gate, SECOND_NODE)
        await gate.client.aclose()

    _run(run())


def test_two_accounts_on_one_pc_each_connect_only_through_their_own_link(make_gate):
    async def run():
        gate = make_gate()
        first = await gate.enrolled(owner=OWNER, node=NODE)
        second = await gate.enrolled(owner=OTHER, node=NODE)
        _connected(await gate.connect(first), gate)
        _connected(await gate.connect(second), gate)
        live = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        assert await gate.pairing.revoke_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        _refused(await gate.connect(first))
        _connected(await gate.connect(second), gate)
        await gate.client.aclose()

    _run(run())


def test_a_revoked_link_and_its_replaced_key_are_refused(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        live = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        _connected(await gate.connect(key), gate)
        assert await gate.pairing.revoke_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        _refused(await gate.connect(key))
        gate.now += timedelta(seconds=1)
        replacement = await gate.enrolled()
        _refused(await gate.connect(key))
        _connected(await gate.connect(replacement), gate)
        await gate.client.aclose()

    _run(run())


def test_a_paused_link_is_refused_until_resumed_and_a_blocked_account_for_good(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        live = await gate.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        _connected(await gate.connect(key), gate)
        await gate.pairing.pause_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        _refused(await gate.connect(key))
        await gate.pairing.resume_link(user_id=OWNER, link_id=live["link_id"], now=gate.now)
        _connected(await gate.connect(key), gate)
        await gate.pairing_store.device_keys.block_account(OWNER)
        _refused(await gate.connect(key))
        await gate.client.aclose()

    _run(run())


def test_the_old_key_is_refused_the_moment_it_is_rotated_unlike_the_report_door(make_gate):
    async def run():
        gate = make_gate()
        first = await gate.enrolled()
        _connected(await gate.connect(first), gate)
        gate.now += timedelta(seconds=2)
        second = await gate.enrolled()
        _refused(await gate.connect(first))
        _connected(await gate.connect(second), gate)
        # The report door keeps its five-minute grace for the same old key.
        job = "dsp_" + secrets.token_hex(16)
        timestamp = datetime.now(timezone.utc)
        gate.db.execute("""
            INSERT INTO oracle_mesh_dispatch (
                dispatch_id, user_id, run_id, command_id, tool_request_ref, request_id, revision_ref,
                evidence_ref, request_fingerprint, account_ref, workspace_ref, device_id, binding_ref,
                node_ref, root_ref, path_relative, file_path, kind, command_text, state, expires_at,
                created_at, user_mode, nonce_sha256
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (job, OWNER, "run-" + job, "cmd-" + job, "tool-" + job, job, "rev", "evidence",
              "fingerprint", "account-ref", "workspace", NODE, "binding", NODE, "C:", "f.txt",
              "C:/f.txt", "command", "{}", "pending", (timestamp + timedelta(minutes=10)).isoformat(),
              timestamp.isoformat(), 1, secrets.token_hex(32)))
        body = b'{"kind":"started"}'
        sent_at = str(int(gate.now.timestamp()))
        nonce = secrets.token_hex(16)
        proof = first.sign(report_message(job, 1, sent_at, nonce, hashlib.sha256(body).hexdigest()))
        report = await gate.post_front(REPORT, content=body, headers={
            "X-Padiem-Report-Dispatch": job, "X-Padiem-Report-Seq": "1",
            "X-Padiem-Report-Proof": proof.hex(),
            "X-Padiem-Device-Public-Key": first.public_key().public_bytes_raw().hex(),
            "X-Padiem-Device-Time": sent_at, "X-Padiem-Device-Nonce": nonce})
        assert report.status_code == 200
        await gate.client.aclose()

    _run(run())


def test_signature_tamper_wrong_signer_and_borrowed_signatures_are_refused(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        other = Ed25519PrivateKey.generate()
        body = gate.body()
        headers = gate.headers(key, body)
        flipped = dict(headers, **{"X-Padiem-Device-Proof": (
            ("1" if headers["X-Padiem-Device-Proof"][0] == "0" else "0")
            + headers["X-Padiem-Device-Proof"][1:])})
        _refused(await gate.post_door(flipped, body))
        _refused(await gate.post_door(headers, gate.body("node//other")))
        _refused(await gate.connect(key, signer=other))
        _refused(await gate.connect(other))
        # A report signature, a signature with another domain and one over another path.
        _refused(await gate.connect(key, message=lambda at, nonce, raw: report_message(
            "dsp_" + "0" * 32, 1, at, nonce, hashlib.sha256(raw).hexdigest())))
        _refused(await gate.connect(key, message=lambda at, nonce, raw: "\n".join((
            "padiem-pc-device-report:v1", "POST", CONNECT_PATH, at, nonce,
            hashlib.sha256(raw).hexdigest())).encode("ascii")))
        _refused(await gate.connect(key, message=lambda at, nonce, raw: "\n".join((
            CONNECT_SIGNATURE_DOMAIN, "POST", REPORT, at, nonce,
            hashlib.sha256(raw).hexdigest())).encode("ascii")))
        assert gate.count("pc_device_key_nonces") == 0
        _connected(await gate.connect(key), gate)
        await gate.client.aclose()

    _run(run())


def test_a_connect_signature_cannot_authorize_a_report(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        body = gate.body()
        headers = gate.headers(key, body)
        report = await gate.post_front(REPORT, content=body, headers={
            "X-Padiem-Report-Dispatch": "dsp_" + secrets.token_hex(16),
            "X-Padiem-Report-Seq": "1", "X-Padiem-Report-Proof": headers["X-Padiem-Device-Proof"],
            "X-Padiem-Device-Public-Key": headers["X-Padiem-Device-Public-Key"],
            "X-Padiem-Device-Time": headers["X-Padiem-Device-Time"],
            "X-Padiem-Device-Nonce": headers["X-Padiem-Device-Nonce"]})
        _refused(report)
        await gate.client.aclose()

    _run(run())


def test_stale_and_future_times_are_refused_inside_the_window_they_pass(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        _refused(await gate.connect(key, offset=-121))
        _refused(await gate.connect(key, offset=121))
        assert gate.count("pc_device_key_nonces") == 0
        _connected(await gate.connect(key, offset=-119), gate)
        _connected(await gate.connect(key, offset=119), gate)
        await gate.client.aclose()

    _run(run())


def test_a_resent_request_is_refused_even_after_a_restart_and_in_a_race(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        body = gate.body()
        headers = gate.headers(key, body)
        first, second = await asyncio.gather(
            gate.post_door(headers, body), gate.post_door(headers, body))
        assert sorted((first.status_code, second.status_code)) == [200, 404]
        restarted = make_gate(reopen=True)
        _refused(await restarted.post_door(headers, body))
        _connected(await restarted.connect(key), restarted)
        assert restarted.count("pc_device_key_nonces") == 2
        await gate.client.aclose()
        await restarted.client.aclose()

    _run(run())


def test_malformed_requests_are_refused_without_touching_the_queue(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        good_body = gate.body()
        good = gate.headers(key, good_body)
        cases = [
            (dict(good, **{"X-Padiem-Device-Public-Key": "zz" * 32}), good_body),
            (dict(good, **{"X-Padiem-Device-Nonce": "short"}), good_body),
            (dict(good, **{"X-Padiem-Device-Time": "soon"}), good_body),
            ({k: v for k, v in good.items() if k != "X-Padiem-Device-Proof"}, good_body),
        ]
        for body in (b"not json", b"[]", b'{"node": 7}', b'{"node": ""}', b'{"node": "x"}',
                     json.dumps({"node": NODE, "label": "x"}).encode(), b"{}"):
            cases.append((gate.headers(key, body), body))
        for headers, body in cases:
            _refused(await gate.post_door(headers, body))
        too_big = b'{"node": "' + b"a" * 2048 + b'"}'
        assert (await gate.post_door(gate.headers(key, too_big), too_big)).status_code == 413
        assert gate.count("pc_device_key_nonces") == 0
        await gate.client.aclose()

    _run(run())


def test_every_refusal_is_the_same_answer_and_the_reason_goes_only_to_the_audit(make_gate, capsys):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        rotated_old = key
        gate.now += timedelta(seconds=2)
        key = await gate.enrolled()
        body = gate.body()
        replay = gate.headers(key, body)
        await gate.post_door(replay, body)
        capsys.readouterr()
        outcomes = {
            "replay": await gate.post_door(replay, body),
            "wrong_pc": await gate.connect(beta, NODE),
            "rotated_key": await gate.connect(rotated_old),
            "bad_signature": await gate.connect(key, signer=Ed25519PrivateKey.generate()),
            "stale_time": await gate.connect(key, offset=-500),
            "unknown_or_revoked_key": await gate.connect(Ed25519PrivateKey.generate()),
        }
        signatures = {(r.status_code, r.text, tuple(sorted(
            (k, v) for k, v in r.headers.items() if k.lower() in ("content-type", "cache-control"))))
            for r in outcomes.values()}
        assert len(signatures) == 1 and next(iter(signatures))[0] == 404
        lines = _audit_lines(capsys.readouterr().out)
        assert len(lines) == len(outcomes)
        for reason, line in zip(outcomes, lines):
            assert line.startswith(f"{AUDIT_PREFIX}refused reason={reason} "), (reason, line)
        for response in outcomes.values():
            assert not any(reason in response.text for reason in outcomes)
        _connected(await gate.connect(key), gate)
        (accepted,) = _audit_lines(capsys.readouterr().out)
        assert accepted.startswith(f"{AUDIT_PREFIX}accepted reason=verified device={device_id6(NODE)} ")
        await gate.client.aclose()

    _run(run())


def test_audit_and_answers_carry_no_key_signature_nonce_or_full_pc_id(make_gate, capsys):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        body = gate.body()
        headers = gate.headers(key, body)
        replies = [await gate.post_door(headers, body), await gate.post_door(headers, body),
                   await gate.connect(key, node=SECOND_NODE), await gate.connect(key, offset=-500)]
        seen = capsys.readouterr()
        visible = "\n".join([r.text + str(dict(r.headers)) for r in replies]
                            + [seen.out, seen.err] + list(gate.db.iterdump()))
        secrets_here = (
            key.private_bytes_raw().hex(), key.public_key().public_bytes_raw().hex(),
            headers["X-Padiem-Device-Proof"], headers["X-Padiem-Device-Nonce"],
        )
        assert not any(item in visible for item in secrets_here)
        door_lines = "\n".join(_audit_lines(seen.out))
        assert len(_audit_lines(seen.out)) == 4
        assert NODE not in door_lines and SECOND_NODE not in door_lines
        assert "device=" + device_id6(NODE) in door_lines
        await gate.client.aclose()

    _run(run())


def test_failures_from_one_source_are_throttled_and_the_next_source_is_not(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        wrong = Ed25519PrivateKey.generate()
        for _ in range(10):
            _refused(await gate.connect(wrong, forwarded="198.51.100.1"))
        blocked = await gate.connect(key, forwarded="198.51.100.1")
        assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "600"
        _connected(await gate.connect(key, forwarded="198.51.100.2"), gate)
        gate.now += timedelta(seconds=600)
        _connected(await gate.connect(key, forwarded="198.51.100.1"), gate)
        await gate.client.aclose()

    _run(run())


def test_a_source_being_turned_away_is_said_once_per_window_not_once_per_request(make_gate, capsys):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        wrong = Ed25519PrivateKey.generate()
        capsys.readouterr()
        for _ in range(10):
            _refused(await gate.connect(wrong, forwarded="198.51.100.1"))
        for _ in range(5):
            assert (await gate.connect(key, forwarded="198.51.100.1")).status_code == 429
        lines = _audit_lines(capsys.readouterr().out)
        assert [line.split(" reason=")[1].split(" ")[0] for line in lines].count("source_throttled") == 1
        gate.now += timedelta(seconds=600)
        for _ in range(10):
            _refused(await gate.connect(wrong, forwarded="198.51.100.1"))
        assert (await gate.connect(key, forwarded="198.51.100.1")).status_code == 429
        lines = _audit_lines(capsys.readouterr().out)
        assert [line.split(" reason=")[1].split(" ")[0] for line in lines].count("source_throttled") == 1
        await gate.client.aclose()

    _run(run())


def test_the_failure_table_has_a_size_and_a_full_table_does_not_lock_anyone_out(make_gate, monkeypatch):
    import pc_helper_door_store

    async def run():
        monkeypatch.setattr(pc_helper_door_store, "SOURCES_TRACKED", 2)
        gate = make_gate()
        key = await gate.enrolled()
        wrong = Ed25519PrivateKey.generate()
        for source in ("198.51.100.1", "198.51.100.2", "198.51.100.3"):
            for _ in range(10):
                _refused(await gate.connect(wrong, forwarded=source))
        assert len(gate.door_store._failures) == 2
        assert (await gate.connect(key, forwarded="198.51.100.1")).status_code == 429
        assert (await gate.connect(key, forwarded="198.51.100.2")).status_code == 429
        _connected(await gate.connect(key, forwarded="198.51.100.3"), gate)
        await gate.client.aclose()

    _run(run())


def test_the_source_is_the_tunnel_forwarded_address_only_from_loopback_and_only_once(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        wrong = Ed25519PrivateKey.generate()
        # A spoofed header from a non-loopback peer never picks the source:
        # the peer's own address is spent whatever the header says.
        for _ in range(10):
            _refused(await gate.connect(wrong, peer="192.0.2.50", forwarded="198.51.100.9"))
        for spoofed in ("198.51.100.77", "198.51.100.78"):
            blocked = await gate.connect(key, peer="192.0.2.50", forwarded=spoofed)
            assert blocked.status_code == 429
        # From the tunnel's loopback the one forwarded address is the source. Spend the
        # loopback's own address first: a request that names a caller is not charged to it.
        for _ in range(10):
            _refused(await gate.connect(wrong, forwarded=None))
        _connected(await gate.connect(key, forwarded="198.51.100.40"), gate)
        # Two forwarded addresses pick nothing: the request is read by its own connection,
        # which is the spent loopback.
        body = gate.body()
        headers = gate.headers(key, body)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=gate.door, client=("127.0.0.1", 443)),
            base_url=f"https://{DOOR_HOST}:{DOOR_PORT}",
        ) as client:
            doubled = await client.post(CONNECT_PATH, content=body, headers=[
                *headers.items(), ("CF-Connecting-IP", "198.51.100.1"),
                ("CF-Connecting-IP", "198.51.100.2")])
        assert doubled.status_code == 429
        await gate.client.aclose()

    _run(run())


def test_each_pc_has_its_own_connect_budget_and_it_refills(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        for _ in range(6):
            _connected(await gate.connect(key), gate)
        limited = await gate.connect(key)
        assert limited.status_code == 429
        assert 1 <= int(limited.headers["Retry-After"]) <= 60
        _connected(await gate.connect(beta, SECOND_NODE), gate, SECOND_NODE)
        gate.now += timedelta(seconds=60)
        _connected(await gate.connect(key), gate)
        await gate.client.aclose()

    _run(run())


def test_a_pc_told_to_wait_is_said_once_per_window_and_again_after_it(make_gate, capsys):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        for _ in range(6):
            _connected(await gate.connect(key), gate)
        capsys.readouterr()
        for _ in range(5):
            assert (await gate.connect(key)).status_code == 429
        limited = [line for line in _audit_lines(capsys.readouterr().out) if "result=limited" in line]
        assert len(limited) == 1 and limited[0].startswith(
            f"{AUDIT_PREFIX}limited reason=pc_budget device={device_id6(NODE)} ")
        gate.now += timedelta(seconds=30)
        assert (await gate.connect(key)).status_code == 429
        assert not [line for line in _audit_lines(capsys.readouterr().out) if "result=limited" in line]
        gate.now += timedelta(seconds=30)
        for _ in range(6):
            await gate.connect(key)
        assert (await gate.connect(key)).status_code == 429
        assert len([line for line in _audit_lines(capsys.readouterr().out) if "result=limited" in line]) == 1
        await gate.client.aclose()

    _run(run())


def test_the_budget_cannot_be_spent_by_someone_who_only_names_the_pc(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        stranger = Ed25519PrivateKey.generate()
        for index in range(30):
            _refused(await gate.connect(stranger, forwarded=f"198.51.100.{index + 10}"))
        _connected(await gate.connect(key), gate)
        await gate.client.aclose()

    _run(run())


def test_a_pc_has_a_cap_on_knocks_answered_at_the_same_time(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        beta = await gate.enrolled(owner=OTHER, node=SECOND_NODE)
        entered, release = asyncio.Event(), asyncio.Event()
        waiting = []
        original = gate.door_store._hold

        async def hold():
            waiting.append(1)
            if len(waiting) >= 2:
                entered.set()
            await release.wait()

        gate.door_store._hold = hold
        held = [asyncio.create_task(gate.connect(key)) for _ in range(2)]
        await entered.wait()
        third = await gate.connect(key)
        assert third.status_code == 429 and third.headers["Retry-After"] == "1"
        other_pc = asyncio.create_task(gate.connect(beta, SECOND_NODE))
        await asyncio.sleep(0.05)
        release.set()
        results = await asyncio.gather(*held, other_pc)
        assert [r.status_code for r in results] == [200, 200, 200]
        gate.door_store._hold = original
        _connected(await gate.connect(key), gate)
        await gate.client.aclose()

    _run(run())


def test_device_key_and_report_doors_keep_working_unchanged_beside_the_new_door(make_gate):
    async def run():
        gate = make_gate()
        key = await gate.enrolled()
        _connected(await gate.connect(key), gate)
        assert gate.count("pc_device_keys") == 1
        _refused(await gate.post_front(REPORT, content=b"{}", headers={}))
        gate.now += timedelta(seconds=1)
        again = await gate.enrolled()
        assert again is not None
        await gate.client.aclose()

    _run(run())
