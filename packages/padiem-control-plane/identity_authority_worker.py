from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from canonical_connector_account_rpc import (
    CanonicalIdentityAccountConnectorRPC, CONNECTOR_ACCOUNT_LOOKUP_METHODS,
)
from canonical_connector_account_write_rpc import (
    CanonicalIdentityAccountConnectorWriteRPC, CONNECTOR_ACCOUNT_KEY_WRITE_METHODS,
    CONNECTOR_CONTEXT_WRITE_METHODS,
)
from canonical_connector_enrollment_consent_rpc import CanonicalIdentityEnrollmentConsentRPC
from canonical_connector_enrollment_durable import IdentityDurableConnectorEnrollmentRecords
from identity_account_block_notifier import BlockNotifier  # named private binding, not default RPC

from identity_authority_durable import (
    CloudflareCanonicalIdentityAuthorityStore,
    decode_identity_lookup_key,
)
from identity_authority_rpc_closure import retire_closed_identity_rpc
from identity_connector_ticket import (
    ALLOWED_PRODUCT_ID,
    CanonicalConnectorContextStore,
    GoogleConnectTicketIssuer,
    decode_connect_ticket_key,
)
from internal_rpc_ingress import (
    IDENTITY_SUBJECT_WRITE_METHODS,
    SERVICE_ID_POLICY_ENV,
    handle_internal_rpc,
    resolve_ingress_secret,
    service_id_policy_from_env,
)
from service_id_replay import (
    DurableObjectServiceIdReplayGuard,
    SqliteServiceIdReplayStore,
)
from padiem_control_plane.contracts import (
    CanonicalSubjectRef,
    ControlPlaneContractError,
    SubjectType,
)
from workers import DurableObject, Response, WorkerEntrypoint

_AUTHORITY_REF = "control-plane.identity.production.v1"
_ALLOWED_PRODUCTS: frozenset[str] = frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61", "global-classroom"})
# #7541: products registered only so the common login can obtain an account
# number for a first-time user. Such a product gets its link created, found
# again and listed; it can hold no session and is refused by the reverse
# lookup. Every entry must also be in _ALLOWED_PRODUCTS,
# which stays the one set the deployed CONTROL_PLANE_ALLOWED_PRODUCTS must equal.
_LINK_ONLY_PRODUCTS: frozenset[str] = frozenset({"b61", "global-classroom"})
# Link removal is reviewed separately from session and reverse-lookup access.
_LINK_REMOVAL_PRODUCTS: frozenset[str] = frozenset({"b62", "b54-padiem-claw", "lovetree-4-0", "b61", "global-classroom"})
# #5573 A2: default-off HTTPS ingress for the COM2 parallel host. Proof-gated,
# allowlisted, and only present when the secret binding exists; the Service
# Binding RPC surface and the product pin above are untouched.
IDENTITY_RPC_INGRESS_SECRET_BINDING = "PADIEM_IDENTITY_RPC_INGRESS_SECRET"
IDENTITY_RPC_INGRESS_METHODS: frozenset[str] = frozenset({
    "resolve_or_create_identity_subject",
    "resolve_or_create_product_link",
    "establish_auth_session",
    "resolve_auth_session",
    "resolve_current_auth_session",
    "revoke_auth_session",
    "revoke_all_auth_sessions",
    "resolve_product_user_for_subject",
    "list_active_product_links_for_subject",
    "remove_product_link",
    "resolve_or_create_product_link_for_subject",
    "deactivate_product_link",
    "resolve_connector_workspace",
    "resolve_connector_context",
    # Source-evidenced COM2 Chat callers; existing per-method authority gates
    # still apply. This does not change the default-off HTTPS ingress.
    "issue_google_connect_ticket",
    "create_tenant",
    "assign_tenant_membership",
    "ensure_personal_tenant_membership",
    "resolve_active_memberships",
    "resolve_active_tenant_membership",
    "install_connector_enrollment_schema",
    "resolve_connector_owner_scope",
    "grant_connector_enrollment_consent",
    "revoke_connector_enrollment_consent",
    "resolve_connector_enrollment_consent_for_device",
    "bind_connector_enrollment_challenge",
    "authorize_connector_enrollment_redeem",
    # #7542 P5-A: account-keyed twins of the connector reads. Default-off: each
    # answers a closed refusal until the deployment switch is set.
    "resolve_connector_owner_scope_for_subject",
    "resolve_connector_enrollment_consent_for_subject_device",
    "resolve_connector_workspace_for_subject",
    "resolve_connector_context_for_subject",
    "grant_connector_enrollment_consent_for_subject",
    "revoke_connector_enrollment_consent_for_subject",
    "bind_connector_enrollment_challenge_for_subject",
    "authorize_connector_enrollment_redeem_for_subject",
    "issue_google_connect_ticket_for_subject",
    "ensure_connector_context_for_product_user",
    # The account behind a verified connector token's owner; a signed request id
    # is always required for it (see CONNECTOR_ACCOUNT_LOOKUP_METHODS).
    "resolve_connector_account_for_product_user",
})
AUTH_STATE_IDENTITY_RPC_PATH_PREFIX = "/internal/auth-state/identity/"
AUTH_STATE_IDENTITY_RPC_SECRET_BINDING = "PADIEM_AUTH_STATE_IDENTITY_RPC_SECRET"
AUTH_STATE_IDENTITY_RPC_METHODS: frozenset[str] = frozenset({
    "resolve_or_create_identity_subject",
    "resolve_or_create_product_link",
    "list_active_product_links_for_subject",
})
AUTH_STATE_DELETION_RECORD_RPC_PATH_PREFIX = "/internal/auth-state/deletion-record/"
AUTH_STATE_DELETION_RECORD_RPC_SECRET_BINDING = "PADIEM_AUTH_STATE_DELETION_RECORD_RPC_SECRET"
AUTH_STATE_DELETION_RECORD_RPC_METHODS: frozenset[str] = frozenset({
    "resolve_subject_removed_by_account_deletion",
})
_SERVICE_ID_CLAIM_KEYS = frozenset({"service_id", "expires_at"})
_LINK_KEYS = frozenset({"product_id", "product_user_id", "auth_provider", "provider_subject"})
_SESSION_KEYS = frozenset({"product_id", "subject", "authenticated_at", "not_after"})
_RESOLVE_KEYS = frozenset({"session_id"})
# #3243: the current-session lookup names the product and the product user and
# nothing else. It deliberately accepts no session_id, subject_id, tenant_id,
# workspace_id, provider, now or expiry, so a caller can neither pick a session
# nor move the clock the selection is made at.
_CURRENT_SESSION_KEYS = frozenset({"product_id", "product_user_id"})
# #5225: the session-revocation RPC names the product and the one session id
# and nothing else. It deliberately accepts no subject_id, tenant_id, provider,
# clock or reason supplied by the caller, so a caller can neither revoke a
# foreign session nor move the clock the transition is materialized at.
_REVOKE_SESSION_KEYS = frozenset({"product_id", "session_id"})
# #5441: the credential-reset revocation names the product and the product user
# and nothing else. It deliberately accepts no session_id, subject_id,
# tenant_id, provider, clock or reason supplied by the caller, so a caller can
# neither pick the sessions it ends nor move the clock the transition is
# materialized at. The Durable Object resolves the canonical subject and the
# session rows itself.
_REVOKE_ALL_SESSIONS_KEYS = frozenset({"product_id", "product_user_id"})
# #3247: the reverse product-user lookup names the product and the canonical
# subject and nothing else. It deliberately accepts no product_user_id,
# provider, provider_subject, owner_ref or clock, so a caller can neither pick
# a link nor smuggle identity material through this read-only path.
_REVERSE_PRODUCT_USER_KEYS = frozenset({"product_id", "canonical_subject_id"})
_PRODUCT_LINK_LIST_KEYS = frozenset({"canonical_subject_id"})
_REMOVE_PRODUCT_LINK_KEYS = frozenset({"product_id", "product_user_id", "canonical_subject_id", "account_deletion_operation_id"})
# #9820: expected-subject creation names the already-bound pair and the
# reviewed provider only. No provider_subject and no subject minting here.
_EXPECTED_SUBJECT_LINK_KEYS = frozenset({"product_id", "source_product_id", "product_user_id", "canonical_subject_id", "auth_provider"})
_DEACTIVATE_LINK_KEYS = frozenset({"product_id", "product_user_id", "canonical_subject_id"})
# #7604: the account-deletion record read names the account number and nothing
# else: no product, clock, hash or provider material is accepted.
_ACCOUNT_DELETION_RECORD_KEYS = frozenset({"canonical_subject_id"})
_CONNECT_KEYS = frozenset({"session_id", "connector_id"})
_CONNECTOR_WORKSPACE_KEYS = frozenset({"session_id"})
_CONNECTOR_CONTEXT_KEYS = frozenset({"session_id"})
_CONNECTOR_CONTEXT_PRESENT_KEYS = frozenset(
    {"present", "product_id", "subject_id", "actor_ref", "workspace_ref"}
)
_CONNECTOR_CONTEXT_ABSENT_KEYS = frozenset({"present"})
_REVIEWED_B66_DRIVE_FILE_CONNECTOR = "b66-google-drive-file"
_SUBJECT_KEYS = frozenset({"subject_type", "subject_id"})
_TENANT_CREATE_KEYS: frozenset[str] = frozenset()
_TENANT_GET_KEYS = frozenset({"tenant_id"})
_TENANT_MEMBERSHIP_KEYS = frozenset({"tenant_id", "canonical_subject_id"})
_TENANT_MEMBERSHIP_ROLE_KEYS = frozenset({"tenant_id", "canonical_subject_id", "role"})
_TENANT_MEMBERSHIP_READ_KEYS = frozenset({"canonical_subject_id"})
_TENANT_MEMBERSHIP_RESOLVE_KEYS = frozenset({"tenant_id", "canonical_subject_id", "now"})
_TENANT_ENSURE_KEYS = frozenset({"canonical_subject_id"})
_TENANT_ENSURE_ROLE_KEYS = frozenset({"canonical_subject_id", "role"})


def _required_env(env: Any, name: str) -> str:
    value = getattr(env, name, None)
    if not isinstance(value, str) or not value.strip():
        raise RuntimeError(f"required identity authority binding {name} is missing")
    return value.strip()


def _closed(payload: Any, keys: frozenset[str], field_name: str) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) != keys:
        raise ControlPlaneContractError(
            "invalid_identity_authority_rpc",
            f"{field_name} must contain exactly the reviewed fields",
        )
    return payload


def _parse_time(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ControlPlaneContractError(
            "invalid_identity_authority_rpc",
            f"{field_name} must be ISO-8601 text",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ControlPlaneContractError(
            "invalid_identity_authority_rpc",
            f"{field_name} must be valid ISO-8601 text",
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ControlPlaneContractError(
            "invalid_identity_authority_rpc",
            f"{field_name} must be timezone-aware",
        )
    return parsed


def _safe_error(exc: ControlPlaneContractError) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {
            "code": exc.code,
            "message": "Canonical identity request was rejected",
        },
    }


def _connector_workspace_wire(context: Any | None) -> dict[str, Any]:
    """§6 bounded status projection: present/absent, workspace_ref only.

    ``actor_ref``, ``account_ref``, the canonical subject, the product, the
    caller-asserted tenant and every credential stay inside this private
    Control Plane Durable Object. This helper is never reachable from public
    HTTP: the worker exposes no route at all.
    """

    if context is None:
        return {"present": False}
    return {"present": True, "workspace_ref": context.workspace_ref}


def _connector_context_wire(session: Any, context: Any | None) -> dict[str, Any]:
    """Private exact-session actor/workspace/subject projection for host gates.

    Only the already-authorized private Control Plane Service Binding may call
    the resolver. ``account_ref``, sealed state, tenancy and every credential
    remain in the Durable Object; the caller supplies only ``session_id``.
    ``present=False`` is a fail-closed absence, not a projected connector state.
    """

    if context is None:
        return {"present": False}
    return {
        "present": True,
        "product_id": context.product_id,
        "subject_id": session.subject.subject_id,
        "actor_ref": context.actor_ref,
        "workspace_ref": context.workspace_ref,
    }


class CanonicalIdentityDurableObject(
    CanonicalIdentityEnrollmentConsentRPC,
    CanonicalIdentityAccountConnectorRPC,
    CanonicalIdentityAccountConnectorWriteRPC,
    DurableObject,
):
    """Private canonical identity/session and connector-ticket authority."""

    def __init__(self, ctx, env):
        super().__init__(ctx, env)
        raw_products = getattr(env, "CONTROL_PLANE_ALLOWED_PRODUCTS", None)
        if raw_products is None:
            # Legacy single-product var: accept only if it matches the sole reviewed entry
            raw_legacy = getattr(env, "CONTROL_PLANE_ALLOWED_PRODUCT", None)
            parsed: frozenset[str] = (
                frozenset({raw_legacy.strip()}) if isinstance(raw_legacy, str) and raw_legacy.strip() else _ALLOWED_PRODUCTS
            )
        else:
            parsed = frozenset(
                p.strip() for p in str(raw_products).split(",") if p.strip()
            )
        if parsed != _ALLOWED_PRODUCTS:
            raise RuntimeError(
                "identity authority product boundary does not match the reviewed product set"
            )
        removal = getattr(env, "CONTROL_PLANE_LINK_REMOVAL_PRODUCTS", None)
        removal_products = frozenset(
            p.strip() for p in removal.split(",") if p.strip()
        ) if isinstance(removal, str) else frozenset()
        if removal_products != _LINK_REMOVAL_PRODUCTS or not removal_products <= parsed:
            raise RuntimeError("identity authority removal boundary does not match the reviewed product set")
        self._storage = ctx.storage
        self._store = CloudflareCanonicalIdentityAuthorityStore(
            ctx.storage,
            lookup_key=decode_identity_lookup_key(
                _required_env(env, "CONTROL_PLANE_IDENTITY_LOOKUP_KEY")
            ),
            allowed_product_ids=_ALLOWED_PRODUCTS,
            link_only_product_ids=_LINK_ONLY_PRODUCTS,
            removable_product_ids=_LINK_REMOVAL_PRODUCTS,
        )
        self._connector_context_store = CanonicalConnectorContextStore(ctx.storage)
        self._connect_ticket_issuer = GoogleConnectTicketIssuer(
            context_store=self._connector_context_store,
            signing_key=decode_connect_ticket_key(
                _required_env(env, "GOOGLE_CONNECT_TICKET_KEY")
            ),
        )
        # Separate opt-in adapter over the SAME canonical Identity DO SQLite.
        # No enrollment schema is installed during Worker/DO construction.
        self._connector_enrollment_records = IdentityDurableConnectorEnrollmentRecords(
            storage=ctx.storage, session_reader=self._store
        )
        # #6417: signed-request replay memory, in this DO's own SQLite so it
        # survives isolates. One row per id, pruned after its window.
        self._service_ids = SqliteServiceIdReplayStore(ctx.storage)

    async def _schedule_deletion_audit_expiry(self) -> None:
        expiry = self._store.next_deletion_audit_expiry()
        if expiry is None:
            await self._storage.deleteAlarm()
            return
        await self._storage.setAlarm(max(expiry.timestamp() * 1000, datetime.now().timestamp() * 1000 + 1000))

    async def alarm(self) -> None:
        now = datetime.now().astimezone()
        self._store.prune_expired_deletion_audits(now=now)
        await self._schedule_deletion_audit_expiry()

    async def resolve_or_create_identity_subject(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, frozenset({
                "auth_provider", "provider_subject", "proposed_canonical_subject_id",
            }), "identity-subject registration RPC")
            registration = self._store.resolve_or_create_identity_subject(
                auth_provider=wire["auth_provider"],
                provider_subject=wire["provider_subject"],
                proposed_canonical_subject_id=wire["proposed_canonical_subject_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, **registration}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_or_create_product_link(self, payload: dict) -> dict:
        try:
            keys = _LINK_KEYS | {"expected_canonical_subject_id"} if isinstance(payload, dict) and "expected_canonical_subject_id" in payload else _LINK_KEYS
            wire = _closed(payload, keys, "identity-link RPC")
            expected = wire.get("expected_canonical_subject_id")
            if "expected_canonical_subject_id" in wire and not isinstance(expected, str):
                raise ControlPlaneContractError("invalid_identity_authority_rpc", "invalid expected subject")
            link = self._store.resolve_or_create_product_link(
                product_id=wire["product_id"],
                product_user_id=wire["product_user_id"],
                auth_provider=wire["auth_provider"],
                provider_subject=wire["provider_subject"],
                now=datetime.now().astimezone(),
                **({"expected_canonical_subject_id": expected} if expected is not None else {}),
            )
            return {"ok": True, "link": link.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_or_create_product_link_for_subject(self, payload: dict) -> dict:
        """Bind an already-registered subject to one more product (#9820).

        The request is closed to the expected pair plus the reviewed
        provider. No provider_subject is accepted and no subject is
        minted here; the store re-checks the ACTIVE source-product link
        for the exact pair inside its transaction.
        """
        try:
            wire = _closed(payload, _EXPECTED_SUBJECT_LINK_KEYS, "expected-subject link RPC")
            link = self._store.resolve_or_create_product_link_for_subject(
                product_id=wire["product_id"],
                source_product_id=wire["source_product_id"],
                product_user_id=wire["product_user_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                auth_provider=wire["auth_provider"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "link": link.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def deactivate_product_link(self, payload: dict) -> dict:
        """Revoke one product link and that product's sessions (#9820).

        The request is closed to the exact product, product user and
        canonical subject. The store keeps the row in the revoked state
        and revokes only that product's sessions for the subject.
        """
        try:
            wire = _closed(payload, _DEACTIVATE_LINK_KEYS, "product-link deactivation RPC")
            link, revoked = self._store.deactivate_product_link(
                product_id=wire["product_id"],
                product_user_id=wire["product_user_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "link": link.to_public_dict(), "revoked_sessions": revoked}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def establish_auth_session(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _SESSION_KEYS, "auth-session RPC")
            subject_wire = _closed(wire["subject"], _SUBJECT_KEYS, "canonical subject")
            subject = CanonicalSubjectRef(
                subject_type=SubjectType(subject_wire["subject_type"]),
                subject_id=subject_wire["subject_id"],
            )
            session = self._store.establish_auth_session(
                product_id=wire["product_id"],
                subject=subject,
                authenticated_at=_parse_time(wire["authenticated_at"], "authenticated_at"),
                not_after=_parse_time(wire["not_after"], "not_after"),
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "session": session.to_public_dict()}
        except (ControlPlaneContractError, ValueError) as exc:
            if isinstance(exc, ControlPlaneContractError):
                return _safe_error(exc)
            return _safe_error(
                ControlPlaneContractError(
                    "invalid_identity_authority_rpc",
                    "canonical identity request is invalid",
                )
            )

    async def resolve_auth_session(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _RESOLVE_KEYS, "auth-session resolve RPC")
            session = self._store.resolve_auth_session(session_id=wire["session_id"])
            return {"ok": True, "session": session.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_current_auth_session(self, payload: dict) -> dict:
        """Read-only current-active-session lookup for one product user (#3243).

        The request is closed to ``product_id`` + ``product_user_id``. The
        Durable Object resolves the canonical subject through the product link,
        selects the newest effective ACTIVE session, and returns it. The
        caller's own clock is never used: ``now`` comes from this private
        authority, so a caller cannot widen a session window or backdate the
        selection. No row is written, extended or revoked.
        """

        try:
            wire = _closed(
                payload, _CURRENT_SESSION_KEYS, "current-auth-session resolve RPC"
            )
            session = self._store.resolve_current_auth_session_for_product_user(
                product_id=wire["product_id"],
                product_user_id=wire["product_user_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "session": session.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def revoke_auth_session(self, payload: dict) -> dict:
        """Revoke exactly one canonical auth session (#5225).

        The write counterpart of ``resolve_auth_session``. The request is closed
        to ``product_id`` + ``session_id``; the Durable Object resolves the
        session row itself, requires it to belong to the calling product, and
        materializes the canonical terminal REVOKE transition on it. No other
        session of the same subject is touched, and the caller's own clock is
        never used: ``now`` comes from this private authority.
        """

        try:
            wire = _closed(payload, _REVOKE_SESSION_KEYS, "auth-session revoke RPC")
            session = self._store.revoke_auth_session(
                product_id=wire["product_id"],
                session_id=wire["session_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "session": session.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def revoke_all_auth_sessions(self, payload: dict) -> dict:
        """Revoke every canonical auth session of one product user (#5441).

        A lost-password reset replaces the account credential, so every
        session that the replaced credential could still authenticate has to
        end, on every device. The request is closed to ``product_id`` +
        ``product_user_id``: the Durable Object resolves the canonical subject
        from its own identity link, reads the session rows itself and
        materializes the canonical terminal REVOKE transition on each one. The
        caller's clock is never used: ``now`` comes from this private
        authority.
        """

        try:
            wire = _closed(
                payload, _REVOKE_ALL_SESSIONS_KEYS, "auth-session revoke-all RPC"
            )
            sessions = self._store.revoke_all_auth_sessions_for_product_user(
                product_id=wire["product_id"],
                product_user_id=wire["product_user_id"],
                now=datetime.now().astimezone(),
            )
            return {
                "ok": True,
                "revoked_count": len(sessions),
                "sessions": [session.to_public_dict() for session in sessions],
            }
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_product_user_for_subject(self, payload: dict) -> dict:
        """Read-only reverse product-user lookup for one canonical subject (#3247).

        The request is closed to ``product_id`` + ``canonical_subject_id``.
        The Durable Object reads the existing ``canonical_product_identity_link``
        row for that exact pair and requires exactly one ACTIVE link; missing,
        inactive, ambiguous or corrupt state fails closed. This RPC is strictly
        read-only: it never creates a link, never touches a session, and never
        accepts ``auth_provider`` / ``provider_subject`` / ``owner_ref``.
        """

        try:
            wire = _closed(
                payload, _REVERSE_PRODUCT_USER_KEYS, "reverse product-user resolve RPC"
            )
            product_user_id = self._store.resolve_product_user_for_subject(
                product_id=wire["product_id"],
                canonical_subject_id=wire["canonical_subject_id"],
            )
            return {"ok": True, "product_user_id": product_user_id}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def list_active_product_links_for_subject(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _PRODUCT_LINK_LIST_KEYS, "product-link list RPC")
            links = self._store.list_active_product_links_for_subject(
                canonical_subject_id=wire["canonical_subject_id"],
            )
            return {"ok": True, "links": links}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def remove_product_link(self, payload: dict) -> dict:
        try:
            validate_only = isinstance(payload, dict) and "validate_only" in payload
            keys = _REMOVE_PRODUCT_LINK_KEYS | {"validate_only"} if validate_only else _REMOVE_PRODUCT_LINK_KEYS
            wire = _closed(payload, keys, "product-link removal RPC")
            if validate_only:
                if wire["validate_only"] is not True:
                    raise ControlPlaneContractError("invalid_identity_authority", "validation-only flag is invalid")
                self._store.validate_product_link_removal(
                    product_id=wire["product_id"], product_user_id=wire["product_user_id"],
                    canonical_subject_id=wire["canonical_subject_id"],
                    account_deletion_operation_id=wire["account_deletion_operation_id"],
                )
                return {"ok": True, "removable": True}
            result = self._store.remove_product_link(
                product_id=wire["product_id"],
                product_user_id=wire["product_user_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                account_deletion_operation_id=wire["account_deletion_operation_id"],
                now=datetime.now().astimezone(),
            )
            await self._schedule_deletion_audit_expiry()
            return {"ok": True, **result}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_subject_removed_by_account_deletion(self, payload: dict) -> dict:
        """Read-only: was this account number removed by account deletion (#7604).

        The request is closed to ``canonical_subject_id``. The answer is one
        boolean: True only when this authority holds no account under that
        number now and its deletion audit holds the number's hash inside the
        retention window ``remove_product_link`` keeps. ``now`` is this
        authority's own clock. No row is written and no alarm is scheduled.
        Reached only through ``CommonLoginDeletionRecord``.
        """

        try:
            wire = _closed(
                payload, _ACCOUNT_DELETION_RECORD_KEYS, "account-deletion record RPC"
            )
            removed = self._store.subject_removed_by_account_deletion(
                canonical_subject_id=wire["canonical_subject_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "removed_by_account_deletion": removed}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def issue_google_connect_ticket(self, payload: dict) -> dict:
        """Mint one short-lived ticket after authoritative session re-read.

        The caller supplies only the canonical session id and reviewed connector.
        actor/account/workspace references are resolved exclusively inside this
        private Control Plane Durable Object and cannot be client asserted.
        """

        try:
            wire = _closed(payload, _CONNECT_KEYS, "Google connect-ticket RPC")
            session = self._store.resolve_auth_session(session_id=wire["session_id"])
            receipt = self._connect_ticket_issuer.issue(
                auth_session=session,
                connector_id=wire["connector_id"],
            )
            return {"ok": True, "ticket": receipt.to_private_rpc_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_connector_workspace(self, payload: dict) -> dict:
        """Read-only connector workspace lookup for an active canonical session.

        This is deliberately **not** a connect endpoint. The caller supplies
        only the canonical session id; it can never supply or assert a
        ``workspace_ref``, ``tenant_id``, ``subject_id`` or ``product_id``.
        The Durable Object re-reads authoritative session truth, rejects
        inactive or foreign sessions, and then performs a read-only existing
        lookup that issues ``SELECT`` only.

        Because ``resolve_existing`` never mints context, merely asking about
        connector status cannot create a ``canonical_connector_context`` row.
        ``present=False`` means the canonical connector context has not been
        created yet; it does not mean the connector is disconnected, and no
        B62 status projection is composed here.
        """

        try:
            wire = _closed(payload, _CONNECTOR_WORKSPACE_KEYS, "connector workspace resolve RPC")
            session = self._store.resolve_auth_session(session_id=wire["session_id"])
            context = self._connector_context_store.resolve_existing(
                auth_session=session,
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "workspace": _connector_workspace_wire(context)}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_connector_context(self, payload: dict) -> dict:
        """Read-only exact-session host context: product/subject/actor/workspace.

        This RPC exists for trusted product hosts that must verify one signed
        canonical session and that session's own canonical connector context
        before starting a reviewed connector. The caller can never supply a
        subject, actor, account, workspace or tenant. The Durable Object
        re-reads the authoritative session, rejects inactive or foreign
        sessions and then performs the existing read-only context lookup, so
        asking about a host context never mints connector context.
        """

        try:
            wire = _closed(
                payload,
                _CONNECTOR_CONTEXT_KEYS,
                "connector context resolve RPC",
            )
            session = self._store.resolve_auth_session(session_id=wire["session_id"])
            if (
                session.product_id != ALLOWED_PRODUCT_ID
                or session.subject.subject_type is not SubjectType.USER
            ):
                raise ControlPlaneContractError(
                    "connector_context_session_mismatch",
                    "canonical connector context is unavailable",
                )
            context = self._connector_context_store.resolve_existing(
                auth_session=session,
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "context": _connector_context_wire(session, context)}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def create_tenant(self, payload: dict) -> dict:
        try:
            _closed(payload, _TENANT_CREATE_KEYS, "tenant-create RPC")
            tenant = self._store.create_tenant(now=datetime.now().astimezone())
            return {"ok": True, "tenant": tenant.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    @retire_closed_identity_rpc
    async def get_tenant(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _TENANT_GET_KEYS, "tenant-get RPC")
            tenant = self._store.get_tenant(tenant_id=wire["tenant_id"])
            return {"ok": True, "tenant": tenant.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def assign_tenant_membership(self, payload: dict) -> dict:
        try:
            if set(payload) == _TENANT_MEMBERSHIP_ROLE_KEYS:
                wire = _closed(payload, _TENANT_MEMBERSHIP_ROLE_KEYS, "tenant-membership role RPC")
                role = wire["role"]
            else:
                wire = _closed(payload, _TENANT_MEMBERSHIP_KEYS, "tenant-membership RPC")
                role = None
            membership = self._store.assign_tenant_membership(
                tenant_id=wire["tenant_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                now=datetime.now().astimezone(),
                role=role,
            )
            return {"ok": True, "membership": membership.to_public_dict()}
        except (ControlPlaneContractError, TypeError, ValueError) as exc:
            if isinstance(exc, ControlPlaneContractError):
                return _safe_error(exc)
            return _safe_error(
                ControlPlaneContractError(
                    "invalid_identity_authority_rpc",
                    "canonical identity request is invalid",
                )
            )

    async def ensure_personal_tenant_membership(self, payload: dict) -> dict:
        try:
            if set(payload) == _TENANT_ENSURE_ROLE_KEYS:
                wire = _closed(payload, _TENANT_ENSURE_ROLE_KEYS, "personal-tenant ensure role RPC")
                role = wire["role"]
            else:
                wire = _closed(payload, _TENANT_ENSURE_KEYS, "personal-tenant ensure RPC")
                role = None
            tenant, membership = self._store.ensure_personal_tenant_membership(
                canonical_subject_id=wire["canonical_subject_id"],
                now=datetime.now().astimezone(),
                role=role,
            )
            return {
                "ok": True,
                "tenant": tenant.to_public_dict(),
                "membership": membership.to_public_dict(),
            }
        except (ControlPlaneContractError, TypeError, ValueError) as exc:
            if isinstance(exc, ControlPlaneContractError):
                return _safe_error(exc)
            return _safe_error(
                ControlPlaneContractError(
                    "invalid_identity_authority_rpc",
                    "canonical identity request is invalid",
                )
            )

    @retire_closed_identity_rpc
    async def revoke_tenant_membership(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _TENANT_MEMBERSHIP_KEYS, "tenant-membership RPC")
            membership = self._store.revoke_tenant_membership(
                tenant_id=wire["tenant_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                now=datetime.now().astimezone(),
            )
            return {"ok": True, "membership": membership.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_active_memberships(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _TENANT_MEMBERSHIP_READ_KEYS, "tenant-membership read RPC")
            tenant_ids = self._store._active_membership_tenant_ids(wire["canonical_subject_id"])
            return {"ok": True, "tenant_ids": tenant_ids}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def resolve_active_tenant_membership(self, payload: dict) -> dict:
        try:
            wire = _closed(payload, _TENANT_MEMBERSHIP_RESOLVE_KEYS, "sessionless membership resolve RPC")
            membership = self._store.resolve_active_tenant_membership(
                tenant_id=wire["tenant_id"],
                canonical_subject_id=wire["canonical_subject_id"],
                now=_parse_time(wire["now"], "now"),
            )
            return {"ok": True, "membership": membership.to_public_dict()}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def claim_service_id(self, payload: dict) -> dict:
        """Consume one signed request id; the ingress refuses a second use."""

        try:
            wire = _closed(payload, _SERVICE_ID_CLAIM_KEYS, "service id claim")
            service_id = wire["service_id"]
            expires_at = wire["expires_at"]
            if not isinstance(service_id, str) or isinstance(expires_at, bool) or not isinstance(expires_at, int):
                raise ControlPlaneContractError(
                    "invalid_identity_authority_rpc",
                    "service id claim must carry an id and an expiry",
                )
            claimed = await self._service_ids.claim(service_id, expires_at=expires_at)
            return {"ok": True, "claimed": claimed}
        except ControlPlaneContractError as exc:
            return _safe_error(exc)

    async def fetch(self, request):
        del request
        return Response("Not Found", status=404, headers={"cache-control": "no-store"})


class Default(WorkerEntrypoint):
    """Private Service Binding gateway. No public route is configured."""

    def _stub(self):
        namespace = self.env.CONTROL_PLANE_IDENTITY
        object_id = namespace.idFromName(_AUTHORITY_REF)
        return namespace.get(object_id)

    async def resolve_or_create_identity_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_or_create_identity_subject(payload)

    async def resolve_or_create_product_link(self, payload: dict) -> dict:
        return await self._stub().resolve_or_create_product_link(payload)

    async def establish_auth_session(self, payload: dict) -> dict:
        return await self._stub().establish_auth_session(payload)

    async def resolve_auth_session(self, payload: dict) -> dict:
        return await self._stub().resolve_auth_session(payload)

    async def resolve_current_auth_session(self, payload: dict) -> dict:
        return await self._stub().resolve_current_auth_session(payload)

    async def revoke_auth_session(self, payload: dict) -> dict:
        return await self._stub().revoke_auth_session(payload)

    async def revoke_all_auth_sessions(self, payload: dict) -> dict:
        return await self._stub().revoke_all_auth_sessions(payload)

    async def resolve_product_user_for_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_product_user_for_subject(payload)

    async def list_active_product_links_for_subject(self, payload: dict) -> dict:
        return await self._stub().list_active_product_links_for_subject(payload)

    async def remove_product_link(self, payload: dict) -> dict:
        return await self._stub().remove_product_link(payload)

    async def resolve_or_create_product_link_for_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_or_create_product_link_for_subject(payload)

    async def deactivate_product_link(self, payload: dict) -> dict:
        return await self._stub().deactivate_product_link(payload)

    async def issue_google_connect_ticket(self, payload: dict) -> dict:
        return await self._stub().issue_google_connect_ticket(payload)

    async def resolve_connector_workspace(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_workspace(payload)

    async def resolve_connector_context(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_context(payload)

    async def create_tenant(self, payload: dict) -> dict:
        return await self._stub().create_tenant(payload)

    @retire_closed_identity_rpc
    async def get_tenant(self, payload: dict) -> dict:
        return await self._stub().get_tenant(payload)

    async def assign_tenant_membership(self, payload: dict) -> dict:
        return await self._stub().assign_tenant_membership(payload)

    async def ensure_personal_tenant_membership(self, payload: dict) -> dict:
        return await self._stub().ensure_personal_tenant_membership(payload)

    @retire_closed_identity_rpc
    async def revoke_tenant_membership(self, payload: dict) -> dict:
        return await self._stub().revoke_tenant_membership(payload)

    async def resolve_active_memberships(self, payload: dict) -> dict:
        return await self._stub().resolve_active_memberships(payload)

    async def resolve_active_tenant_membership(self, payload: dict) -> dict:
        return await self._stub().resolve_active_tenant_membership(payload)

    async def install_connector_enrollment_schema(self, payload: dict) -> dict:
        return await self._stub().install_connector_enrollment_schema(payload)

    async def resolve_connector_owner_scope(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_owner_scope(payload)

    async def resolve_connector_enrollment_consent_for_device(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_enrollment_consent_for_device(payload)

    async def bind_connector_enrollment_challenge(self, payload: dict) -> dict:
        return await self._stub().bind_connector_enrollment_challenge(payload)

    async def authorize_connector_enrollment_redeem(self, payload: dict) -> dict:
        return await self._stub().authorize_connector_enrollment_redeem(payload)

    async def grant_connector_enrollment_consent(self, payload: dict) -> dict:
        return await self._stub().grant_connector_enrollment_consent(payload)

    async def revoke_connector_enrollment_consent(self, payload: dict) -> dict:
        return await self._stub().revoke_connector_enrollment_consent(payload)

    async def resolve_connector_owner_scope_for_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_owner_scope_for_subject(payload)

    async def ensure_connector_context_for_product_user(self, payload: dict) -> dict:
        return await self._stub().ensure_connector_context_for_product_user(payload)

    async def resolve_connector_account_for_product_user(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_account_for_product_user(payload)

    async def resolve_connector_enrollment_consent_for_subject_device(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_enrollment_consent_for_subject_device(payload)

    async def resolve_connector_workspace_for_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_workspace_for_subject(payload)

    async def resolve_connector_context_for_subject(self, payload: dict) -> dict:
        return await self._stub().resolve_connector_context_for_subject(payload)

    async def grant_connector_enrollment_consent_for_subject(self, payload: dict) -> dict:
        return await self._stub().grant_connector_enrollment_consent_for_subject(payload)

    async def revoke_connector_enrollment_consent_for_subject(self, payload: dict) -> dict:
        return await self._stub().revoke_connector_enrollment_consent_for_subject(payload)

    async def bind_connector_enrollment_challenge_for_subject(self, payload: dict) -> dict:
        return await self._stub().bind_connector_enrollment_challenge_for_subject(payload)

    async def authorize_connector_enrollment_redeem_for_subject(self, payload: dict) -> dict:
        return await self._stub().authorize_connector_enrollment_redeem_for_subject(payload)

    async def issue_google_connect_ticket_for_subject(self, payload: dict) -> dict:
        return await self._stub().issue_google_connect_ticket_for_subject(payload)

    async def fetch(self, request):
        dedicated_doors = []
        # Each door's dispatcher is built only when its secret is bound, and with the
        # runtime's (ctx, env) signature: building it for every request raised TypeError
        # before routing, which took the whole identity fetch down (#261201).
        for prefix, binding, allowed_methods, make_dispatcher in (
            (
                AUTH_STATE_IDENTITY_RPC_PATH_PREFIX,
                AUTH_STATE_IDENTITY_RPC_SECRET_BINDING,
                AUTH_STATE_IDENTITY_RPC_METHODS,
                lambda: self,
            ),
            (
                AUTH_STATE_DELETION_RECORD_RPC_PATH_PREFIX,
                AUTH_STATE_DELETION_RECORD_RPC_SECRET_BINDING,
                AUTH_STATE_DELETION_RECORD_RPC_METHODS,
                lambda: CommonLoginDeletionRecord(self.ctx, self.env),
            ),
        ):
            secret = await resolve_ingress_secret(getattr(self.env, binding, None))
            if secret is not None:
                dedicated_doors.append((prefix, secret, allowed_methods, make_dispatcher()))
        shared_secret = await resolve_ingress_secret(
            getattr(self.env, IDENTITY_RPC_INGRESS_SECRET_BINDING, None)
        )
        if not dedicated_doors and shared_secret is None:
            del request
            return Response("Not Found", status=404, headers={"cache-control": "no-store"})
        replay_guard = DurableObjectServiceIdReplayGuard(self._stub())
        for prefix, secret, allowed_methods, dispatcher in dedicated_doors:
            handled = await handle_internal_rpc(
                request,
                secret=secret,
                allowed_methods=allowed_methods,
                dispatcher=dispatcher,
                service_id_policy="required",
                replay_guard=replay_guard,
                required_service_id_methods=allowed_methods,
                path_prefix=prefix,
                require_content_length=True,
            )
            if handled is not None:
                status, payload, headers = handled
                return Response(
                    json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                    status=status,
                    headers=headers,
                )
        if shared_secret is not None:
            handled = await handle_internal_rpc(
                request,
                secret=shared_secret,
                allowed_methods=IDENTITY_RPC_INGRESS_METHODS,
                dispatcher=self,
                service_id_policy=service_id_policy_from_env(
                    getattr(self.env, SERVICE_ID_POLICY_ENV, None)
                ),
                replay_guard=replay_guard,
                required_service_id_methods=CONNECTOR_ACCOUNT_KEY_WRITE_METHODS | IDENTITY_SUBJECT_WRITE_METHODS | CONNECTOR_CONTEXT_WRITE_METHODS | CONNECTOR_ACCOUNT_LOOKUP_METHODS,
            )
            if handled is not None:
                status, payload, headers = handled
                return Response(
                    json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                    status=status,
                    headers=headers,
                )
        del request
        return Response("Not Found", status=404, headers={"cache-control": "no-store"})


class CommonLoginDeletionRecord(WorkerEntrypoint):
    """Named private entrypoint for the common login only (#7604).

    It carries one read-only question: was this account number removed by
    account deletion. The method is deliberately absent from ``Default`` (the
    entrypoint every other bound Worker holds) and from the shared HTTPS ingress
    allowlist. The auth-state service reaches only this method through its own
    default-off, v2-signed HTTPS door.
    """

    def _stub(self):
        namespace = self.env.CONTROL_PLANE_IDENTITY
        return namespace.get(namespace.idFromName(_AUTHORITY_REF))

    async def resolve_subject_removed_by_account_deletion(self, payload: dict) -> dict:
        return await self._stub().resolve_subject_removed_by_account_deletion(payload)


CANONICAL_IDENTITY_AUTHORITY_WORKER_SOURCE = True
INTERNAL_RPC_HTTPS_INGRESS = True
INTERNAL_RPC_HTTPS_INGRESS_DEFAULT_OFF = True
INTERNAL_RPC_HTTPS_INGRESS_PROOF = "v1"
SQLITE_BACKED_DURABLE_OBJECT = True
PRIVATE_SERVICE_BINDING_RPC = True
PROVIDER_SUBJECT_PERSISTED = False
PRODUCT_D1_SHADOW_AUTHORITATIVE = False
CONNECT_TICKET_ISSUED_BY_CONTROL_PLANE = True
CLIENT_ACTOR_ACCOUNT_WORKSPACE_AUTHORITY = False
READ_ONLY_CONNECTOR_WORKSPACE_RPC = True
READ_ONLY_WORKSPACE_RPC_CREATES_CONTEXT = False
SESSIONLESS_MEMBERSHIP_RESOLVER = True
MEMBERSHIP_ROLE_AUTHORITY = True
DEFAULT_MEMBERSHIP_ROLE = False
READ_ONLY_REVERSE_PRODUCT_LINK_RESOLVER = True
REVERSE_PRODUCT_LINK_CREATES_LINK = False
REVERSE_PRODUCT_LINK_ACCEPTS_PROVIDER_SUBJECT = False
REVERSE_PRODUCT_LINK_ACCEPTS_OWNER_REF = False
RAW_CONNECT_TICKET_PUBLIC = False
GOOGLE_WRITE_SCOPE = False
PUBLIC_FETCH = False
PRODUCTION_ROUTE_CONFIGURED = False
PRODUCTION_DEPLOYMENT = False
PRODUCTION_MUTATION = False
CANONICAL_CONNECTOR_CONTEXT_RPC = True
CANONICAL_CONNECTOR_CONTEXT_CLIENT_ASSERTED = False
CANONICAL_CONNECTOR_CONTEXT_MINT_ON_READ = False
CANONICAL_AUTH_SESSION_REVOCATION_RPC = True
REVOCATION_SCOPES_ONE_SESSION = True
REVOCATION_ACCEPTS_CALLER_CLOCK = False
# #7604: read-only account-deletion record, common login only.
ACCOUNT_DELETION_RECORD_RPC = True
ACCOUNT_DELETION_RECORD_ENTRYPOINT = "CommonLoginDeletionRecord"
ACCOUNT_DELETION_RECORD_CALLER = "padiem-auth"
ACCOUNT_DELETION_RECORD_RPC_ON_DEFAULT_ENTRYPOINT = False
ACCOUNT_DELETION_RECORD_RPC_ON_HTTPS_INGRESS = False
ACCOUNT_DELETION_RECORD_RPC_ON_AUTH_STATE_HTTPS_INGRESS = True
ACCOUNT_DELETION_RECORD_RPC_AUTH_STATE_METHODS = AUTH_STATE_DELETION_RECORD_RPC_METHODS
AUTH_STATE_IDENTITY_RPC_HTTPS_INGRESS = True
AUTH_STATE_IDENTITY_RPC_HTTPS_INGRESS_DEFAULT_OFF = True
ACCOUNT_DELETION_RECORD_RPC_WRITES = False
ACCOUNT_DELETION_RECORD_RPC_ACCEPTS_CALLER_CLOCK = False
ACCOUNT_DELETION_RECORD_RETENTION_DAYS = 365
