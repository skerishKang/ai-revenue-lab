"""Shared in-process canonical harness for #9758 phone enrollment tests.

Runs the REAL canonical code on in-memory SQLite — no fabricated rules:

* Identity side: the canonical Identity DO consent RPC
  (``CanonicalIdentityEnrollmentConsentRPC``) over
  ``IdentityDurableConnectorEnrollmentRecords`` (consent rows, challenge
  session bindings, single current consent per owner+device).
* Broker side: the canonical Broker DO runtime + pairing RPC mixin
  (``LocalAgentBrokerDurableRuntime`` + ``CanonicalBrokerPairingRPC``) with a
  real ``DurableBrokerPairingAuthority`` schema: one-time 300 s challenges,
  owner/account/workspace/device binding, per-device credential binding,
  revoke, owner-scoped device directory and device session open.
* Chat side: the real service-binding clients
  (``CloudflareControlPlaneIdentityAuthority``,
  ``CloudflareCanonicalBrokerPairingClient``), the real
  ``CanonicalConnectorEnrollmentAsyncHost`` through
  ``CanonicalPhoneEnrollmentCompletion``, and the real route handlers.

Only the SQLite cursor/storage shim and the two SQL schema seeds are test
code; every rule under test is the production implementation.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
_CHAT_ROOT = REPO_ROOT / "apps" / "padiem-chat"
_CONTROL_PLANE_ROOT = REPO_ROOT / "packages" / "padiem-control-plane"
for _path in (str(_CONTROL_PLANE_ROOT), str(_CHAT_ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from starlette.requests import Request  # noqa: E402

from app.canonical_connector_enrollment_async_host import (  # noqa: E402
    CanonicalConnectorEnrollmentAsyncHost,
)
from app.connector_phone_enrollment import (  # noqa: E402
    CanonicalPhoneEnrollmentCompletion,
)
from app.control_plane_broker_pairing_client import (  # noqa: E402
    CloudflareCanonicalBrokerPairingClient,
)
from app.control_plane_identity_worker import (  # noqa: E402
    CloudflareControlPlaneIdentityAuthority,
)
from canonical_broker_pairing_rpc import CanonicalBrokerPairingRPC  # noqa: E402
from canonical_connector_enrollment_consent_rpc import (  # noqa: E402
    CanonicalIdentityEnrollmentConsentRPC,
)
from canonical_connector_enrollment_durable import (  # noqa: E402
    IdentityDurableConnectorEnrollmentRecords,
)
from local_agent_broker_durable_runtime import LocalAgentBrokerDurableRuntime  # noqa: E402
from padiem_control_plane.auth_sessions import (  # noqa: E402
    AuthSessionSnapshot,
    AuthSessionState,
)
from padiem_control_plane.contracts import (  # noqa: E402
    CanonicalSubjectRef,
    ControlPlaneContractError,
    SubjectType,
)
from padiem_control_plane.tenants import (  # noqa: E402
    TenantMembership,
    TenantMembershipRole,
    TenantMembershipState,
)

PRODUCT = "b54-padiem-claw"
TENANT = "tenant_" + "c" * 32
AUTHORITY_REF = "control-plane.local-agent-broker.phone9758.test.v1"
BROKER_PEPPER = "phone9758-broker-pepper-0123456789"
PAIRING_MIGRATION = "canonical-broker-pairing-v1"
ANDROID_CONSENT_VERSION = "android-enrollment-consent-v1"

OWNER_A = {
    "subject": "sub.phone.owner.a",
    "session": "session.phone.owner.a",
    "product_user": "usr_phone_owner_a",
    "account": "account.phone.a",
    "workspace": "workspace.phone.a",
}
OWNER_B = {
    "subject": "sub.phone.owner.b",
    "session": "session.phone.owner.b",
    "product_user": "usr_phone_owner_b",
    "account": "account.phone.b",
    "workspace": "workspace.phone.b",
}
DEVICE = "device.android.9758"
OTHER_DEVICE = "device.android.other.9758"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


class _Cursor:
    def __init__(self, cursor: sqlite3.Cursor) -> None:
        self._cursor = cursor
        self.rowsWritten = cursor.rowcount if cursor.rowcount >= 0 else 0

    def toArray(self) -> list[dict[str, Any]]:
        if self._cursor.description is None:
            return []
        names = [column[0] for column in self._cursor.description]
        return [dict(zip(names, row, strict=True)) for row in self._cursor.fetchall()]


class _Sql:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def exec(self, statement: str, *args: Any) -> _Cursor:
        return _Cursor(self._connection.execute(statement, args))


class _Storage:
    """Minimal Durable Object SQLite storage shape (sql + transactionSync)."""

    def __init__(self) -> None:
        self.sql = _Sql(sqlite3.connect(":memory:", isolation_level=None))

    def transactionSync(self, operation: Any) -> Any:
        self.sql._connection.execute("BEGIN IMMEDIATE")
        try:
            result = operation()
            self.sql._connection.execute("COMMIT")
            return result
        except Exception:
            self.sql._connection.execute("ROLLBACK")
            raise


class _Sessions:
    """Canonical auth-session + tenant membership reader for the Identity DO."""

    def __init__(self) -> None:
        self._sessions: dict[str, AuthSessionSnapshot] = {}
        self._subjects: dict[str, dict[str, str]] = {}
        for owner in (OWNER_A, OWNER_B):
            self.add_owner(owner)

    def add_owner(self, owner: dict[str, str]) -> None:
        now = _utc_now()
        self._subjects[owner["subject"]] = owner
        self._sessions[owner["session"]] = AuthSessionSnapshot(
            session_id=owner["session"],
            product_id=PRODUCT,
            subject=CanonicalSubjectRef(
                subject_type=SubjectType.USER, subject_id=owner["subject"],
            ),
            issued_at=now - timedelta(days=1),
            expires_at=now + timedelta(days=30),
            state=AuthSessionState.ACTIVE,
            tenant_id=TENANT,
        )

    def session(self, owner: dict[str, str]) -> AuthSessionSnapshot:
        return self._sessions[owner["session"]]

    def resolve_auth_session(self, *, session_id: str) -> AuthSessionSnapshot:
        snapshot = self._sessions.get(session_id)
        if snapshot is None:
            raise ControlPlaneContractError(
                "canonical_auth_session_not_found", "no such canonical session",
            )
        return snapshot

    def resolve_active_tenant_membership(
        self, *, tenant_id: str, canonical_subject_id: str, now: datetime,
    ) -> TenantMembership:
        if tenant_id != TENANT or canonical_subject_id not in self._subjects:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_inactive", "no active membership",
            )
        return TenantMembership(
            tenant_id=tenant_id,
            canonical_subject_id=canonical_subject_id,
            state=TenantMembershipState.ACTIVE,
            created_at=now - timedelta(days=1),
            role=TenantMembershipRole.OWNER,
        )


class _IdentityRpc(CanonicalIdentityEnrollmentConsentRPC):
    def __init__(
        self, *, env: Any, store: _Sessions, storage: _Storage,
        records: IdentityDurableConnectorEnrollmentRecords,
    ) -> None:
        self.env = env
        self._store = store
        self._storage = storage
        self._connector_enrollment_records = records


class _BrokerEnv:
    LOCAL_AGENT_BROKER_AUTHORITY_REF = AUTHORITY_REF
    LOCAL_AGENT_BROKER_PEPPER = BROKER_PEPPER
    LOCAL_AGENT_BROKER_PAIRING_RPC_ENABLED = "true"
    LOCAL_AGENT_BROKER_PAIRING_SCHEMA_INSTALLED = "true"
    LOCAL_AGENT_BROKER_PAIRING_SCHEMA_INSTALL_ENABLED = "true"
    LOCAL_AGENT_BROKER_PAIRING_ISSUANCE_RATE_LIMIT = "60"


class _BrokerBinding(CanonicalBrokerPairingRPC):
    """Broker private Service Binding shape over the real durable runtime."""

    def __init__(self, *, storage: _Storage, runtime: LocalAgentBrokerDurableRuntime) -> None:
        self.env = _BrokerEnv()
        self._storage = storage
        self._runtime = runtime

    async def revoke_binding(self, payload: dict) -> dict:
        return self._runtime.revoke_binding(payload)

    async def device_directory(self, payload: dict) -> dict:
        return self._runtime.device_directory(payload)

    async def open_session(self, payload: dict) -> dict:
        return self._runtime.open_session(payload)


class PhoneHarness:
    """Canonical Identity + Broker + chat-side phone completion on SQLite."""

    def __init__(self) -> None:
        self.sessions = _Sessions()
        self.identity_storage = _Storage()
        self._seed_connector_context()
        self.records = IdentityDurableConnectorEnrollmentRecords(
            storage=self.identity_storage, session_reader=self.sessions,
        )
        self.records.install_schema()
        identity_env = SimpleNamespace(
            CONTROL_PLANE_CONNECTOR_ENROLLMENT_RPC_ENABLED="true",
            CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCOPE_APPROVED="true",
            CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALLED="true",
            CONTROL_PLANE_CONNECTOR_ENROLLMENT_SCHEMA_INSTALL_ENABLED="false",
        )
        self.identity_rpc = _IdentityRpc(
            env=identity_env, store=self.sessions,
            storage=self.identity_storage, records=self.records,
        )
        self.identity = CloudflareControlPlaneIdentityAuthority(self.identity_rpc)

        self.broker_storage = _Storage()
        self.broker_rpc = _BrokerBinding(
            storage=self.broker_storage,
            runtime=LocalAgentBrokerDurableRuntime(
                storage=self.broker_storage, env=_BrokerEnv(),
            ),
        )
        installed = asyncio.run(self.broker_rpc.install_pairing_schema(
            {"migration_id": PAIRING_MIGRATION},
        ))
        assert installed.get("ok") is True, installed
        self.broker = CloudflareCanonicalBrokerPairingClient(self.broker_rpc)
        self.host = CanonicalConnectorEnrollmentAsyncHost(
            identity=self.identity, broker=self.broker, credential_handoff=None,
        )
        self.phone = CanonicalPhoneEnrollmentCompletion(
            identity=self.identity, broker=self.broker,
        )

    def _seed_connector_context(self) -> None:
        self.identity_storage.sql.exec(
            "CREATE TABLE canonical_connector_context (product_id TEXT NOT NULL, "
            "subject_id TEXT NOT NULL, actor_ref TEXT NOT NULL UNIQUE, "
            "account_ref TEXT NOT NULL UNIQUE, workspace_ref TEXT NOT NULL UNIQUE, "
            "created_at TEXT NOT NULL, PRIMARY KEY(product_id, subject_id))"
        )
        for owner in (OWNER_A, OWNER_B):
            self.identity_storage.sql.exec(
                "INSERT INTO canonical_connector_context "
                "(product_id,subject_id,actor_ref,account_ref,workspace_ref,created_at) "
                "VALUES (?,?,?,?,?,?)",
                "b62", owner["subject"], "actor." + owner["account"],
                owner["account"], owner["workspace"], _utc_now().isoformat(),
            )

    def active_binding_refs(self, *, account: str, workspace: str) -> list[str]:
        from padiem_control_plane.local_agent_broker import BrokerBindingState

        stored = self.broker_rpc._runtime.state_port.load(authority_ref=AUTHORITY_REF)
        return [
            binding.binding_ref for binding in stored.snapshot.bindings
            if binding.account_ref == account and binding.workspace_ref == workspace
            and binding.state is BrokerBindingState.ACTIVE
        ]

    def app_state(self) -> Any:
        return SimpleNamespace(
            connector_enrollment_async_host=self.host,
            control_plane_identity_authority=self.identity,
            connector_phone_enrollment=self.phone,
        )


def request_for(
    path: str, body: bytes, *, app: Any, headers: dict[str, str] | None = None,
    method: str = "POST",
) -> Request:
    """One Starlette Request with the given JSON body and optional headers."""
    header_items = [(b"content-type", b"application/json")]
    if body:
        header_items.append((b"content-length", str(len(body)).encode("ascii")))
    for name, value in (headers or {}).items():
        # ASGI servers deliver lowercase header names; keep the Request shape real.
        header_items.append((name.lower().encode("latin-1"), value.encode("latin-1")))
    scope: dict[str, Any] = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "root_path": "",
        "headers": header_items,
        "client": ("127.0.0.1", 50000),
        "server": ("chat.padiem.net", 443),
        "app": app,
    }

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


def app_for(state: Any) -> Any:
    return SimpleNamespace(state=state)


def install_owner_session(monkeypatch: Any, harness: PhoneHarness, owner: dict[str, str]) -> None:
    """Point the existing owner-session helpers at one canonical owner."""
    import app.auth_routes as auth_routes
    import app.b54_canonical_session as session_module

    class _Bridged:
        product_user_id = owner["product_user"]
        auth_session = harness.sessions.session(owner)

    async def _resolve(request: Any) -> Any:
        return _Bridged()

    monkeypatch.setattr(session_module, "resolve_current_b54_canonical_session", _resolve)
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: owner["product_user"])


def json_body(response: Any) -> dict[str, Any]:
    return json.loads(response.body)


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload).encode("utf-8")
