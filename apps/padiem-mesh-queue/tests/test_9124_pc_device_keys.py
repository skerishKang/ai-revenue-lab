"""The existing Chat paths, queue RPC and SQLite enforce the device-key contract."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, closing
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from ipaddress import IPv4Address
from pathlib import Path
import secrets
import sys

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

QUEUE = Path(__file__).resolve().parents[1]
CHAT = QUEUE.with_name("padiem-chat")
for _path in (QUEUE, CHAT):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from schema import open_queue  # noqa: E402
from service import create_app  # noqa: E402

from app.oracle_mesh_contract import ORACLE_MESH_CHANNEL_HEADER, ORACLE_MESH_READ_POLL_PATH  # noqa: E402
from app.oracle_mesh_helper_report import oracle_mesh_helper_report  # noqa: E402
from app.pc_device_pairing_routes import pc_pairing_claim  # noqa: E402
from app.queue_store_proxy import QueueBackedPairingStore, QueueStoreClient  # noqa: E402
from padiem_ai_core.pc_device_identity import is_pc_device_id  # noqa: E402

REGISTER = "/api/pc/pairings/claim"
REPORT = "/api/claw/connector/mesh-reads/helper-report"
NOT_FOUND = {"ok": False, "error": {"code": "not_found"}}
OWNER = "account-alpha"
OTHER = "account-beta"
NODE = "node//paired-alpha"
SECOND_NODE = "node//paired-beta"
STARTED = b'{"kind":"started"}'
RUNNING = b'{"kind":"running"}'


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, timeout=20))


def _unwrap(response, recipient):
    assert response.status_code == 201
    assert "no-store" in response.headers["Cache-Control"]
    body = response.json()
    assert set(body) == {"ok", "device_key", "node"} and body["ok"] is True
    assert is_pc_device_id(body["node"])
    envelope = body["device_key"]
    assert set(envelope) == {"version", "ephemeral_public", "nonce", "ciphertext"}
    assert envelope["version"] == "1"
    context = b"padiem-pc-device-key-wrap:v1"
    sender = bytes.fromhex(envelope["ephemeral_public"])
    shared = recipient.exchange(X25519PublicKey.from_public_bytes(sender))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=context).derive(shared)
    seed = AESGCM(key).decrypt(
        bytes.fromhex(envelope["nonce"]), bytes.fromhex(envelope["ciphertext"]),
        context + sender + recipient.public_key().public_bytes_raw(),
    )
    return Ed25519PrivateKey.from_private_bytes(seed)


class Lane:
    def __init__(self, tmp_path, db, *, device_keys=True, chat_flag=None, inbox=True):
        self.db = db
        self.now = datetime(2026, 12, 6, 1, 0, tzinfo=timezone.utc)
        self.channel = secrets.token_hex(32)
        service_proof = secrets.token_hex(32)
        self.queue = create_app(
            connection=db, legacy_map_lane=False, channel_secret=self.channel,
            service_secret=service_proof, request_log="all",
            pc_device_keys=device_keys, helper_report=inbox, public_base_url="https://chat.invalid",
            background_jobs_directory=str(tmp_path / "background-jobs"),
            output_directory=str(tmp_path / "outputs"),
        )
        self.queue_store = self.queue.state.pc_device_pairing_store
        if self.queue_store.device_keys is not None:
            self.queue_store.device_keys._now = lambda: self.now
        self.chat = Starlette(routes=[
            Route(REGISTER, pc_pairing_claim, methods=["POST"]),
            Route(REPORT, oracle_mesh_helper_report, methods=["POST"]),
        ])
        chat_keys_enabled = device_keys if chat_flag is None else chat_flag
        if chat_keys_enabled:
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

    async def post(self, path, *, source=1, app=None, **kwargs):
        peer = str(IPv4Address(bytes((192, 0, 2, source))))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app or self.chat, client=(peer, 443)),
            base_url="https://chat.invalid",
        ) as client:
            return await client.post(path, **kwargs)

    async def code(self, owner=OWNER):
        return await self.pairing.issue_code(user_id=owner, issued_at=self.now)

    async def observe(self, issued, node=NODE):
        return await self.pairing.complete_claim_from_observation(
            agent_name=issued["install_tag"], mesh_node_id=node, now=self.now,
        )

    async def register(self, issued, recipient, *, source=1, headers=None):
        return await self.post(REGISTER, source=source, headers=headers, json={
            "code": issued["code"], "install_token": issued["install_token"],
            "device_key_wrap_public": recipient.public_key().public_bytes_raw().hex(),
        })

    async def enrolled(self, *, owner=OWNER, node=NODE):
        issued = await self.code(owner)
        await self.observe(issued, node)
        wrap = X25519PrivateKey.generate()
        return _unwrap(await self.register(issued, wrap), wrap)

    def job(self, *, owner=OWNER, node=NODE, user_mode=1, claimed=True):
        dispatch = "dsp_" + secrets.token_hex(16)
        timestamp = datetime.now(timezone.utc)
        self.db.execute("""
            INSERT INTO oracle_mesh_dispatch (
                dispatch_id, user_id, run_id, command_id, tool_request_ref, request_id, revision_ref,
                evidence_ref, request_fingerprint, account_ref, workspace_ref, device_id, binding_ref,
                node_ref, root_ref, path_relative, file_path, kind, command_text, state, expires_at,
                created_at, user_mode, nonce_sha256
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (dispatch, owner, "run-" + dispatch, "cmd-" + dispatch, "tool-" + dispatch, dispatch,
              "rev", "evidence", "fingerprint", "account-ref", "workspace", node, "binding", node,
              "C:", "fixture.txt", "C:/fixture.txt", "command", "{}", "pending",
              (timestamp + timedelta(minutes=10)).isoformat(), timestamp.isoformat(), user_mode,
              secrets.token_hex(32) if claimed else None))
        return dispatch

    def signed(self, key, dispatch, *, seq=1, body=STARTED, offset=0):
        sent_at = str(int(self.now.timestamp()) + offset)
        nonce = secrets.token_hex(16)
        message = "\n".join((
            "padiem-pc-device-report:v1", "POST", REPORT, dispatch, str(seq), sent_at,
            nonce, hashlib.sha256(body).hexdigest(),
        ))
        return {
            "X-Padiem-Report-Dispatch": dispatch, "X-Padiem-Report-Seq": str(seq),
            "X-Padiem-Report-Proof": key.sign(message.encode("ascii")).hex(),
            "X-Padiem-Device-Public-Key": key.public_key().public_bytes_raw().hex(),
            "X-Padiem-Device-Time": sent_at, "X-Padiem-Device-Nonce": nonce,
        }

    async def report(self, key, dispatch, *, seq=1, body=STARTED, source=1, offset=0):
        return await self.post(REPORT, source=source, content=body,
                               headers=self.signed(key, dispatch, seq=seq, body=body, offset=offset))

    async def legacy_report(self, dispatch):
        key = self.queue.state.oracle_mesh_return_source.helper_report_key(dispatch)
        message = f"mesh-helper-report:v1\n{dispatch}\n1\n{hashlib.sha256(STARTED).hexdigest()}"
        return await self.post(REPORT, content=STARTED, headers={
            "X-Padiem-Report-Dispatch": dispatch, "X-Padiem-Report-Seq": "1",
            "X-Padiem-Report-Proof": hmac.new(key.encode("ascii"), message.encode("ascii"),
                                             hashlib.sha256).hexdigest(),
        })

    def count(self, table):
        return self.db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


@pytest.fixture
def make_lane(tmp_path):
    path = str(tmp_path / "queue.sqlite3")
    with ExitStack() as resources:
        db = resources.enter_context(closing(open_queue(path)[0]))

        def build(*, reopen=False, **flags):
            connection = resources.enter_context(closing(open_queue(path)[0])) if reopen else db
            return Lane(tmp_path, connection, **flags)

        yield build


def _accepted(response, next_seq):
    assert response.status_code == 200
    assert response.json() == {
        "ok": True, "received": "accepted", "next_seq": next_seq, "released": False,
    }


def _refused(response):
    assert response.status_code == 404
    assert response.json() == NOT_FOUND


def test_sealed_issuance_waits_for_trusted_pairing_and_logs_store_only_hash(make_lane, capsys, caplog):
    async def run():
        lane = make_lane()
        issued = await lane.code()
        wrap = X25519PrivateKey.generate()
        pending = await lane.register(issued, wrap)
        assert pending.status_code == 409
        # A typed node claim by itself leaves the link pending.
        legacy = await lane.pairing.redeem_code(
            code=issued["code"], mesh_node_id=NODE, label=None, now=lane.now,
            install_token=issued["install_token"],
        )
        assert legacy["state"] == "pending_verification"
        assert (await lane.register(issued, wrap)).status_code == 409
        assert lane.count("pc_device_keys") == 0
        await lane.observe(issued)
        response = await lane.register(issued, wrap)
        with pytest.raises(InvalidTag):
            _unwrap(response, X25519PrivateKey.generate())
        key = _unwrap(response, wrap)
        seed = key.private_bytes_raw()
        public = key.public_key().public_bytes_raw()
        stored = lane.db.execute("SELECT current_sha256,previous_sha256 FROM pc_device_keys").fetchone()
        correct_fingerprint = tuple(stored) == (hashlib.sha256(public).hexdigest(), None)
        assert correct_fingerprint
        job = lane.job()
        report = await lane.report(key, job)
        _accepted(report, 2)
        replay = await lane.register(issued, wrap)
        assert replay.status_code == 404
        await lane.client.aclose()
        output = capsys.readouterr()
        visible = "\n".join((response.text, report.text, replay.text, output.out, output.err,
                             caplog.text, "\n".join(lane.db.iterdump())))
        leaked = any(term in visible for term in (
            seed.hex(), public.hex(), issued["code"], issued["install_token"],
        ))
        assert not leaked, "credential material leaked outside the sealed issuance"

    _run(run())


def test_the_issued_key_names_the_pc_it_belongs_to_as_its_link_stores_it(make_lane):
    async def run():
        lane = make_lane()
        for node in (NODE, "node//second-" + secrets.token_hex(4)):
            issued = await lane.code()
            await lane.observe(issued, node)
            wrap = X25519PrivateKey.generate()
            response = await lane.register(issued, wrap)
            _unwrap(response, wrap)
            stored = lane.db.execute(
                "SELECT mesh_node_id FROM pc_device_links WHERE user_id=? AND mesh_node_id=?",
                (OWNER, node)).fetchone()
            assert response.json()["node"] == stored[0] == node
        await lane.client.aclose()

    asyncio.run(asyncio.wait_for(run(), timeout=30))


def test_registration_cannot_mix_code_token_or_supply_a_target(make_lane):
    async def run():
        lane = make_lane()
        issued = await lane.code()
        other = await lane.code(OTHER)
        await lane.observe(issued)
        wrap = X25519PrivateKey.generate()
        mixed = await lane.register(dict(issued, install_token=other["install_token"]), wrap)
        assert mixed.status_code == 404
        injection = await lane.post(REGISTER, json={
            "code": issued["code"], "install_token": issued["install_token"], "mesh_node_id": SECOND_NODE,
            "device_key_wrap_public": wrap.public_key().public_bytes_raw().hex(),
        })
        assert injection.status_code == 400
        await lane.pairing.revoke_install_token(
            user_id=OWNER, code_id=issued["code_id"], now=lane.now,
        )
        assert (await lane.register(issued, wrap)).status_code == 404
        assert lane.count("pc_device_keys") == 0
        await lane.client.aclose()

    _run(run())


def test_two_client_keys_cannot_redeem_one_registration(make_lane):
    async def run():
        lane = make_lane()
        issued = await lane.code()
        await lane.observe(issued)
        wraps = [X25519PrivateKey.generate(), X25519PrivateKey.generate()]
        responses = await asyncio.gather(*(lane.register(issued, wrap) for wrap in wraps))
        assert sorted(response.status_code for response in responses) == [201, 404]
        for response, wrap in zip(responses, wraps, strict=True):
            if response.status_code == 201:
                _accepted(await lane.report(_unwrap(response, wrap), lane.job()), 2)
        assert lane.count("pc_device_keys") == 1
        await lane.client.aclose()

    _run(run())


def test_scope_is_both_owner_and_pc_and_only_claimed_user_commands(make_lane):
    async def run():
        lane = make_lane()
        key = await lane.enrolled()
        other_pc = await lane.enrolled(node=SECOND_NODE)
        other_owner = await lane.enrolled(owner=OTHER, node=NODE)
        target = lane.job()
        _refused(await lane.report(other_pc, target))
        _refused(await lane.report(other_owner, target))
        _refused(await lane.report(key, lane.job(owner=OTHER)))
        _refused(await lane.report(key, lane.job(node=SECOND_NODE)))
        _refused(await lane.report(key, lane.job(user_mode=0)))
        _refused(await lane.report(key, lane.job(claimed=False)))
        _refused(await lane.report(key, "dsp_" + secrets.token_hex(16)))
        assert lane.count("queue_helper_report_inbox") == 0
        assert lane.count("pc_device_key_nonces") == 0
        _accepted(await lane.report(key, target), 2)
        await lane.client.aclose()

    _run(run())


def test_replay_tamper_and_clock_skew_are_refused_but_fresh_transport_retry_can_resume(make_lane):
    async def run():
        lane = make_lane()
        key = await lane.enrolled()
        job = lane.job()
        headers = lane.signed(key, job)
        _refused(await lane.post(REPORT, headers=headers, content=RUNNING))
        _refused(await lane.post(REPORT, headers=dict(headers, **{"X-Padiem-Report-Seq": "2"}),
                                 content=STARTED))
        _refused(await lane.report(key, job, offset=-121))
        _refused(await lane.report(key, job, offset=121))
        duplicate = await asyncio.gather(*(lane.post(REPORT, headers=headers, content=STARTED)
                                           for _ in range(2)))
        assert sorted(response.status_code for response in duplicate) == [200, 404]
        recreated = make_lane(reopen=True)
        _refused(await recreated.post(REPORT, headers=headers, content=STARTED))
        retry = await recreated.report(key, job)
        assert retry.json() == {"ok": True, "received": "duplicate", "next_seq": 2, "released": False}
        assert recreated.count("pc_device_key_nonces") == 2
        await lane.client.aclose()
        await recreated.client.aclose()

    _run(run())


def test_rotation_keeps_one_previous_key_until_the_grace_deadline(make_lane):
    async def run():
        lane = make_lane()
        first = await lane.enrolled()
        lane.now += timedelta(seconds=2)
        second = await lane.enrolled()
        _accepted(await lane.report(first, lane.job()), 2)
        _accepted(await lane.report(second, lane.job()), 2)
        lane.now += timedelta(seconds=2)
        third = await lane.enrolled()
        _refused(await lane.report(first, lane.job()))
        lane.now += timedelta(seconds=299)
        _accepted(await lane.report(second, lane.job()), 2)
        lane.now += timedelta(seconds=1)
        _refused(await lane.report(second, lane.job()))
        _accepted(await lane.report(third, lane.job()), 2)
        await lane.client.aclose()

    _run(run())


def test_unlink_and_repair_never_revive_a_previous_key(make_lane):
    async def run():
        lane = make_lane()
        first = await lane.enrolled()
        lane.now += timedelta(seconds=1)
        second = await lane.enrolled()
        live = await lane.pairing.link_for(user_id=OWNER, mesh_node_id=NODE)
        _accepted(await lane.report(first, lane.job()), 2)
        assert await lane.pairing.revoke_link(user_id=OWNER, link_id=live["link_id"], now=lane.now)
        assert lane.count("pc_device_keys") == 0
        assert lane.count("pc_device_key_nonces") == 0
        _refused(await lane.report(first, lane.job()))
        _refused(await lane.report(second, lane.job()))
        lane.now += timedelta(seconds=1)
        replacement = await lane.enrolled()
        _refused(await lane.report(second, lane.job()))
        _accepted(await lane.report(replacement, lane.job()), 2)
        await lane.client.aclose()

    _run(run())


def test_account_deletion_drains_reports_and_erases_only_one_owners_data(make_lane, monkeypatch):
    async def run():
        lane = make_lane()
        key = await lane.enrolled()
        other = await lane.enrolled(owner=OTHER)
        own_job, other_job = lane.job(), lane.job(owner=OTHER)
        part = b'{"kind":"stdout","data":"eA=="}'
        _accepted(await lane.report(other, other_job, body=part), 2)
        waiting, blocked, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        inbox_store = lane.queue.state.pc_helper_report_store
        accept = inbox_store._accept_all
        block = lane.queue_store.device_keys.block_account

        async def wait_on_first_report(dispatch_id, *args):
            if dispatch_id == own_job:
                waiting.set()
                await finish.wait()
            return await accept(dispatch_id, *args)

        async def observe_block(user_id):
            await block(user_id)
            blocked.set()

        monkeypatch.setattr(inbox_store, "_accept_all", wait_on_first_report)
        monkeypatch.setattr(lane.queue_store.device_keys, "block_account", observe_block)
        report = asyncio.create_task(lane.report(key, own_job, body=part))
        await waiting.wait()
        deletion = asyncio.create_task(lane.pairing.delete_account_pc_data(user_id=OWNER))
        await blocked.wait()
        _refused(await lane.report(key, lane.job()))
        finish.set()
        _accepted(await report, 2)
        assert await deletion
        assert lane.count("pc_device_keys") == 1
        assert lane.count("pc_device_key_nonces") == 1
        assert lane.count("queue_helper_report_inbox") == 1
        inbox = lane.queue.state.pc_helper_report_store.directory
        assert list(inbox.iterdir()) == [inbox / (other_job + ".stdout")]
        _refused(await lane.report(key, own_job, seq=2, body=RUNNING))
        _accepted(await lane.report(other, other_job, seq=2, body=RUNNING), 3)
        await lane.client.aclose()

    _run(run())


def test_report_and_bootstrap_rate_limits_are_durable_and_separate(make_lane):
    async def run():
        lane = make_lane()
        key = await lane.enrolled()
        wrong = Ed25519PrivateKey.generate()
        job = lane.job()
        for _ in range(10):
            _refused(await lane.report(wrong, job))
        restarted = make_lane(reopen=True)
        blocked = await restarted.report(key, job)
        assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "600"
        _accepted(await restarted.report(key, job, source=2), 2)
        issued = await restarted.code()
        await restarted.observe(issued, SECOND_NODE)
        wrap = X25519PrivateKey.generate()
        wrong_token = dict(issued, install_token="pt_" + secrets.token_hex(16))
        for _ in range(10):
            bad = await restarted.register(wrong_token, wrap, headers={"CF-Connecting-IP": "spoofed"})
            assert bad.status_code == 404
        blocked = await restarted.register(issued, wrap)
        assert blocked.status_code == 429 and blocked.headers["Retry-After"] == "600"
        _unwrap(await restarted.register(issued, wrap, source=2), wrap)
        restarted.now += timedelta(seconds=600)
        _accepted(await restarted.report(key, job, seq=2, body=RUNNING), 3)
        await lane.client.aclose()
        await restarted.client.aclose()

    _run(run())


@pytest.mark.parametrize("chat_flag,device_keys", [(False, False), (True, False), (False, True)])
def test_disabled_and_mismatched_switches_never_accept_a_direct_key(make_lane, chat_flag, device_keys):
    async def run():
        lane = make_lane(chat_flag=chat_flag, device_keys=device_keys)
        issued = await lane.code()
        await lane.observe(issued)
        old_job = lane.job()
        old = await lane.legacy_report(old_job)
        _refused(await lane.report(Ed25519PrivateKey.generate(), old_job))
        bad_registration = await lane.register(issued, X25519PrivateKey.generate())
        assert bad_registration.status_code == (404 if chat_flag else 400)
        assert lane.count("pc_device_keys") == 0
        assert lane.count("pc_device_key_nonces") == 0
        if not chat_flag and not device_keys:
            _accepted(old, 2)
        else:
            _refused(old)
        await lane.client.aclose()

    _run(run())


@pytest.mark.parametrize("inbox", [True, False])
def test_on_switch_suppresses_legacy_claim_key_and_respects_inbox_switch(make_lane, inbox):
    async def run():
        lane = make_lane(inbox=inbox)
        key = await lane.enrolled()
        job = lane.job(claimed=False)
        claim = await lane.post(ORACLE_MESH_READ_POLL_PATH, app=lane.queue, json={}, headers={
            ORACLE_MESH_CHANNEL_HEADER: lane.channel, "X-Oracle-Mesh-Helper-Report": "1",
        })
        assert claim.status_code == 200
        payload = claim.json()["dispatch"]
        assert payload["dispatch_id"] == job
        assert "helper_report_key" not in payload
        assert payload.get("helper_report_url") == ("https://chat.invalid" + REPORT if inbox else None)
        _refused(await lane.legacy_report(job))
        response = await lane.report(key, job)
        if inbox:
            _accepted(response, 2)
        else:
            _refused(response)
        await lane.client.aclose()

    _run(run())
