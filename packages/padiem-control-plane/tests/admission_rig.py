"""The admission Worker and the identity Worker as they are deployed, with a price on every trip between them.

Both gateways, both Durable Objects, their SQLite stores, the signature check and the replay table are the real
code. A trip (gateway to Durable Object, or Worker to Worker) and a database statement each take a set time.
"""
from __future__ import annotations

import asyncio
import base64
from collections import Counter
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
import json
import time
import types
from uuid import uuid4

from internal_rpc_ingress import proof_for_v2
from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType
from test_engine_admission_rpc_ingress_261031 import _load_worker as load_admission, _Request
from test_identity_auth_session_revocation import FakeStorage
from test_rpc_service_id_replay_261031 import _load_identity_worker as load_identity

SECRET = "admission-rig-secret-" + "x" * 32
TRIP = 0.03
#: How many trips had to finish, one after another, before this one could start.
_after: ContextVar[list[int]] = ContextVar("after")


class Storage(FakeStorage):
    def __init__(self, rig):
        super().__init__()
        self.rig, self._exec = rig, self.sql.exec
        self.sql.exec = self._timed

    def _timed(self, statement, *args):
        self.rig.statements[statement.split(None, 1)[0]] += 1
        time.sleep(self.rig.statement_seconds)
        return self._exec(statement, *args)

    def rows(self, query):
        return [dict(row) for row in self._exec(query).toArray()]


class _Far:
    """A stub or service binding: calling it is one trip."""

    def __init__(self, rig, name, target):
        self._rig, self._name, self._target = rig, name, target

    def __getattr__(self, method):
        if method.startswith("__"):
            raise AttributeError(method)
        run = getattr(self._target, method)

        async def call(payload):
            return await self._rig.trip(self._name + "." + method, run, payload)

        return call


class Rig:
    def __init__(self, *, voice=False, statement_seconds=0.0):
        self.statement_seconds = 0.0
        self.trips: list[str] = []
        self.serial, self.statements, self.before = 0, Counter(), {}
        admission, identity = load_admission(), load_identity()
        products = ",".join(sorted(identity._ALLOWED_PRODUCTS))
        self.people, self.usage = Storage(self), Storage(self)
        key = base64.urlsafe_b64encode(b"I" * 32).decode().rstrip("=")
        self.identity = identity.CanonicalIdentityDurableObject(types.SimpleNamespace(storage=self.people), types.SimpleNamespace(
            CONTROL_PLANE_ALLOWED_PRODUCTS=products,
            CONTROL_PLANE_LINK_REMOVAL_PRODUCTS=",".join(sorted(identity._LINK_REMOVAL_PRODUCTS)),
            CONTROL_PLANE_IDENTITY_LOOKUP_KEY=key, GOOGLE_CONNECT_TICKET_KEY=key))
        identity_worker = identity.Default(None, types.SimpleNamespace(
            CONTROL_PLANE_IDENTITY=self._namespace("identity DO", self.identity)))
        flag = "true" if voice else None
        self.authority = admission.CanonicalEngineAdmissionDurableObject(
            types.SimpleNamespace(storage=self.usage), types.SimpleNamespace(
                CONTROL_PLANE_ALLOWED_PRODUCTS="b62,b54-padiem-claw",
                CONTROL_PLANE_IDENTITY=_Far(self, "identity Worker", identity_worker),
                PADIEM_VOICE_MODE1_ALL_PLANS_ENABLED=flag, PADIEM_VOICE_LIVE_TOKEN_ALL_PLANS_ENABLED=flag))
        self.module = admission
        self.gateway = admission.Default(None, types.SimpleNamespace(
            CONTROL_PLANE_ENGINE_ADMISSION=self._namespace("admission DO", self.authority),
            PADIEM_ENGINE_ADMISSION_RPC_INGRESS_SECRET=SECRET, PADIEM_RPC_SERVICE_ID_POLICY="required"))
        self.sign_in()
        if voice:  # voice is granted to a session that belongs to a workspace
            self.people.rows("UPDATE canonical_auth_session SET tenant_id='tenant-of-usr-1'")
        self.statement_seconds = statement_seconds
        self.forget()

    def _namespace(self, name, target):
        return types.SimpleNamespace(idFromName=lambda ref: ref, get=lambda _id: _Far(self, name, target))

    async def trip(self, name, run, payload):
        self.trips.append(name)
        chain = _after.get(None)
        if chain is not None:
            chain[0] += 1
            self.serial = max(self.serial, chain[0])
        await asyncio.sleep(TRIP)
        if name in self.before:
            self.before.pop(name)()
        # What crosses is a copy, never the other side's own object.
        return json.loads(json.dumps(await run(json.loads(json.dumps(payload)))))

    def forget(self):
        self.trips, self.serial, self.statements = [], 0, Counter()

    def sign_in(self, user="usr_1", product="b62"):
        now = datetime.now(UTC)
        link = self.identity._store.resolve_or_create_product_link(
            product_id=product, product_user_id=user, auth_provider="google", provider_subject="google-" + user, now=now)
        self.user, self.product, self.subject = user, product, link.canonical_subject_id
        self.session = self.identity._store.establish_auth_session(
            product_id=product, subject=CanonicalSubjectRef(SubjectType.USER, link.canonical_subject_id),
            authenticated_at=now, not_after=now + timedelta(hours=1), now=now)

    def sign_out(self):
        self.identity._store.revoke_auth_session(
            product_id=self.product, session_id=self.session.session_id, now=datetime.now(UTC))

    def suspend(self):
        self.identity._store.deactivate_product_link(
            product_id=self.product, product_user_id=self.user, canonical_subject_id=self.subject, now=datetime.now(UTC))

    def admission(self, **changes):
        subject = {"subject_type": "user", "subject_id": self.subject}
        return {"product_id": self.product, "subject": subject, "reservation": {
            "idempotency_key": "res-" + uuid4().hex, "billing_semantic_id": "orchestration.run",
            "product_id": self.product, "subject": subject, "request_fingerprint": "b" * 64, "trace_id": None,
            "estimated_units": 1, "occurred_at": datetime.now(UTC).isoformat(), **changes}}

    async def post(self, method, payload, *, service_id=None, secret=SECRET, raw=None):
        """One signed request from the host, as (status, body)."""
        path, body, at = "/internal/rpc/" + method, raw or json.dumps(payload).encode(), int(time.time())
        service_id = service_id or "req-" + uuid4().hex
        token = _after.set([0])
        try:
            answer = await self.gateway.fetch(_Request("https://admission" + path, body=body, headers={
                "x-padiem-service-at": str(at), "x-padiem-service-id": service_id,
                "x-padiem-service-proof": proof_for_v2(
                    secret, method="POST", path=path, at=at, service_id=service_id, body=body)}))
        finally:
            _after.reset(token)
        return answer.status, json.loads(answer.body)

    def reservations(self):
        return [row["admitted"] for row in self.usage.rows("SELECT admitted FROM engine_usage_reservation ORDER BY rowid")]

    def events(self):
        return self.usage.rows("SELECT count(*) AS n FROM engine_usage_event")[0]["n"]
