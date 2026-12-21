"""Signed PC turns through the real Chat routes, SQLite and admin guard."""
from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from app.account_deletion import _delete_batch
from app.auth import SESSION_COOKIE, create_session_token
from app.b14_service_proof import service_proof_headers
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.history import D1HistoryStore
from app.main import create_app
from app.pc_work_metrics_routes import install_pc_work_metrics
from _support.b66_conversation_isolation import OWNER, OTHER_OWNER
from _support.migrated_db_template import migrated_connection


LEGACY_FLAG = "PADIEM_CHAT_PC_WORK_METRICS_ENABLED"
POST = "/internal/chat/pc-turn-metrics"
GET = "/api/admin/pc-work-turns"
KEY = secrets.token_hex(32)
TURN = {"product": "chat", "subject_ref": "sub_" + "a" * 32, "session_ref": "pcturn_" + "a" * 64}


def seed_accounts(db):
    db.executemany(
        "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?, 'google', ?, ?, '2026-11-01', '2026-11-01')",
        [(OWNER, "shared:" + TURN["subject_ref"], "owner@example.test"),
         (OTHER_OWNER, "shared:sub_" + "b" * 32, "other@example.test")],
    )


@pytest.fixture
def client_for():
    db = migrated_connection(check_same_thread=False, row_factory=sqlite3.Row)
    seed_accounts(db)

    def client(user=OWNER, secret=KEY):
        settings = Settings.from_values(
            runtime_mode="mock", auth_mode="password", public_base_url="https://chat.test",
            session_secret=secrets.token_hex(32),
        )
        binding = SqliteD1(db)
        app = create_app(settings=settings, history_store=D1HistoryStore(binding), d1_binding=binding)
        install_pc_work_metrics(app, secret)
        app.state.central_model_admin_authorizer = SimpleNamespace(
            is_global_model_admin=lambda *, user_id: user_id == OWNER,
        )
        cookies = {}
        if user:
            cookies[SESSION_COOKIE] = create_session_token(settings, user, canonical_session_id="session-pc-turn")
        return TestClient(app, cookies=cookies)

    yield client, db
    db.close()


def report(client, body, key=KEY):
    data = json.dumps(body, separators=(",", ":")).encode()
    return client.post(POST, content=data, headers={
        "Content-Type": "application/json", **service_proof_headers(key, data),
    })


@pytest.mark.parametrize("mapping", ["shared", "shadow", "link"])
def test_signed_start_replay_cannot_recreate_deleted_turns(client_for, mapping):
    make, db = client_for
    db.execute("PRAGMA foreign_keys=OFF")
    if mapping != "shared":
        db.execute("UPDATE users SET provider_subject='direct' WHERE id=?", (OWNER,))
    if mapping == "shadow":
        db.execute(
            "INSERT INTO control_plane_identity_shadow VALUES (?,?,'session',1,'active',?,?)",
            (OWNER, TURN["subject_ref"], "2099-01-01", "2026-11-01"),
        )
    if mapping == "link":
        db.execute("INSERT INTO auth_account_link_cache VALUES (?,?,4102444800)", (TURN["subject_ref"], OWNER))
    starts = []
    with make(None) as client:
        for product, subject in (("chat", TURN["subject_ref"]), ("claw", OWNER)):
            raw = json.dumps({**TURN, "event": "start", "product": product, "subject_ref": subject}).encode()
            headers = {"Content-Type": "application/json", **service_proof_headers(KEY, raw)}
            starts.append((raw, headers))
            assert client.post(POST, content=raw, headers=headers).status_code == 200
        assert db.execute("SELECT COUNT(*) FROM chat_pc_work_turns").fetchone()[0] == 2
        binding = client.app.state.account_data_db
        asyncio.run(binding.batch(_delete_batch(binding, OWNER, bookai_subjects=(TURN["subject_ref"],))))
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        assert [row[0] for row in db.execute("SELECT user_id_hash FROM account_deletion_audit")] == [
            hashlib.sha256(OWNER.encode()).hexdigest(),
        ]
        replies = [client.post(POST, content=raw, headers=headers) for raw, headers in starts]
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        assert [reply.status_code for reply in replies] == [409, 409]
        assert report(client, completion()).status_code == 409
        other = {**TURN, "event": "start", "subject_ref": "sub_" + "b" * 32}
        assert report(client, other).status_code == 200
        assert db.execute("SELECT subject_ref FROM chat_pc_work_turns").fetchone()[0] == other["subject_ref"]
        db.execute("INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
                   "VALUES (?, 'google', 'returning', 'returning@example.test', datetime('now','+1 second'), datetime('now'))",
                   (OWNER,))
        assert client.post(POST, content=raw, headers=headers).status_code == 409
        db.execute("UPDATE account_deletion_audit SET deleted_at=datetime('now','-1 day')")
        fresh = {**TURN, "event": "start", "subject_ref": OWNER, "session_ref": "pcturn_" + "c" * 64}
        assert report(client, fresh).status_code == 200


def _proof_at(monkeypatch, raw, stamp):
    with monkeypatch.context() as signer:
        signer.setattr("app.b14_service_proof.time", SimpleNamespace(time=lambda: stamp))
        return {"Content-Type": "application/json", **service_proof_headers(KEY, raw)}


@pytest.fixture
def proof_clock(client_for, monkeypatch):
    _, db = client_for
    clock = SimpleNamespace(now=db.execute("SELECT unixepoch('now')").fetchone()[0])

    def unixepoch(value):
        assert value == "now"
        return clock.now

    db.create_function("unixepoch", 1, unixepoch)
    server_time = SimpleNamespace(time=lambda: clock.now)
    monkeypatch.setattr("app.pc_work_metrics_routes.time", server_time)
    monkeypatch.setattr("app.b14_service_proof.time", server_time)
    return clock


def _restore_subject(db, mapping):
    subject = TURN["subject_ref"]
    returning = OWNER if mapping == "shared" else "usr_" + "c" * 32
    provider = "shared:" + subject if mapping == "shared" else "direct"
    db.execute(
        "INSERT INTO users(id,auth_provider,provider_subject,email,created_at,updated_at) "
        "VALUES (?, 'google', ?, 'returning@example.test', "
        "datetime(unixepoch('now'),'unixepoch'), datetime(unixepoch('now'),'unixepoch'))",
        (returning, provider),
    )
    if mapping == "shadow":
        db.execute(
            "INSERT INTO control_plane_identity_shadow VALUES (?,?,'new-session',2,'active',?,?)",
            (returning, subject, "2099-01-01", "2026-11-01"),
        )
    if mapping == "link":
        db.execute("INSERT INTO auth_account_link_cache VALUES (?,?,4102444800)", (subject, returning))


@pytest.mark.parametrize("mapping", ["shared", "shadow", "link"])
@pytest.mark.parametrize("offset", [-1, 0, 20])
def test_chat_only_rejoin_rejects_the_old_proof_but_accepts_a_new_one(
    client_for, monkeypatch, proof_clock, mapping, offset,
):
    make, db = client_for
    raw = json.dumps({**TURN, "event": "start"}).encode()
    signed_at = db.execute("SELECT unixepoch('now')").fetchone()[0] + offset
    previous = _proof_at(monkeypatch, raw, signed_at)
    with make(None) as client:
        assert client.post(POST, content=raw, headers=previous).status_code == 200
        binding = client.app.state.account_data_db
        # Only the Chat profile disappears. The shared account is not revoked.
        asyncio.run(binding.batch(_delete_batch(binding, OWNER, bookai_subjects=(TURN["subject_ref"],))))
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        assert not db.execute("SELECT 1 FROM auth_validation_cache WHERE owner_id='deny:del'").fetchone()
        _restore_subject(db, mapping)
        replay = client.post(POST, content=raw, headers=previous)
        assert replay.status_code == 409
        assert replay.json()["error"]["code"] == "ledger_pending"
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        proof_clock.now += 61
        newer = proof_clock.now
        fresh = client.post(POST, content=raw, headers=_proof_at(monkeypatch, raw, newer))
        assert fresh.status_code == 200 and fresh.json()["status"] == "started"
        assert db.execute("SELECT count(*) FROM chat_pc_work_turns").fetchone()[0] == 1


@pytest.mark.parametrize("offset", [-1, 20, 60])
def test_rejoin_fences_delayed_proofs_even_if_the_turn_did_not_exist(client_for, monkeypatch, proof_clock, offset):
    make, db = client_for
    raw = json.dumps({**TURN, "event": "start"}).encode()
    final = json.dumps(completion()).encode()
    withdrawal = proof_clock.now
    before = withdrawal + offset
    old_start = _proof_at(monkeypatch, raw, before)
    old_final = _proof_at(monkeypatch, final, before)
    with make(None) as client:
        binding = client.app.state.account_data_db
        asyncio.run(binding.batch(_delete_batch(binding, OWNER, bookai_subjects=(TURN["subject_ref"],))))
        _restore_subject(db, "shared")
        first = client.post(POST, content=raw, headers=old_start)
        assert first.status_code == 409 and first.json()["error"]["code"] == "ledger_pending"
        # Retry on the final second this pre-withdrawal HMAC can still verify.
        proof_clock.now = before + 60
        db.execute("DELETE FROM auth_validation_cache WHERE valid_until<=?", (proof_clock.now,))
        assert client.post(POST, content=raw, headers=old_start).status_code == 409
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        expiry, = db.execute("SELECT valid_until FROM auth_validation_cache WHERE owner_id='deny:pc-turn'").fetchone()
        assert expiry >= withdrawal + 121
        after = withdrawal + 61
        assert client.post(POST, content=raw, headers=_proof_at(monkeypatch, raw, after)).status_code == 200
        assert client.post(POST, content=raw, headers=old_start).status_code == 409
        assert client.post(POST, content=final, headers=old_final).status_code == 409
        assert db.execute("SELECT pc_work_metrics_json FROM chat_pc_work_turns").fetchone()[0] is None
        assert client.post(POST, content=final, headers=_proof_at(monkeypatch, final, after)).status_code == 200


def test_withdrawal_after_link_cache_cleanup_fences_only_the_prior_owner(client_for, monkeypatch, proof_clock):
    make, db = client_for
    subject = TURN["subject_ref"]
    db.execute("UPDATE users SET provider_subject='direct' WHERE id=?", (OWNER,))
    db.execute("INSERT INTO auth_account_link_cache VALUES (?,?,?)", (subject, OWNER, proof_clock.now + 1))
    start = json.dumps({**TURN, "event": "start"}).encode()
    unseen = json.dumps({**TURN, "event": "start", "product": "claw"}).encode()
    previous = _proof_at(monkeypatch, start, proof_clock.now)
    delayed = _proof_at(monkeypatch, unseen, proof_clock.now + 20)
    other = {**TURN, "subject_ref": "sub_" + "b" * 32}
    with make(None) as client:
        assert client.post(POST, content=start, headers=previous).status_code == 200
        assert report(client, completion()).status_code == 200
        assert report(client, {**other, "event": "start"}).status_code == 200
        proof_clock.now += 1
        assert db.execute("DELETE FROM auth_account_link_cache WHERE valid_until<=?", (proof_clock.now,)).rowcount == 1
        binding = client.app.state.account_data_db
        asyncio.run(binding.batch(_delete_batch(binding, OWNER, bookai_subjects=())))
        assert [row[0] for row in db.execute("SELECT subject_ref FROM chat_pc_work_turns")] == [other["subject_ref"]]
        _restore_subject(db, "link")  # Same subject, different local ID.
        assert client.post(POST, content=start, headers=previous).status_code == 409
        assert client.post(POST, content=unseen, headers=delayed).status_code == 409
        assert report(client, completion(other)).status_code == 200
        marker, = db.execute(
            "SELECT session_hash,product_user_id,valid_until FROM auth_validation_cache WHERE owner_id='deny:pc-turn'"
        )
        assert tuple(marker) == (hashlib.sha256(subject.encode()).hexdigest(), "__revoked__", proof_clock.now + 121)
        proof_clock.now += 61
        fresh = _proof_at(monkeypatch, start, proof_clock.now)
        assert client.post(POST, content=start, headers=fresh).status_code == 200


@pytest.mark.parametrize("offset", [20, 60])
@pytest.mark.parametrize("event", ["start", "complete"])
def test_unseen_proof_after_sole_link_expired_without_a_turn(client_for, monkeypatch, proof_clock, event, offset):
    make, db = client_for
    subject = TURN["subject_ref"]
    db.execute("UPDATE users SET provider_subject='direct' WHERE id=?", (OWNER,))
    db.execute("INSERT INTO auth_account_link_cache VALUES (?,?,?)", (subject, OWNER, proof_clock.now + 1))
    start = {**TURN, "event": "start"}
    raw = json.dumps(start if event == "start" else completion()).encode()
    proof_clock.now += 1
    previous = _proof_at(monkeypatch, raw, proof_clock.now + offset)
    assert db.execute("DELETE FROM auth_account_link_cache WHERE valid_until<=?", (proof_clock.now,)).rowcount == 1
    with make(None) as client:
        binding = client.app.state.account_data_db
        asyncio.run(binding.batch(_delete_batch(binding, OWNER, bookai_subjects=())))
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        assert not db.execute("SELECT 1 FROM auth_validation_cache WHERE owner_id LIKE 'deny:%'").fetchone()
        _restore_subject(db, "link")
        returning, = db.execute(
            "SELECT product_user_id FROM auth_account_link_cache WHERE owner_id=?", (subject,)
        ).fetchone()
        assert returning != OWNER
        if event == "start":
            rejected = client.post(POST, content=raw, headers=previous)
            assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "ledger_pending"
            assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        proof_clock.now += 61
        assert report(client, start).status_code == 200
        assert db.execute("SELECT product_user_id FROM chat_pc_work_turns").fetchone()[0] == returning
        if event == "complete":
            assert client.post(POST, content=raw, headers=previous).status_code == 409
            assert db.execute("SELECT pc_work_metrics_json FROM chat_pc_work_turns").fetchone()[0] is None
        assert report(client, completion()).status_code == 200


@pytest.mark.parametrize("invalid", ["not-a-date", "0", "2026-02-30"])
def test_unreadable_creation_time_cannot_authorize_a_canonical_turn(client_for, invalid):
    make, db = client_for
    db.execute("UPDATE users SET created_at=? WHERE id=?", (invalid, OWNER))
    with make(None) as client:
        assert report(client, {**TURN, "event": "start"}).status_code == 409
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()


def test_conflicting_local_owners_cannot_claim_a_canonical_turn(client_for):
    make, db = client_for
    db.execute("INSERT INTO auth_account_link_cache VALUES (?,?,4102444800)", (TURN["subject_ref"], OTHER_OWNER))
    with make(None) as client:
        assert report(client, {**TURN, "event": "start"}).status_code == 409
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        # An owner too new to use this proof still makes the lookup ambiguous.
        db.execute("UPDATE users SET created_at=datetime('now') WHERE id=?", (OTHER_OWNER,))
        assert report(client, {**TURN, "event": "start"}).status_code == 409
        assert not db.execute("SELECT 1 FROM chat_pc_work_turns").fetchone()
        db.execute("UPDATE auth_account_link_cache SET product_user_id=?", (OWNER,))
        assert report(client, {**TURN, "event": "start"}).status_code == 200
        assert db.execute("SELECT product_user_id FROM chat_pc_work_turns").fetchone()[0] == OWNER


def test_signed_start_is_one_unfinished_turn(client_for):
    make, db = client_for
    with make() as client:
        for _ in range(2):
            response = report(client, {**TURN, "event": "start"})
            assert response.status_code == 200, response.text
            assert response.json()["ok"] is True
        result = client.get(GET)
        assert result.status_code == 200, result.text
        payload = result.json()
        assert payload["unit"] == "pc_turn" and payload["storage_state"] == "bound"
        assert payload["summary"]["turn_count"] == 1
        assert payload["summary"]["measured_turn_count"] == 0
        assert payload["summary"]["outcomes"] == {"not_finalized": 1}
        assert payload["summary"]["outcome_reasons"] == {"not_finalized": 1}
        turn, = payload["turns"]
        assert turn["metrics"] is None and turn["metrics_status"] == "not_finalized"
        assert turn["started_at"] and turn["session_ref"] == TURN["session_ref"]
        assert db.execute("SELECT count(*) FROM chat_pc_work_turns").fetchone()[0] == 1


def completion(turn=TURN):
    counters = dict(calls=1, pc_round_trips=1, truncation_count=0, timeout_count=0,
                    truncated_bytes_known=0, truncated_bytes_unknown_count=0)
    metrics = dict(
        schema_version=1, turn_id=turn["session_ref"], tool_calls={"claw.pc.list_files": counters},
        **counters, truncated_bytes=0, model_calls=1, model_input_tokens=42,
        model_input_tokens_observed=42, model_input_tokens_missing_calls=0,
        model_input_tokens_estimated=12.0, tool_result_tokens_estimated=6.0,
        tool_result_input_ratio=0.5, token_ratio_basis="utf8_bytes_div4_estimate",
        outcome="completed", outcome_reason="completed",
    )
    return {**turn, "event": "complete", "metrics": metrics}


def test_late_start_immutable_completion_and_unfinished_counts(client_for):
    make, db = client_for
    with make() as client:
        body = completion()
        early = report(client, body)
        assert early.status_code == 409 and early.json()["error"]["code"] == "ledger_pending"
        assert client.get(GET).json()["turns"] == []
        for product in ("chat", "claw"):
            assert report(client, {**TURN, "event": "start", "product": product}).status_code == 200
        first = report(client, body)
        assert first.status_code == 200 and first.json()["status"] == "recorded"
        before = client.get(GET).json()
        assert report(client, body).json() == first.json()
        assert report(client, {**TURN, "event": "start"}).status_code == 200
        changed = completion()
        changed["metrics"].update(outcome="failed", outcome_reason="execution_failed")
        conflict = report(client, changed)
        assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "metrics_conflict"
        assert client.get(GET).json() == before
        assert db.execute("SELECT count(*) FROM chat_pc_work_turns").fetchone()[0] == 2
        summary = before["summary"]
        assert summary["turn_count"] == 2 and summary["measured_turn_count"] == 1
        assert summary["outcomes"] == {"completed": 1, "not_finalized": 1}
        assert summary["counters"]["model_input_tokens"] == {
            "average": 42, "max": 42, "observed_turns": 1, "missing_turns": 1,
        }
        assert summary["tools"][0]["tool_id"] == "claw.pc.list_files"
        assert summary["tools"] == summary["timeout_ranking"] == summary["truncation_ranking"]
        assert before["turns"][0]["metrics_status"] == "finalized"
        assert before["turns"][0]["log_id"] == first.json()["log_id"]
        assert before["turns"][0]["metrics"] == body["metrics"]
        assert before["turns"][1]["metrics_status"] == "not_finalized"


@pytest.mark.parametrize("legacy_switch", [None, "false", "typo"])
def test_routes_are_installed_without_the_legacy_switch(client_for, monkeypatch, legacy_switch):
    make, db = client_for
    if legacy_switch is None:
        monkeypatch.delenv(LEGACY_FLAG, raising=False)
    else:
        monkeypatch.setenv(LEGACY_FLAG, legacy_switch)
    with make() as client:
        assert {POST, GET} <= {route.path for route in client.app.routes}
        response = report(client, {**TURN, "event": "start"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "started"
        assert db.execute("SELECT count(*) FROM chat_pc_work_turns").fetchone()[0] == 1


def test_write_requires_fresh_exact_signature_and_read_requires_admin(client_for, monkeypatch):
    make, db = client_for
    start = {**TURN, "event": "start"}
    with make() as admin:
        assert report(admin, start, key=secrets.token_hex(32)).status_code == 401
        assert admin.post(POST, json=start).status_code == 401
        signed = json.dumps(start).encode()
        headers = {"Content-Type": "application/json", **service_proof_headers(KEY, signed)}
        assert admin.post(POST, content=signed + b" ", headers=headers).status_code == 401
        with monkeypatch.context() as m:
            m.setattr("app.b14_service_proof.time.time", lambda: 100000)
            expired = {"Content-Type": "application/json", **service_proof_headers(KEY, signed)}
        assert admin.post(POST, content=signed, headers=expired).status_code == 401
        assert db.execute("SELECT count(*) FROM chat_pc_work_turns").fetchone()[0] == 0
    with make(None) as server:
        assert report(server, start).status_code == 200
        assert server.get(GET, headers=service_proof_headers(KEY, b"")).status_code == 401
    with make(OTHER_OWNER) as member:
        denied = member.get(GET)
        assert denied.status_code == 403 and TURN["subject_ref"] not in denied.text


def test_invalid_signed_content_never_overwrites_or_creates_a_turn(client_for):
    make, db = client_for
    with make() as client:
        start = {**TURN, "event": "start"}
        for field, value in [("subject_ref", "private@example.test"), ("session_ref", "raw"),
                             ("product", "other"), ("event", "unknown"), ("text", "private")]:
            assert report(client, {**start, field: value}).status_code == 422
        assert report(client, start).status_code == 200
        for field, value in [("turn_id", "pcturn_" + "b" * 64), ("outcome", "running"),
                             ("model_calls", 0), ("calls", 3), ("arguments", "private")]:
            body = completion()
            body["metrics"][field] = value
            invalid = report(client, body)
            assert invalid.status_code == 422 and "private" not in invalid.text
        assert db.execute("SELECT pc_work_metrics_json FROM chat_pc_work_turns").fetchone()[0] is None


def test_admin_filters_page_and_rejects_unknown_filters(client_for):
    make, _ = client_for
    with make() as client:
        for key in "ab":
            turn = {**TURN, "event": "start", "subject_ref": "sub_" + key * 32}
            assert report(client, turn).status_code == 200
        assert len(client.get(GET + "?limit=1").json()["turns"]) == 1
        one = client.get(GET, params={"subject_ref": TURN["subject_ref"], "product": "chat"})
        assert one.headers["cache-control"] == "no-store"
        row, = one.json()["turns"]
        assert row["subject_ref"] == TURN["subject_ref"]
        assert client.get(GET, params={"until": "2001-01-01T00:00:00Z"}).json()["turns"] == []
        for query in ("limit=0", "limit=no", "group_by=product", "since=junk", "limit=1&limit=2"):
            assert client.get(GET + "?" + query).status_code == 422


def test_host_composition_writes_a_signed_turn_to_its_migrated_store(tmp_path, monkeypatch):
    from app.local_cpython import build_app

    for name, value in {
        "PADIEM_LOCAL_DEV": "1", "PADIEM_CHAT_LOCAL_DATA_DIR": str(tmp_path),
        "PADIEM_CHAT_RUNTIME_MODE": "mock", "PADIEM_CHAT_AUTH_MODE": "off",
        "PADIEM_CHAT_WEB_PROVIDER": "off", "PADIEM_CHAT_LIVE_ENABLED": "false",
        "PADIEM_CHAT_PUBLIC_BASE_URL": "http://127.0.0.1:8773",
        "PADIEM_CHAT_SESSION_SECRET": secrets.token_hex(32),
        "PADIEM_B14_SERVICE_PROOF_SECRET": KEY,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(LEGACY_FLAG, raising=False)
    app = build_app()
    with TestClient(app) as client:
        assert {POST, GET} <= {route.path for route in app.routes}
        seed_accounts(app.state.account_data_db.connection)
        start = report(client, {**TURN, "event": "start"})
        assert start.status_code == 200 and start.json()["status"] == "started"
        assert report(client, completion()).json()["status"] == "recorded"
        assert client.get(GET).status_code == 401


def test_view_only_role_cannot_read_identifying_turns(client_for):
    make, _ = client_for

    async def role_for(_user):
        return "VIEW_ONLY"

    with make(OTHER_OWNER) as client:
        client.app.state.platform_admin_role_store = SimpleNamespace(role_for=role_for)
        assert report(client, {**TURN, "event": "start"}).status_code == 200
        denied = client.get(GET)
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "pc_work_metrics_forbidden"
        assert TURN["subject_ref"] not in denied.text


def test_limit_that_cannot_be_bound_as_an_integer_is_not_a_database_error(client_for):
    make, _ = client_for
    with make() as client:
        result = client.get(GET, params={"limit": "9" * 40})
        assert result.status_code == 422 and result.json()["error"]["code"] == "invalid_query"


@pytest.mark.parametrize("secret", [None, "too-short"])
def test_unconfigured_receiver_cannot_authorize_a_write(client_for, secret):
    make, db = client_for
    with make(secret=secret) as client:
        response = report(client, {**TURN, "event": "start"})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_service_proof"
        assert db.execute("SELECT COUNT(*) FROM chat_pc_work_turns").fetchone()[0] == 0
