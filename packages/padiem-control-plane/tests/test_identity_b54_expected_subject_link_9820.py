"""#9820 — expected-subject B54 link creation and its rollback.

A shared-login-only user already has an ACTIVE B62 product link for the
pair (product user, canonical subject). The creation below binds that
same pair to the B54 product inside one storage transaction. It never
mints a canonical subject, never rebinds a mismatched pair, and never
reactivates a revoked link. Deactivation revokes only that product's
link and sessions.
"""

from __future__ import annotations

import base64
import importlib.util
import sqlite3
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from identity_authority_durable import CloudflareCanonicalIdentityAuthorityStore
from padiem_control_plane.contracts import (
    CanonicalSubjectRef,
    ControlPlaneContractError,
    IdentityLinkState,
    SubjectType,
)

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
LOOKUP_KEY_BYTES = b"I" * 32
B62 = "b62"
B54 = "b54-padiem-claw"
USER = "usr_" + "1" * 32
OTHER_USER = "usr_" + "9" * 32
PROVIDER_SUBJECT = "google-provider-subject-sensitive-123"


class FakeCursor:
    def __init__(self, rows):
        self._rows = rows

    def toArray(self):
        return list(self._rows)


class FakeSql:
    def __init__(self, connection):
        self._connection = connection

    def exec(self, statement, *args):
        cursor = self._connection.execute(statement, args)
        if cursor.description is not None:
            columns = [item[0] for item in cursor.description]
            rows = [dict(zip(columns, row, strict=True)) for row in cursor.fetchall()]
            return FakeCursor(rows)
        return FakeCursor([])


class FakeStorage:
    def __init__(self):
        self.connection = sqlite3.connect(":memory:", isolation_level=None)
        self.sql = FakeSql(self.connection)

    def transactionSync(self, operation):
        self.connection.execute("BEGIN IMMEDIATE")
        try:
            result = operation()
        except Exception:
            self.connection.execute("ROLLBACK")
            raise
        self.connection.execute("COMMIT")
        return result

    def count(self, table):
        return int(self.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0])


class TokenSource:
    def __init__(self):
        self.count = 0

    def __call__(self, bytes_count):
        self.count += 1
        return f"{self.count:0{bytes_count * 2}x}"[-bytes_count * 2:]


def fixture():
    storage = FakeStorage()
    store = CloudflareCanonicalIdentityAuthorityStore(
        storage,
        lookup_key=LOOKUP_KEY_BYTES,
        allowed_product_ids=frozenset({B62, B54}),
        random_hex=TokenSource(),
    )
    return store, storage


def seed_b62_link(store, *, user=USER, provider="google",
                  provider_subject=PROVIDER_SUBJECT):
    return store.resolve_or_create_product_link(
        product_id=B62, product_user_id=user, auth_provider=provider,
        provider_subject=provider_subject, now=NOW)


def create_b54(store, subject, *, user=USER, provider="google"):
    return store.resolve_or_create_product_link_for_subject(
        product_id=B54, source_product_id=B62, product_user_id=user,
        canonical_subject_id=subject, auth_provider=provider, now=NOW)


def code_of(excinfo):
    return excinfo.value.code


def test_create_for_subject_binds_the_existing_pair_idempotently():
    store, storage = fixture()
    seeded = seed_b62_link(store)
    created = create_b54(store, seeded.canonical_subject_id)
    assert created.product_id == B54
    assert created.product_user_id == USER
    assert created.canonical_subject_id == seeded.canonical_subject_id
    assert created.state is IdentityLinkState.ACTIVE
    again = create_b54(store, seeded.canonical_subject_id)
    assert again.canonical_subject_id == seeded.canonical_subject_id
    assert storage.count("canonical_identity_subject") == 1
    assert storage.count("canonical_product_identity_link") == 2
    session = store.establish_auth_session(
        product_id=B54,
        subject=CanonicalSubjectRef(SubjectType.USER, seeded.canonical_subject_id),
        authenticated_at=NOW, not_after=NOW + timedelta(hours=1), now=NOW)
    assert session.product_id == B54


def test_create_for_subject_requires_the_active_source_pair():
    store, storage = fixture()
    seeded = seed_b62_link(store)
    with pytest.raises(ControlPlaneContractError) as missing_subject:
        create_b54(store, "sub_" + "9" * 32)
    assert code_of(missing_subject) == "canonical_subject_not_found"
    with pytest.raises(ControlPlaneContractError) as wrong_user:
        create_b54(store, seeded.canonical_subject_id, user=OTHER_USER)
    assert code_of(wrong_user) == "identity_rebind_forbidden"
    assert storage.count("canonical_product_identity_link") == 1


def test_create_for_subject_refuses_provider_mismatch_without_new_subject():
    store, storage = fixture()
    seeded = seed_b62_link(store)
    with pytest.raises(ControlPlaneContractError) as mismatch:
        create_b54(store, seeded.canonical_subject_id, provider="password")
    assert code_of(mismatch) == "identity_provider_mismatch"
    with pytest.raises(ControlPlaneContractError) as unknown:
        create_b54(store, seeded.canonical_subject_id, provider="shared")
    assert code_of(unknown) == "unsupported_identity_provider"
    assert storage.count("canonical_identity_subject") == 1
    assert storage.count("canonical_product_identity_link") == 1


def test_create_for_subject_refuses_existing_conflicting_b54_links():
    store, storage = fixture()
    seeded = seed_b62_link(store)
    store.resolve_or_create_product_link(
        product_id=B54, product_user_id=USER, auth_provider="google",
        provider_subject="google-other-subject-sensitive-456", now=NOW)
    with pytest.raises(ControlPlaneContractError) as by_user:
        create_b54(store, seeded.canonical_subject_id)
    assert code_of(by_user) == "identity_rebind_forbidden"

    store, storage = fixture()
    seeded = seed_b62_link(store)
    store.resolve_or_create_product_link(
        product_id=B54, product_user_id=OTHER_USER, auth_provider="google",
        provider_subject=PROVIDER_SUBJECT, now=NOW)
    with pytest.raises(ControlPlaneContractError) as by_subject:
        create_b54(store, seeded.canonical_subject_id)
    assert code_of(by_subject) == "identity_rebind_forbidden"
    assert storage.count("canonical_product_identity_link") == 2


def test_deactivate_revokes_only_that_product_and_never_reactivates():
    store, storage = fixture()
    seeded = seed_b62_link(store)
    create_b54(store, seeded.canonical_subject_id)
    subject = CanonicalSubjectRef(SubjectType.USER, seeded.canonical_subject_id)
    for product in (B62, B54):
        store.establish_auth_session(
            product_id=product, subject=subject,
            authenticated_at=NOW, not_after=NOW + timedelta(hours=1), now=NOW)
    link, revoked = store.deactivate_product_link(
        product_id=B54, product_user_id=USER,
        canonical_subject_id=seeded.canonical_subject_id, now=NOW)
    assert link.state is IdentityLinkState.REVOKED
    assert revoked == 1
    b62_session = store.resolve_current_auth_session_for_product_user(
        product_id=B62, product_user_id=USER, now=NOW)
    assert b62_session.product_id == B62
    with pytest.raises(ControlPlaneContractError) as gone:
        store.resolve_current_auth_session_for_product_user(
            product_id=B54, product_user_id=USER, now=NOW)
    assert code_of(gone) == "canonical_product_identity_link_not_active"
    again, revoked_again = store.deactivate_product_link(
        product_id=B54, product_user_id=USER,
        canonical_subject_id=seeded.canonical_subject_id, now=NOW)
    assert again.state is IdentityLinkState.REVOKED
    assert revoked_again == 0
    with pytest.raises(ControlPlaneContractError) as refused:
        create_b54(store, seeded.canonical_subject_id)
    assert code_of(refused) == "canonical_product_identity_link_not_active"
    assert storage.count("canonical_product_identity_link") == 2


# --- Worker RPC ingress ----------------------------------------------------


class _FakeResponse:
    def __init__(self, body="", *, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}


class _FakeEntrypoint:
    def __init__(self, ctx=None, env=None):
        self.ctx = ctx
        self.env = env


_workers = types.ModuleType("workers")
_workers.Response = _FakeResponse
_workers.WorkerEntrypoint = _FakeEntrypoint
_workers.DurableObject = _FakeEntrypoint
sys.modules.setdefault("workers", _workers)

_worker_path = Path(__file__).resolve().parents[1] / "identity_authority_worker.py"
_worker_spec = importlib.util.spec_from_file_location(
    "padiem_identity_authority_worker_9820_test", _worker_path)
assert _worker_spec is not None and _worker_spec.loader is not None
_worker_mod = importlib.util.module_from_spec(_worker_spec)
sys.modules[_worker_spec.name] = _worker_mod
_worker_spec.loader.exec_module(_worker_mod)


def _do_rpc(store):
    do = _worker_mod.CanonicalIdentityDurableObject.__new__(
        _worker_mod.CanonicalIdentityDurableObject)
    do._store = store
    return do


def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_worker_rpc_creates_for_subject_with_closed_keys():
    store, _storage = fixture()
    seeded = seed_b62_link(store)
    do = _do_rpc(store)
    payload = {
        "product_id": B54, "source_product_id": B62,
        "product_user_id": USER,
        "canonical_subject_id": seeded.canonical_subject_id,
        "auth_provider": "google",
    }
    result = _run(do.resolve_or_create_product_link_for_subject(payload))
    assert result["ok"] is True
    assert result["link"]["product_id"] == B54
    assert result["link"]["state"] == "active"
    rejected = _run(do.resolve_or_create_product_link_for_subject(
        {**payload, "provider_subject": "caller-named"}))
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "invalid_identity_authority_rpc"


def test_worker_rpc_deactivates_with_closed_keys():
    store, _storage = fixture()
    seeded = seed_b62_link(store)
    create_b54(store, seeded.canonical_subject_id)
    do = _do_rpc(store)
    result = _run(do.deactivate_product_link({
        "product_id": B54, "product_user_id": USER,
        "canonical_subject_id": seeded.canonical_subject_id}))
    assert result["ok"] is True
    assert result["link"]["state"] == "revoked"
    assert result["revoked_sessions"] == 0
    rejected = _run(do.deactivate_product_link({
        "product_id": B54, "product_user_id": USER,
        "canonical_subject_id": seeded.canonical_subject_id, "now": "x"}))
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "invalid_identity_authority_rpc"


def test_worker_facade_forwards_both_methods():
    calls = []

    class Stub:
        async def resolve_or_create_product_link_for_subject(self, payload):
            calls.append(("create", dict(payload)))
            return {"ok": True, "link": {}}

        async def deactivate_product_link(self, payload):
            calls.append(("deactivate", dict(payload)))
            return {"ok": True, "link": {}, "revoked_sessions": 0}

    class Namespace:
        def idFromName(self, _name):
            return "object-id"

        def get(self, _object_id):
            return Stub()

    facade = _worker_mod.Default.__new__(_worker_mod.Default)
    facade.env = types.SimpleNamespace(CONTROL_PLANE_IDENTITY=Namespace())
    created = _run(facade.resolve_or_create_product_link_for_subject({"a": 1}))
    deactivated = _run(facade.deactivate_product_link({"b": 2}))
    assert created == {"ok": True, "link": {}}
    assert deactivated["revoked_sessions"] == 0
    assert calls == [("create", {"a": 1}), ("deactivate", {"b": 2})]
