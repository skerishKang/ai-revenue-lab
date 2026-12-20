"""#10034: auth deletion lock release failures are logged and never strand a lock."""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.responses import JSONResponse

from app import account_deletion
from app import persona_key_session
from _support.account_deletion import (
    BASE,
    DELETER_EMAIL,
    CanonicalAuthority,
    _pending_shared_complete_rows,
    build_app,
    call,
    seed_db,
    token_for,
)

BODY = "synthetic-private-failure-marker"
LOGGER = account_deletion._LOG.name
SUBJECT = "sub_abort_lock_fixture"


def _records(caplog):
    return [record for record in caplog.records if record.name == LOGGER]


def _only_entry(caplog, *, stage, exception="RuntimeError"):
    records = _records(caplog)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert entry["event"] == "account_deletion"
    assert entry["stage"] == stage
    assert entry["exception"] == exception
    return entry


def _shared_setup(*, abort_ok=True, remove_fails=False, no_common_delete=False):
    db, accounts = seed_db()
    uid = accounts["deleter"]
    db.conn.execute(
        "UPDATE users SET provider_subject=? WHERE id=?",
        ("shared:" + SUBJECT, uid),
    )
    authority = CanonicalAuthority()
    authority.links.append({
        "product_id": "b62", "product_user_id": uid, "state": "active",
    })
    authority.fail_remove = remove_fails
    if no_common_delete:
        async def remove_without_common(**kwargs):
            authority.links.clear()
            return {
                "removed": True, "remaining_links": 0,
                "common_account_deleted": False,
                "revoked_sessions": 1, "already_deleted": False,
            }

        authority.remove_product_link = remove_without_common
    paths = []

    async def transport(**kwargs):
        path = kwargs["path"]
        paths.append(path)
        if path == "/internal/account-delete/prepare":
            payload = {"ok": True, "prepared": True, "revoked_sessions": 1}
            return SimpleNamespace(status_code=200, json=lambda: payload)
        if path == "/internal/account-delete/abort":
            if abort_ok:
                payload = {"ok": True, "aborted": True}
                return SimpleNamespace(status_code=200, json=lambda: payload)
            return SimpleNamespace(status_code=503, json=lambda: {})
        payload = {"ok": True, "deleted": True}
        return SimpleNamespace(status_code=200, json=lambda: payload)

    app, settings = build_app(
        db, authority=authority, rpc_transport=transport)
    return db, accounts, app, settings, authority, paths


def _delete(app, settings, uid):
    return call(
        app, settings, "POST", "/api/account/delete",
        token=token_for(settings, uid),
        body={"confirm": DELETER_EMAIL}, origin=BASE,
    )


async def test_finally_abort_success_is_silent_and_returns_same_response(monkeypatch, caplog):
    monkeypatch.setattr(
        persona_key_session, "refuse_in_persona_key_session", lambda request: None)
    calls = []

    async def impl(request, *, delete_all_services, bookai_subject_id, preparation):
        preparation["subject_id"] = SUBJECT
        preparation["operation_id"] = "op-1"
        return JSONResponse({"ok": True, "unchanged": True})

    async def abort(request, subject_id, operation_id):
        calls.append((subject_id, operation_id))

    monkeypatch.setattr(account_deletion, "_account_delete_impl", impl)
    monkeypatch.setattr(account_deletion, "_abort_auth_account_deletion", abort)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=None)))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = await account_deletion._account_delete(
            request, delete_all_services=False, bookai_subject_id=None)
    assert response.status_code == 200
    assert json.loads(response.body) == {"ok": True, "unchanged": True}
    assert calls == [(SUBJECT, "op-1")]
    assert _records(caplog) == []


async def test_finally_abort_failure_logs_and_returns_same_response(monkeypatch, caplog):
    monkeypatch.setattr(
        persona_key_session, "refuse_in_persona_key_session", lambda request: None)

    async def impl(request, *, delete_all_services, bookai_subject_id, preparation):
        preparation["subject_id"] = SUBJECT
        preparation["operation_id"] = "op-1"
        return JSONResponse({"ok": True, "unchanged": True})

    async def abort(request, subject_id, operation_id):
        raise RuntimeError(BODY)

    monkeypatch.setattr(account_deletion, "_account_delete_impl", impl)
    monkeypatch.setattr(account_deletion, "_abort_auth_account_deletion", abort)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=None)))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = await account_deletion._account_delete(
            request, delete_all_services=False, bookai_subject_id=None)
    assert response.status_code == 200
    assert json.loads(response.body) == {"ok": True, "unchanged": True}
    entry = _only_entry(caplog, stage="account_delete_abort_auth_lock")
    assert entry["at"].endswith(":abort")


def test_unlink_failure_abort_success_is_silent_and_answers_503(caplog):
    db, accounts, app, settings, _authority, paths = _shared_setup(
        abort_ok=True, remove_fails=True)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _delete(app, settings, accounts["deleter"])
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "shared_account_unlink_failed"
    assert paths == [
        "/internal/account-delete/prepare", "/internal/account-delete/abort",
    ]
    assert _records(caplog) == []
    assert _pending_shared_complete_rows(db) == []


def test_unlink_failure_abort_failure_logs_and_keeps_503_response(caplog):
    db, accounts, app, settings, _authority, paths = _shared_setup(
        abort_ok=False, remove_fails=True)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _delete(app, settings, accounts["deleter"])
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "shared_account_unlink_failed"
    assert paths == [
        "/internal/account-delete/prepare", "/internal/account-delete/abort",
    ]
    entry = _only_entry(
        caplog, stage="shared_unlink_failed_abort_auth_lock",
        exception="AccountDeleteRpcError")
    assert entry["at"].endswith(":_signed_rpc_post")
    assert _pending_shared_complete_rows(db) == []


def test_trailing_prepared_lock_abort_success_is_silent_and_keeps_response(caplog):
    _db, accounts, app, settings, _authority, paths = _shared_setup(
        abort_ok=True, no_common_delete=True)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _delete(app, settings, accounts["deleter"])
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert paths == [
        "/internal/account-delete/prepare", "/internal/account-delete/abort",
        "/internal/account-delete/prepare", "/internal/account-delete/abort",
    ] or paths == [
        "/internal/account-delete/prepare", "/internal/account-delete/abort",
    ]
    assert _records(caplog) == []


def test_trailing_prepared_lock_abort_failure_logs_and_keeps_response(caplog):
    _db, accounts, app, settings, _authority, paths = _shared_setup(
        abort_ok=False, no_common_delete=True)
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        response = _delete(app, settings, accounts["deleter"])
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert "/internal/account-delete/abort" in paths
    entry = _only_entry(
        caplog, stage="account_delete_release_auth_lock",
        exception="AccountDeleteRpcError")
    assert entry["at"].endswith(":_signed_rpc_post")


def test_auth_deletion_lock_lease_expires_after_failed_abort():
    node = shutil.which("node")
    if not node:
        pytest.skip("node runtime unavailable")
    state_path = (
        Path(__file__).resolve().parents[3]
        / "apps" / "padiem-auth" / "state.mjs"
    ).resolve().as_uri()
    script = f"""
import {{ DatabaseSync }} from 'node:sqlite';
import {{ AuthState }} from '{state_path}';
const db = new DatabaseSync(':memory:');
const storage = {{
  sql: {{ exec(query, ...params) {{
    const statement = db.prepare(query);
    if (statement.columns().length) {{
      const rows = statement.all(...params);
      return {{ toArray: () => rows }};
    }}
    statement.run(...params);
    return {{ toArray: () => [] }};
  }} }},
  transactionSync(fn) {{
    db.exec('BEGIN');
    try {{ const out = fn(); db.exec('COMMIT'); return out; }}
    catch (error) {{ db.exec('ROLLBACK'); throw error; }}
  }},
}};
const state = new AuthState({{ storage }});
const first = state.beginAccountDeletion({{ accountId: 'sub_lease', lockToken: 'op-1', now: 1000 }});
const blocked = state.beginAccountDeletion({{ accountId: 'sub_lease', lockToken: 'op-2', now: 1001 }});
const expired = state.beginAccountDeletion({{ accountId: 'sub_lease', lockToken: 'op-2', now: 1301 }});
console.log(JSON.stringify([first, blocked, expired]));
"""
    result = subprocess.run(
        [node, "--input-type=module", "-e", script],
        capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.strip().splitlines()[-1]) == [
        True, False, True,
    ]
