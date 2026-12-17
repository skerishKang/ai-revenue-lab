"""#4139 private Identity DO owner-consent RPC, default-off and canonical-session tests."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import sqlite3
from types import SimpleNamespace

import pytest

from canonical_connector_enrollment_consent_rpc import CanonicalIdentityEnrollmentConsentRPC
from canonical_connector_enrollment_durable import IdentityDurableConnectorEnrollmentRecords
from identity_authority_durable import (
    CloudflareCanonicalIdentityAuthorityStore,
    decode_identity_lookup_key,
)
from padiem_control_plane.auth_sessions import AuthSessionSnapshot, AuthSessionState
from padiem_control_plane.contracts import CanonicalSubjectRef, ControlPlaneContractError, SubjectType
from padiem_control_plane.padiem_connector_enrollment import ConnectorEnrollmentConsent
from padiem_control_plane.tenants import (
    TenantMembership,
    TenantMembershipRole,
    TenantMembershipState,
)

NOW = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(hours=1)
PRODUCT = "b54-padiem-claw"
SUBJECT = "sub.canonical.owner"
SESSION_ID = "session.owner.canonical"
TENANT = "tenant_" + "a" * 32
DEVICE = "device.windows.owner"


class Cursor:
    def __init__(self, rows):
        self.rows = rows
    def toArray(self):
        return self.rows


class Sql:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.calls = []
    def exec(self, query, *args):
        self.calls.append(query)
        cursor = self.db.execute(query, args)
        if cursor.description:
            names = [c[0] for c in cursor.description]
            return Cursor([dict(zip(names, row, strict=True)) for row in cursor.fetchall()])
        return Cursor([])


class Storage:
    def __init__(self):
        self.sql = Sql()
    def transactionSync(self, fn):
        self.sql.db.execute("BEGIN IMMEDIATE")
        try:
            result = fn()
            self.sql.db.execute("COMMIT")
            return result
        except Exception:
            self.sql.db.execute("ROLLBACK")
            raise


class Canonical:
    def __init__(self):
        self.role = "owner"
        self.session = AuthSessionSnapshot(
            session_id=SESSION_ID, product_id=PRODUCT,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
            issued_at=NOW-timedelta(days=1), expires_at=NOW+timedelta(days=30),
            state=AuthSessionState.ACTIVE, tenant_id=TENANT,
        )
    def resolve_auth_session(self, *, session_id):
        if session_id != SESSION_ID:
            raise ControlPlaneContractError("canonical_auth_session_not_found", "no session")
        return self.session
    def resolve_active_tenant_membership(self, *, tenant_id, canonical_subject_id, now):
        if tenant_id != TENANT or canonical_subject_id != SUBJECT or not self.session.is_active(now=now):
            raise ControlPlaneContractError("canonical_tenant_membership_inactive", "no active membership")
        return TenantMembership(
            tenant_id=tenant_id,
            canonical_subject_id=canonical_subject_id,
            state=TenantMembershipState.ACTIVE,
            created_at=NOW - timedelta(days=1),
            role=TenantMembershipRole(self.role),
        )


def harness(*, enabled=True, scope_approved=True, schema_installed=True, schema_created=True):
    storage = Storage()
    canonical = Canonical()
    # Existing canonical Identity DO store creates its pre-existing schema.
    # Test-only local SQLite harness: NOT production migration.
    # Seed only the already-existing shared context row; the test must not
    # create a B54 product-local context or alter the canonical owner identity.
    storage.sql.exec(
        "CREATE TABLE canonical_connector_context (product_id TEXT NOT NULL, "
        "subject_id TEXT NOT NULL, actor_ref TEXT NOT NULL UNIQUE, "
        "account_ref TEXT NOT NULL UNIQUE, workspace_ref TEXT NOT NULL UNIQUE, "
        "created_at TEXT NOT NULL, PRIMARY KEY(product_id, subject_id))"
    )
    storage.sql.exec(
        "INSERT INTO canonical_connector_context "
        "(product_id,subject_id,actor_ref,account_ref,workspace_ref,created_at) "
        "VALUES (?,?,?,?,?,?)",
        "b62", SUBJECT, "actor.shared.test", "account.shared.test",
        "workspace.shared.test", NOW.isoformat(),
    )
    # The code under test reads the same established legacy context row.
    records = IdentityDurableConnectorEnrollmentRecords(storage=storage, session_reader=canonical)
    if schema_created:
        records.install_schema()
    env = SimpleNamespace(
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_RPC_ENABLED="true" if enabled else "false",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCOPE_APPROVED="true" if scope_approved else "false",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALLED="true" if schema_installed else "false",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALL_ENABLED="false",
    )
    class Harness(CanonicalIdentityEnrollmentConsentRPC):
        def __init__(self):
            self.env = env
            self._store = canonical
            self._storage = storage
            self._connector_enrollment_records = records
    fake = Harness()
    return fake, records, canonical, storage


def call(method, fake, payload):
    return asyncio.run(getattr(fake, method)(payload))


def grant_payload(**changes):
    value = {
        "session_id": SESSION_ID, "device_id": DEVICE,
        "confirmed": True, "confirmation_version": "pc-enrollment-consent-v1",
    }
    value.update(changes)
    return value


def revoke_payload(consent_id, **changes):
    value = {
        "session_id": SESSION_ID, "consent_id": consent_id,
        "confirmed": True, "confirmation_version": "pc-enrollment-consent-v1",
    }
    value.update(changes)
    return value


def test_consent_rpc_is_default_off_and_closed_fields():
    fake, records, canonical, _ = harness(enabled=False)
    result = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert result["ok"] is False and result["error"]["code"] == "connector_enrollment_rpc_disabled"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=NOW) is None

    fake.env.CONTROL_PLANE_CONNECTOR_ENROLLMENT_RPC_ENABLED = "true"
    result = call("grant_connector_enrollment_consent", fake, {**grant_payload(), "owner_subject_id": "forged"})
    assert result["ok"] is False and result["error"]["code"] == "invalid_identity_authority_rpc"


@pytest.mark.parametrize("changes", [
    {"confirmed": False},
    {"confirmed": "true"},
    {"confirmation_version": "old"},
])
def test_grant_requires_exact_explicit_confirmation_contract(changes):
    fake, records, _, _ = harness()
    result = call("grant_connector_enrollment_consent", fake, grant_payload(**changes))
    assert result["ok"] is False
    assert result["error"]["code"] == "connector_enrollment_explicit_consent_required"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=NOW) is None


def test_grant_and_withdraw_are_canonical_owner_scoped_and_idempotently_refused():
    fake, records, canonical, _ = harness()
    grant = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert grant["ok"] is True
    consent = grant["consent"]
    observed = datetime.now(timezone.utc) + timedelta(seconds=1)
    assert consent["device_id"] == DEVICE
    assert consent["dispatch_authorized"] is False and consent["grants_write"] is False
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=observed) is not None

    # A different user/session cannot grant or revoke this owner's consent.
    canonical.session = AuthSessionSnapshot(
        session_id=SESSION_ID, product_id=PRODUCT,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id="sub.other"),
        issued_at=NOW-timedelta(days=1), expires_at=NOW+timedelta(days=30),
        state=AuthSessionState.ACTIVE, tenant_id=TENANT,
    )
    denied = call("revoke_connector_enrollment_consent", fake, revoke_payload(consent["consent_id"]))
    assert denied["ok"] is False
    assert records.current_consent(consent_id=consent["consent_id"], now=NOW).withdrawn_at is None

    canonical.session = AuthSessionSnapshot(
        session_id=SESSION_ID, product_id=PRODUCT,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
        issued_at=NOW-timedelta(days=1), expires_at=NOW+timedelta(days=30),
        state=AuthSessionState.ACTIVE, tenant_id=TENANT,
    )
    revoked = call("revoke_connector_enrollment_consent", fake, revoke_payload(consent["consent_id"]))
    assert revoked["ok"] is True
    assert revoked["consent"]["dispatch_authorized"] is False
    observed = datetime.now(timezone.utc) + timedelta(seconds=1)
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=observed) is None
    again = call("revoke_connector_enrollment_consent", fake, revoke_payload(consent["consent_id"]))
    assert again["ok"] is False


def test_invalid_or_inactive_canonical_session_never_grants():
    fake, records, canonical, _ = harness()
    canonical.session = AuthSessionSnapshot(
        session_id=SESSION_ID, product_id=PRODUCT,
        subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=SUBJECT),
        issued_at=NOW-timedelta(days=1), expires_at=NOW+timedelta(days=30),
        state=AuthSessionState.REVOKED, tenant_id=TENANT,
    )
    result = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert result["ok"] is False
    assert result["error"]["code"] == "connector_enrollment_consent_session_denied"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=NOW) is None


def test_b62_owner_scope_resolution_admits_the_chat_session():
    # 2026-11-04 브리지 리뷰: product_id="b62" 세션도 소유자 세션이면
    # owner-scope 조회가 성공한다(같은 canonical subject·tenant).
    fake, _, canonical, _ = harness()
    canonical.session = replace(canonical.session, product_id="b62")
    result = call("resolve_connector_owner_scope", fake, {"session_id": SESSION_ID})
    assert result["ok"] is True
    assert result["scope"]["account_ref"] == "account.shared.test"
    assert result["scope"]["owner_subject_id"] == SUBJECT


def test_no_shared_scope_row_never_mints_a_scope_or_consent():
    fake, records, _, storage = harness()
    storage.sql.db.execute("DELETE FROM canonical_connector_context")
    result = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert result["ok"] is False
    assert result["error"]["code"] == "canonical_scope_not_established"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=NOW) is None


def test_schema_install_rpc_is_separate_and_disabled_by_default():
    fake, _, _, storage = harness(schema_installed=False, schema_created=False)
    fake.env.CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALL_ENABLED = "false"
    result = call("install_connector_enrollment_schema", fake, {"migration_id": "connector-enrollment-v1"})
    assert result["ok"] is False and result["error"]["code"] == "connector_enrollment_schema_install_disabled"
    fake.env.CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALL_ENABLED = "true"
    result = call("install_connector_enrollment_schema", fake, {"migration_id": "wrong"})
    assert result["ok"] is False
    result = call("install_connector_enrollment_schema", fake, {"migration_id": "connector-enrollment-v1"})
    assert result["ok"] is True
    tables = {row[0] for row in storage.sql.db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "canonical_connector_enrollment_consent" in tables
    assert "canonical_connector_enrollment_session_binding" in tables

def test_current_consent_challenge_binding_and_redeem_authorization_are_connected():
    fake, records, canonical, _ = harness()
    grant = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert grant["ok"] is True
    consent_id = grant["consent"]["consent_id"]

    current = call("resolve_connector_enrollment_consent_for_device", fake, {
        "session_id": SESSION_ID, "device_id": DEVICE,
    })
    assert current["ok"] is True
    assert current["consent"]["consent_id"] == consent_id
    assert current["consent"]["owner_subject_id"] == SUBJECT

    expiry = (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
    challenge_id = "pairing." + "f"*32
    bound = call("bind_connector_enrollment_challenge", fake, {
        "session_id": SESSION_ID, "challenge_id": challenge_id, "expires_at": expiry,
    })
    assert bound["ok"] is True
    assert bound["binding"]["session_id_bound"] is True
    assert bound["binding"]["raw_session_id_returned"] is False

    authorized = call("authorize_connector_enrollment_redeem", fake, {
        "challenge_id": challenge_id, "consent_id": consent_id,
        "device_id": DEVICE, "owner_ref": SUBJECT,
        "account_ref": "account.shared.test", "workspace_ref": "workspace.shared.test",
    })
    assert authorized["ok"] is True
    assert authorized["authorization"]["dispatch_authorized"] is False
    assert authorized["authorization"]["grants_read"] is False
    assert authorized["authorization"]["grants_write"] is False

    records.withdraw_preverified_consent(
        consent_id=consent_id, owner_subject_id=SUBJECT, now=datetime.now(timezone.utc),
    )
    refused = call("authorize_connector_enrollment_redeem", fake, {
        "challenge_id": challenge_id, "consent_id": consent_id,
        "device_id": DEVICE, "owner_ref": SUBJECT,
        "account_ref": "account.shared.test", "workspace_ref": "workspace.shared.test",
    })
    assert refused["ok"] is False
    assert refused["error"]["code"] == "enrollment_consent_withdrawn"


def test_current_consent_and_authorization_rpc_reject_extra_or_cross_owner_fields():
    fake, _, _, _ = harness()
    grant = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert grant["ok"] is True
    consent_id = grant["consent"]["consent_id"]
    wrong = call("resolve_connector_enrollment_consent_for_device", fake, {
        "session_id": SESSION_ID, "device_id": DEVICE, "owner_subject_id": SUBJECT,
    })
    assert wrong["ok"] is False and wrong["error"]["code"] == "invalid_identity_authority_rpc"
    expires = (datetime.now(timezone.utc)+timedelta(minutes=5)).isoformat()
    challenge_id = "pairing."+"e"*32
    assert call("bind_connector_enrollment_challenge", fake, {
        "session_id": SESSION_ID, "challenge_id": challenge_id, "expires_at": expires,
    })["ok"] is True
    denied = call("authorize_connector_enrollment_redeem", fake, {
        "challenge_id": challenge_id, "consent_id": consent_id, "device_id": DEVICE,
        "owner_ref": "sub.other", "account_ref": "account.shared.test",
        "workspace_ref": "workspace.shared.test",
    })
    assert denied["ok"] is False
    assert denied["error"]["code"] == "enrollment_consent_withdrawn"


@pytest.mark.parametrize("source_product", [
    "b66", "b66-padiem-quote", "padiem-engine",
])
def test_product_session_cannot_bypass_canonical_shared_pc_owner_guard(source_product):
    fake, records, canonical, _ = harness()
    canonical.session = replace(canonical.session, product_id=source_product)
    response = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert response["ok"] is False
    assert response["error"]["code"] == "connector_enrollment_consent_session_denied"
    assert records.current_for_device(
        owner_subject_id=SUBJECT, device_id=DEVICE, now=datetime.now(timezone.utc),
    ) is None


def test_non_owner_tenant_member_cannot_grant_or_revoke_pc_consent():
    fake, records, canonical, _ = harness()
    canonical.role = "operator"
    result = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert result["ok"] is False
    assert result["error"]["code"] == "connector_enrollment_owner_required"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=datetime.now(timezone.utc)) is None

    canonical.role = "owner"
    grant = call("grant_connector_enrollment_consent", fake, grant_payload())
    assert grant["ok"] is True
    canonical.role = "approver"
    denied = call("revoke_connector_enrollment_consent", fake, revoke_payload(grant["consent"]["consent_id"]))
    assert denied["ok"] is False
    assert records.current_consent(
        consent_id=grant["consent"]["consent_id"], now=datetime.now(timezone.utc)
    ).withdrawn_at is None




def test_resolve_connector_owner_scope_names_only_the_session_owner():
    # 2026-11-04: the scope response carries the calling session's own
    # canonical subject id so the Chat side can join the ownership map on the
    # usr_… axis. A foreign session id resolves nothing, so no other user's
    # subject can ever appear in this response.
    fake, records, canonical, storage = harness()
    result = call("resolve_connector_owner_scope", fake, {"session_id": SESSION_ID})
    assert result["ok"] is True
    scope = result["scope"]
    assert scope["owner_subject_id"] == SUBJECT
    # Backward compatible: the established fields keep their reviewed values.
    assert scope["account_ref"] == "account.shared.test"
    assert scope["workspace_ref"] == "workspace.shared.test"


def _real_authority_harness():
    """A harness whose session, tenant and membership reads are real SQL."""

    storage = Storage()
    store = CloudflareCanonicalIdentityAuthorityStore(
        storage,
        lookup_key=b"I" * 32,
        allowed_product_ids=frozenset({"b62", "b54-padiem-claw"}),
    )
    link = store.resolve_or_create_product_link(
        product_id="b62",
        product_user_id="usr_real_owner",
        auth_provider="google",
        provider_subject="ps-real-owner",
        now=NOW,
    )
    tenant = store.create_tenant(now=NOW)
    store.assign_tenant_membership(
        tenant_id=tenant.tenant_id,
        canonical_subject_id=link.canonical_subject_id,
        now=NOW,
        role="owner",
    )
    session = store.establish_auth_session(
        product_id="b62",
        subject=CanonicalSubjectRef(
            subject_type=SubjectType.USER, subject_id=link.canonical_subject_id
        ),
        authenticated_at=NOW - timedelta(days=1),
        not_after=NOW + timedelta(days=365),
        now=NOW,
    )
    storage.sql.exec(
        "CREATE TABLE canonical_connector_context (product_id TEXT NOT NULL, "
        "subject_id TEXT NOT NULL, actor_ref TEXT NOT NULL UNIQUE, "
        "account_ref TEXT NOT NULL UNIQUE, workspace_ref TEXT NOT NULL UNIQUE, "
        "created_at TEXT NOT NULL, PRIMARY KEY(product_id, subject_id))"
    )
    storage.sql.exec(
        "INSERT INTO canonical_connector_context "
        "(product_id,subject_id,actor_ref,account_ref,workspace_ref,created_at) "
        "VALUES (?,?,?,?,?,?)",
        "b62",
        link.canonical_subject_id,
        "actor.real.test",
        "account.real.test",
        "workspace.real.test",
        NOW.isoformat(),
    )
    env = SimpleNamespace(
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_RPC_ENABLED="true",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCOPE_APPROVED="true",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALLED="true",
        CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALL_ENABLED="false",
    )

    class Harness(CanonicalIdentityEnrollmentConsentRPC):
        def __init__(self):
            self.env = env
            self._store = store
            self._storage = storage

    return Harness(), storage, session, link.canonical_subject_id


def test_owner_scope_read_reuses_the_verified_membership_and_one_payload():
    """The owner-scope read is five indexed reads and the same response dict.

    The owner check already resolved the tenant, subject and membership rows; the
    scope read must consume that verified membership instead of re-resolving the
    same three rows, and the response shape must not change.
    """

    fake, storage, session, subject_id = _real_authority_harness()
    before = len(storage.sql.calls)

    result = call("resolve_connector_owner_scope", fake, {"session_id": session.session_id})

    executed = storage.sql.calls[before:]
    assert len(executed) == 5
    expected = {
        "ok": True,
        "scope": {
            "account_ref": "account.real.test",
            "workspace_ref": "workspace.real.test",
            "owner_subject_id": subject_id,
        },
    }
    assert json.dumps(result, sort_keys=True) == json.dumps(expected, sort_keys=True)


def test_the_android_ui_version_is_granted_and_revoked_by_the_authority():
    """#7732: the Android app's consent version is in the server's single
    accepted list, so the authority grants and revokes with it exactly as it
    does with the PC version."""
    fake, records, _canonical, _storage = harness()
    grant = call("grant_connector_enrollment_consent", fake, grant_payload(
        confirmation_version="android-enrollment-consent-v1"))
    assert grant["ok"] is True
    observed = datetime.now(timezone.utc) + timedelta(seconds=1)
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=observed) is not None

    revoke = call("revoke_connector_enrollment_consent", fake, revoke_payload(
        grant["consent"]["consent_id"], confirmation_version="android-enrollment-consent-v1"))
    assert revoke["ok"] is True


@pytest.mark.parametrize("version", [
    "android-enrollment-consent-v0",
    "android-enrollment-consent-v2",
    "Android-Enrollment-Consent-V1",
    "android_enrollment_consent_v1",
    "pc-enrollment-consent-v0",
])
def test_a_version_outside_the_accepted_list_stays_refused(version):
    """#7732: an older, newer or differently written version is refused before
    any consent is recorded; the list is not widened to "any version"."""
    fake, records, _canonical, _storage = harness()
    grant = call("grant_connector_enrollment_consent", fake, grant_payload(confirmation_version=version))
    assert grant["ok"] is False
    assert grant["error"]["code"] == "connector_enrollment_explicit_consent_required"
    assert records.current_for_device(owner_subject_id=SUBJECT, device_id=DEVICE, now=NOW) is None

    revoke = call("revoke_connector_enrollment_consent", fake, revoke_payload(
        "consent.none", confirmation_version=version))
    assert revoke["ok"] is False
    assert revoke["error"]["code"] == "connector_enrollment_explicit_consent_required"


def test_the_accepted_ui_consent_version_list_is_the_pc_and_android_versions():
    """#7732: one place owns the accepted UI versions — one per UI that shows
    its own reviewed consent wording."""
    from padiem_control_plane.padiem_connector_enrollment import (
        CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION,
        CONNECTOR_ENROLLMENT_PC_UI_CONSENT_VERSION,
        CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS,
    )
    assert CONNECTOR_ENROLLMENT_UI_CONSENT_VERSIONS == frozenset({
        CONNECTOR_ENROLLMENT_PC_UI_CONSENT_VERSION,
        CONNECTOR_ENROLLMENT_ANDROID_UI_CONSENT_VERSION,
    })
