from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from padiem_control_plane.auth_sessions import (
    AuthSessionSnapshot,
    AuthSessionState,
    AuthSessionTransition,
    AuthSessionTransitionKind,
    apply_auth_session_transition,
)
from padiem_control_plane.contracts import (
    CanonicalSubjectRef,
    ControlPlaneContractError,
    IdentityLinkState,
    ProductIdentityLink,
    SubjectType,
)
from padiem_control_plane.tenants import (
    CanonicalTenant,
    CanonicalTenantState,
    ControlPlaneTenantError,
    TenantMembership,
    TenantMembershipRole,
    TenantMembershipState,
)

MAX_PROVIDER_SUBJECT_CHARS = 512
MAX_PRODUCT_USER_ID_CHARS = 256
_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_ALLOWED_PROVIDERS = frozenset({"google", "password"})
SCHEMA_VERSION = 5


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ControlPlaneContractError(
            "invalid_identity_authority",
            f"{field_name} must be timezone-aware",
        )
    return value.astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return _utc(value, "timestamp").isoformat().replace("+00:00", "Z")


def _iso_sort_key(column: str) -> str:
    """SQL expression whose text order matches ``datetime`` order for ``_iso``.

    ``_iso`` omits the fractional part when it is exactly zero, so plain text
    ordering would rank ``12:00:00.500000Z`` *before* ``12:00:00Z``. Padding the
    fraction to six digits removes that mismatch, so comparing two rows in SQL
    compares the same instants Python compared before.
    """
    return (
        f"substr({column},1,19) || '.' || "
        f"CASE WHEN length({column}) > 20 THEN substr({column},21,6) ELSE '000000' END"
    )


def _iso_sort_bound(value: datetime) -> str:
    """The same canonical form as :func:`_iso_sort_key`, for a bound value."""
    return f"{value:%Y-%m-%dT%H:%M:%S}.{value.microsecond:06d}"


def _parse_iso(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value:
        raise ControlPlaneContractError(
            "invalid_identity_authority_state",
            f"{field_name} is invalid",
        )
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ControlPlaneContractError(
            "invalid_identity_authority_state",
            f"{field_name} is invalid",
        ) from exc
    return _utc(parsed, field_name)


def decode_identity_lookup_key(secret_b64url: str) -> bytes:
    if not isinstance(secret_b64url, str) or not _KEY_RE.fullmatch(secret_b64url):
        raise ControlPlaneContractError(
            "invalid_identity_authority_secret",
            "identity lookup key must encode exactly 32 random bytes",
        )
    padding = "=" * (-len(secret_b64url) % 4)
    try:
        decoded = base64.b64decode(secret_b64url + padding, altchars=b"-_", validate=True)
    except (TypeError, ValueError) as exc:
        raise ControlPlaneContractError(
            "invalid_identity_authority_secret",
            "identity lookup key is not valid base64url",
        ) from exc
    if len(decoded) != 32:
        raise ControlPlaneContractError(
            "invalid_identity_authority_secret",
            "identity lookup key must decode to 256 bits",
        )
    return decoded


def _safe_product_id(value: Any) -> str:
    if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
        raise ControlPlaneContractError(
            "invalid_identity_authority",
            "product_id must be a bounded safe identifier",
        )
    return value


def _product_user_id(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > MAX_PRODUCT_USER_ID_CHARS
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ControlPlaneContractError(
            "invalid_identity_authority",
            "product_user_id must be bounded opaque text",
        )
    return value.strip()


def _provider(value: Any) -> str:
    if not isinstance(value, str) or value not in _ALLOWED_PROVIDERS:
        raise ControlPlaneContractError(
            "unsupported_identity_provider",
            "identity provider is not reviewed",
        )
    return value


def _provider_subject(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > MAX_PROVIDER_SUBJECT_CHARS
        or any(ord(char) < 32 or ord(char) == 127 for char in value)
    ):
        raise ControlPlaneContractError(
            "invalid_identity_authority",
            "provider_subject must be bounded opaque text",
        )
    return value.strip()


def _rows(cursor: Any) -> list[dict[str, Any]]:
    to_array = getattr(cursor, "toArray", None)
    if not callable(to_array):
        raise ControlPlaneContractError(
            "identity_authority_storage_error",
            "identity authority storage returned an invalid cursor",
        )
    raw = to_array()
    result: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            result.append(dict(item))
            continue
        to_py = getattr(item, "to_py", None)
        converted = to_py() if callable(to_py) else None
        if isinstance(converted, dict):
            result.append(dict(converted))
            continue
        try:
            result.append(dict(item))
        except (TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "identity authority storage row is invalid",
            ) from exc
    return result


class CloudflareCanonicalIdentityAuthorityStore:
    """Canonical identity/session authority backed by one private SQLite Durable Object.

    Provider subjects are never persisted. A keyed HMAC fingerprint is the only
    provider lookup material stored at rest. Product D1 databases remain
    non-authoritative shadows of the canonical pointers issued here.
    """

    def __init__(
        self,
        storage: Any,
        *,
        lookup_key: bytes,
        allowed_product_ids: frozenset[str],
        link_only_product_ids: frozenset[str] = frozenset(),
        removable_product_ids: frozenset[str] | None = None,
        random_hex: Callable[[int], str] | None = None,
    ) -> None:
        sql = getattr(storage, "sql", None)
        transaction = getattr(storage, "transactionSync", None)
        if sql is None or not callable(getattr(sql, "exec", None)) or not callable(transaction):
            raise ValueError("SQLite Durable Object storage is required")
        if not isinstance(lookup_key, bytes) or len(lookup_key) != 32:
            raise ValueError("lookup_key must be exactly 32 bytes")
        if not isinstance(allowed_product_ids, frozenset) or not allowed_product_ids:
            raise ValueError("allowed_product_ids must be a non-empty frozenset")
        self._storage = storage
        self._sql = sql
        self._lookup_key = lookup_key
        self._allowed_product_ids: frozenset[str] = frozenset(
            _safe_product_id(p) for p in allowed_product_ids
        )
        # #7541: a link-only product may be given an account number (its
        # product link is created, found again and listed).
        # It can hold no session and is refused by the reverse lookup.
        # Removal requires its own reviewed product set.
        if not isinstance(link_only_product_ids, frozenset):
            raise ValueError("link_only_product_ids must be a frozenset")
        self._link_only_product_ids: frozenset[str] = frozenset(
            _safe_product_id(p) for p in link_only_product_ids
        )
        if not self._link_only_product_ids <= self._allowed_product_ids:
            raise ValueError("link_only_product_ids must be a subset of allowed_product_ids")
        if removable_product_ids is None:
            removable_product_ids = self._allowed_product_ids - self._link_only_product_ids
        if not isinstance(removable_product_ids, frozenset):
            raise ValueError("removable_product_ids must be a frozenset")
        self._removable_product_ids = frozenset(_safe_product_id(p) for p in removable_product_ids)
        if not self._removable_product_ids <= self._allowed_product_ids:
            raise ValueError("removable_product_ids must be a subset of allowed_product_ids")
        self._random_hex = random_hex or secrets.token_hex
        self._initialize()

    def _initialize(self) -> None:
        if self._schema_is_current():
            return
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_identity_subject ("
            "provider TEXT NOT NULL, provider_fingerprint TEXT NOT NULL, "
            "canonical_subject_id TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, "
            "PRIMARY KEY(provider, provider_fingerprint))"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_product_identity_link ("
            "product_id TEXT NOT NULL, product_user_id TEXT NOT NULL, "
            "canonical_subject_id TEXT NOT NULL, state TEXT NOT NULL, created_at TEXT NOT NULL, "
            "PRIMARY KEY(product_id, product_user_id))"
        )
        self._sql.exec(
            "CREATE INDEX IF NOT EXISTS idx_canonical_product_link_subject "
            "ON canonical_product_identity_link(product_id, canonical_subject_id)"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_auth_session ("
            "session_id TEXT PRIMARY KEY, product_id TEXT NOT NULL, "
            "subject_type TEXT NOT NULL, subject_id TEXT NOT NULL, "
            "issued_at TEXT NOT NULL, expires_at TEXT NOT NULL, "
            "state TEXT NOT NULL, revision INTEGER NOT NULL, tenant_id TEXT)"
        )
        self._sql.exec(
            "CREATE INDEX IF NOT EXISTS idx_canonical_auth_session_subject "
            "ON canonical_auth_session(product_id, subject_id)"
        )
        self._sql.exec(
            "CREATE INDEX IF NOT EXISTS idx_canonical_auth_session_current "
            "ON canonical_auth_session(product_id, subject_id, state, expires_at)"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_tenant ("
            "tenant_id TEXT PRIMARY KEY, state TEXT NOT NULL, created_at TEXT NOT NULL)"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_tenant_membership ("
            "tenant_id TEXT NOT NULL, canonical_subject_id TEXT NOT NULL, "
            "state TEXT NOT NULL, created_at TEXT NOT NULL, role TEXT, "
            "PRIMARY KEY(tenant_id, canonical_subject_id))"
        )
        self._sql.exec(
            "CREATE INDEX IF NOT EXISTS idx_canonical_tenant_membership_subject "
            "ON canonical_tenant_membership(canonical_subject_id)"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS canonical_account_deletion_audit ("
            "user_id_hash TEXT PRIMARY KEY, deleted_at TEXT NOT NULL)"
        )
        self._sql.exec(
            "CREATE TABLE IF NOT EXISTS identity_authority_schema ("
            "key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        self._apply_migrations()

    def _schema_version(self) -> int:
        rows = _rows(
            self._sql.exec(
                "SELECT value FROM identity_authority_schema WHERE key='schema_version'"
            )
        )
        if not rows:
            return 0
        try:
            return int(str(rows[0]["value"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "identity authority schema version is invalid",
            ) from exc

    def _schema_is_current(self) -> bool:
        """True when this store already holds the current schema version.

        A warm Durable Object needs exactly one read here instead of the full
        CREATE TABLE / CREATE INDEX / PRAGMA / migration sequence it repeated on
        every instance construction. A brand-new store has no schema table yet
        and a store from an older version reports an older number, so both fall
        through to the unchanged create-and-migrate path. Any other probe
        failure also falls through, where the DDL path surfaces it instead of
        this shortcut silently accepting a broken store.
        """

        try:
            return self._schema_version() == SCHEMA_VERSION
        except Exception:
            return False

    def _apply_migrations(self) -> None:
        """Explicit additive migration path for already-deployed stores.

        Version 3 adds nullable ``canonical_tenant_membership.role``. Version 4
        creates the hash-and-time common-account deletion audit table. Version 5
        adds the current-session selection index over ``(product_id, subject_id,
        state, expires_at)``; the existing two-column subject index is kept.
        Legacy rows remain roleless; no default or backfill value is fabricated.
        The migration also preserves the version-2 auth-session tenant column
        for stores that predate it.
        """
        current_version = self._schema_version()
        if current_version > SCHEMA_VERSION:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "identity authority schema version is newer than this source",
            )
        session_columns = {
            str(row.get("name"))
            for row in _rows(self._sql.exec("PRAGMA table_info(canonical_auth_session)"))
        }
        if "tenant_id" not in session_columns:
            self._sql.exec(
                "ALTER TABLE canonical_auth_session ADD COLUMN tenant_id TEXT"
            )
        membership_columns = {
            str(row.get("name"))
            for row in _rows(self._sql.exec("PRAGMA table_info(canonical_tenant_membership)"))
        }
        if "role" not in membership_columns:
            self._sql.exec(
                "ALTER TABLE canonical_tenant_membership ADD COLUMN role TEXT"
            )
        if current_version < 5:
            self._sql.exec(
                "CREATE INDEX IF NOT EXISTS idx_canonical_auth_session_current "
                "ON canonical_auth_session(product_id, subject_id, state, expires_at)"
            )
        if current_version < SCHEMA_VERSION:
            self._sql.exec(
                "INSERT INTO identity_authority_schema (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                "schema_version",
                str(SCHEMA_VERSION),
            )

    def _require_link_product(self, product_id: Any) -> str:
        """Any reviewed product, including the link-only tier (#7541)."""
        product = _safe_product_id(product_id)
        if product not in self._allowed_product_ids:
            raise ControlPlaneContractError(
                "identity_authority_product_mismatch",
                "caller product is not authorized by this identity authority",
            )
        return product

    def _require_product(self, product_id: Any) -> str:
        """A reviewed product with the full surface; link-only products are refused."""
        product = self._require_link_product(product_id)
        if product in self._link_only_product_ids:
            raise ControlPlaneContractError(
                "identity_authority_product_mismatch",
                "caller product is not authorized by this identity authority",
            )
        return product

    def _fingerprint(self, provider: str, provider_subject: str) -> str:
        material = ("identity-authority:v1\x00" + provider + "\x00" + provider_subject).encode("utf-8")
        return hmac.new(self._lookup_key, material, hashlib.sha256).hexdigest()

    def _new_ref(self, prefix: str, bytes_count: int) -> str:
        token = self._random_hex(bytes_count)
        if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]+", token) or len(token) != bytes_count * 2:
            raise ControlPlaneContractError(
                "identity_authority_random_source_invalid",
                "identity authority random source returned invalid material",
            )
        return prefix + token

    def resolve_or_create_product_link(
        self,
        *,
        product_id: str,
        product_user_id: str,
        auth_provider: str,
        provider_subject: str,
        now: datetime,
        expected_canonical_subject_id: str | None = None,
    ) -> ProductIdentityLink:
        product = self._require_link_product(product_id)
        user_id = _product_user_id(product_user_id)
        provider = _provider(auth_provider)
        provider_sub = _provider_subject(provider_subject)
        observed_at = _utc(now, "now")
        fingerprint = self._fingerprint(provider, provider_sub)

        def operation() -> tuple[str, str]:
            subject_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id FROM canonical_identity_subject "
                    "WHERE provider=? AND provider_fingerprint=?",
                    provider,
                    fingerprint,
                )
            )
            if len(subject_rows) > 1:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical provider identity is ambiguous",
                )
            if expected_canonical_subject_id is not None:
                expected = self._require_subject_id(expected_canonical_subject_id)
                if not subject_rows or str(subject_rows[0]["canonical_subject_id"]) != expected:
                    raise ControlPlaneContractError(
                        "identity_rebind_forbidden", "canonical identity does not match expected subject"
                    )
            if subject_rows:
                canonical_subject_id = str(subject_rows[0]["canonical_subject_id"])
            else:
                canonical_subject_id = self._new_ref("sub_", 16)
                self._sql.exec(
                    "INSERT INTO canonical_identity_subject "
                    "(provider, provider_fingerprint, canonical_subject_id, created_at) "
                    "VALUES (?, ?, ?, ?)",
                    provider,
                    fingerprint,
                    canonical_subject_id,
                    _iso(observed_at),
                )

            link_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                    "WHERE product_id=? AND product_user_id=?",
                    product,
                    user_id,
                )
            )
            if len(link_rows) > 1:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            if link_rows:
                linked_subject = str(link_rows[0]["canonical_subject_id"])
                linked_state = str(link_rows[0]["state"])
                if linked_subject != canonical_subject_id:
                    raise ControlPlaneContractError(
                        "identity_rebind_forbidden",
                        "authenticated product user cannot be rebound to another canonical subject",
                    )
                return linked_subject, linked_state

            self._sql.exec(
                "INSERT INTO canonical_product_identity_link "
                "(product_id, product_user_id, canonical_subject_id, state, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                product,
                user_id,
                canonical_subject_id,
                IdentityLinkState.ACTIVE.value,
                _iso(observed_at),
            )
            return canonical_subject_id, IdentityLinkState.ACTIVE.value

        canonical_subject_id, state = self._storage.transactionSync(operation)
        try:
            link_state = IdentityLinkState(state)
        except ValueError as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity state is invalid",
            ) from exc
        return ProductIdentityLink(
            product_id=product,
            product_user_id=user_id,
            canonical_subject_id=canonical_subject_id,
            state=link_state,
        )

    def resolve_or_create_product_link_for_subject(
        self,
        *,
        product_id: str,
        source_product_id: str,
        product_user_id: str,
        canonical_subject_id: str,
        auth_provider: str,
        now: datetime,
    ) -> ProductIdentityLink:
        """Bind an already-registered subject to one more product (#9820).

        The caller names only the expected pair: the product user and the
        canonical subject an ACTIVE source-product link already binds.
        This store re-checks that pair inside the transaction, requires
        the subject's one registered provider to match ``auth_provider``,
        and creates the target link only when no conflicting target row
        exists. It never mints a subject, never rebinds a pair, and never
        reactivates a revoked target link. An existing ACTIVE target row
        for the same pair is returned unchanged.
        """
        product = self._require_product(product_id)
        source = self._require_link_product(source_product_id)
        if source == product:
            raise ControlPlaneContractError(
                "identity_authority_product_mismatch",
                "source and target products must differ",
            )
        user_ref = _product_user_id(product_user_id)
        subject_ref = self._require_subject_id(canonical_subject_id)
        provider = _provider(auth_provider)
        observed_at = _utc(now, "now")
        active = IdentityLinkState.ACTIVE.value

        def _link(state_value: str) -> ProductIdentityLink:
            try:
                state = IdentityLinkState(state_value)
            except ValueError as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity state is invalid",
                ) from exc
            return ProductIdentityLink(
                product_id=product, product_user_id=user_ref,
                canonical_subject_id=subject_ref, state=state,
            )

        def operation() -> ProductIdentityLink:
            subject_rows = _rows(
                self._sql.exec(
                    "SELECT provider FROM canonical_identity_subject "
                    "WHERE canonical_subject_id=?",
                    subject_ref,
                )
            )
            if len(subject_rows) > 1:  # tier-limit-keep: 2 개수 검사, 등급 한도 아님
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical subject registration is ambiguous",
                )
            if not subject_rows:
                raise ControlPlaneContractError(
                    "canonical_subject_not_found",
                    "expected canonical subject is not registered",
                )
            registered_provider = str(subject_rows[0]["provider"])
            source_by_subject = _rows(
                self._sql.exec(
                    "SELECT product_user_id, state FROM canonical_product_identity_link "
                    "WHERE product_id=? AND canonical_subject_id=?",
                    source, subject_ref,
                )
            )
            if len(source_by_subject) > 1:  # tier-limit-keep: 2 개수 검사, 등급 한도 아님
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            if not source_by_subject:
                raise ControlPlaneContractError(
                    "canonical_product_identity_link_not_found",
                    "source product link was not found",
                )
            if str(source_by_subject[0]["state"]) != active:
                raise ControlPlaneContractError(
                    "canonical_product_identity_link_not_active",
                    "source product link is not active",
                )
            if str(source_by_subject[0]["product_user_id"]) != user_ref:
                raise ControlPlaneContractError(
                    "identity_rebind_forbidden",
                    "source product link belongs to a different product user",
                )
            target_by_user = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                    "WHERE product_id=? AND product_user_id=?",
                    product, user_ref,
                )
            )
            if len(target_by_user) > 1:  # tier-limit-keep: 2 개수 검사, 등급 한도 아님
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            if target_by_user:
                if str(target_by_user[0]["canonical_subject_id"]) != subject_ref:
                    raise ControlPlaneContractError(
                        "identity_rebind_forbidden",
                        "product user is already linked to another canonical subject",
                    )
                if str(target_by_user[0]["state"]) != active:
                    raise ControlPlaneContractError(
                        "canonical_product_identity_link_not_active",
                        "product link is not active",
                    )
                return _link(active)
            target_by_subject = _rows(
                self._sql.exec(
                    "SELECT product_user_id FROM canonical_product_identity_link "
                    "WHERE product_id=? AND canonical_subject_id=?",
                    product, subject_ref,
                )
            )
            if target_by_subject:
                raise ControlPlaneContractError(
                    "identity_rebind_forbidden",
                    "canonical subject is already linked to another product user",
                )
            if registered_provider != provider:
                raise ControlPlaneContractError(
                    "identity_provider_mismatch",
                    "authenticated provider does not match the registered provider",
                )
            self._sql.exec(
                "INSERT INTO canonical_product_identity_link "
                "(product_id, product_user_id, canonical_subject_id, state, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                product, user_ref, subject_ref, active, _iso(observed_at),
            )
            return _link(active)

        return self._storage.transactionSync(operation)

    def deactivate_product_link(
        self,
        *,
        product_id: str,
        product_user_id: str,
        canonical_subject_id: str,
        now: datetime,
    ) -> tuple[ProductIdentityLink, int]:
        """Revoke one product link and that product's sessions (#9820).

        The rollback counterpart of expected-subject creation: only the
        named product's row changes state, only that product's sessions
        for the subject are revoked, and no other product's link or
        session is touched. Repeating the call is idempotent. The row is
        kept (state ``revoked``), never deleted, so a later creation
        attempt fails closed instead of silently reactivating it.
        """
        product = self._require_product(product_id)
        user_ref = _product_user_id(product_user_id)
        subject_ref = self._require_subject_id(canonical_subject_id)
        observed_at = _utc(now, "now")
        revoked_state = IdentityLinkState.REVOKED.value

        def operation() -> tuple[ProductIdentityLink, int]:
            rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                    "WHERE product_id=? AND product_user_id=?",
                    product, user_ref,
                )
            )
            if len(rows) > 1:  # tier-limit-keep: 2 개수 검사, 등급 한도 아님
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            if not rows:
                raise ControlPlaneContractError(
                    "canonical_product_identity_link_not_found",
                    "product link was not found",
                )
            if str(rows[0]["canonical_subject_id"]) != subject_ref:
                raise ControlPlaneContractError(
                    "identity_rebind_forbidden",
                    "product link belongs to a different canonical subject",
                )
            try:
                state = IdentityLinkState(str(rows[0]["state"]))
            except ValueError as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity state is invalid",
                ) from exc
            link = ProductIdentityLink(
                product_id=product, product_user_id=user_ref,
                canonical_subject_id=subject_ref,
                state=IdentityLinkState.REVOKED,
            )
            if state is IdentityLinkState.REVOKED:
                return link, 0
            self._sql.exec(
                "UPDATE canonical_product_identity_link SET state=? "
                "WHERE product_id=? AND product_user_id=? AND canonical_subject_id=?",
                revoked_state, product, user_ref, subject_ref,
            )
            revoked = self._revoke_subject_sessions(
                subject_id=subject_ref, now=observed_at,
                product_id=product, reason_code="link_deactivated",
            )
            return link, revoked

        return self._storage.transactionSync(operation)

    def resolve_or_create_identity_subject(
        self,
        *,
        auth_provider: str,
        provider_subject: str,
        proposed_canonical_subject_id: str,
        now: datetime,
    ) -> dict[str, Any]:
        """Register one provider fingerprint idempotently and return its UTC birthday.

        Unlike the product-link RPC this is deliberately product-agnostic: the common
        login proposes a number, while a pre-existing registration always wins. The
        Durable Object transaction serializes two first registrations of the same person,
        and the subject-number uniqueness check prevents a proposal from taking another
        person's account.
        """
        provider = _provider(auth_provider)
        provider_sub = _provider_subject(provider_subject)
        observed_at = _utc(now, "now")
        fingerprint = self._fingerprint(provider, provider_sub)

        def operation() -> dict[str, Any]:
            subject_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id, created_at FROM canonical_identity_subject "
                    "WHERE provider=? AND provider_fingerprint=?",
                    provider,
                    fingerprint,
                )
            )
            if len(subject_rows) > 1:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical provider identity is ambiguous",
                )
            if subject_rows:
                row = subject_rows[0]
                return {
                    "canonical_subject_id": str(row["canonical_subject_id"]),
                    "account_created_at": int(_parse_iso(row["created_at"], "created_at").timestamp()),
                    "already_registered": True,
                }

            proposal = self._require_subject_id(proposed_canonical_subject_id)
            collisions = _rows(
                self._sql.exec(
                    "SELECT provider, provider_fingerprint, created_at FROM canonical_identity_subject "
                    "WHERE canonical_subject_id=?",
                    proposal,
                )
            )
            if collisions:
                # A retry for the same registration is safe; a number belonging to a
            # different provider fingerprint must never be overwritten or shared.
                same = all(
                    str(row["provider"]) == provider
                    and str(row["provider_fingerprint"]) == fingerprint
                    for row in collisions
                )
                if not same:
                    raise ControlPlaneContractError(
                        "identity_subject_conflict",
                        "proposed canonical subject already belongs to another identity",
                    )
                return {
                    "canonical_subject_id": proposal,
                    "account_created_at": int(_parse_iso(collisions[0]["created_at"], "created_at").timestamp()),
                    "already_registered": True,
                }

            self._sql.exec(
                "INSERT INTO canonical_identity_subject "
                "(provider, provider_fingerprint, canonical_subject_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                provider,
                fingerprint,
                proposal,
                _iso(observed_at),
            )
            return {
                "canonical_subject_id": proposal,
                "account_created_at": int(observed_at.timestamp()),
                "already_registered": False,
            }

        return self._storage.transactionSync(operation)

    def _tenant_from_row(self, row: dict[str, Any]) -> CanonicalTenant:
        try:
            return CanonicalTenant(
                tenant_id=str(row["tenant_id"]),
                state=CanonicalTenantState(str(row["state"])),
                created_at=_parse_iso(row["created_at"], "created_at"),
            )
        except (ControlPlaneTenantError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, ControlPlaneContractError):
                raise
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant row is invalid",
            ) from exc

    def _create_tenant_row(self, observed_at: datetime) -> CanonicalTenant:
        """Insert one tenant row inside the caller's transaction."""
        tenant_id = self._new_ref("tenant_", 16)
        tenant = CanonicalTenant(
            tenant_id=tenant_id,
            state=CanonicalTenantState.ACTIVE,
            created_at=observed_at,
        )
        self._sql.exec(
            "INSERT INTO canonical_tenant (tenant_id, state, created_at) VALUES (?, ?, ?)",
            tenant.tenant_id,
            tenant.state.value,
            _iso(observed_at),
        )
        return tenant

    def create_tenant(self, *, now: datetime) -> CanonicalTenant:
        """Mint one canonical tenant. Tenant truth has no other source."""
        return self._create_tenant_row(_utc(now, "now"))

    def get_tenant(self, *, tenant_id: str) -> CanonicalTenant:
        rows = _rows(
            self._sql.exec(
                "SELECT tenant_id, state, created_at FROM canonical_tenant WHERE tenant_id=?",
                self._require_tenant_id(tenant_id),
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_tenant_not_found", "canonical tenant was not found"
            )
        return self._tenant_from_row(rows[0])

    @staticmethod
    def _require_tenant_id(value: Any) -> str:
        try:
            return TenantMembership(tenant_id=value, canonical_subject_id="sub_0").tenant_id
        except ControlPlaneTenantError as exc:
            raise ControlPlaneContractError(exc.code, exc.message) from exc

    @staticmethod
    def _require_subject_id(value: Any) -> str:
        if not isinstance(value, str) or not _SAFE_ID_RE.fullmatch(value):
            raise ControlPlaneContractError(
                "invalid_identity_authority",
                "canonical_subject_id must be a bounded safe identifier",
            )
        return value

    @staticmethod
    def _coerce_role(value: TenantMembershipRole | str | None) -> TenantMembershipRole | None:
        if value is None or isinstance(value, TenantMembershipRole):
            return value
        try:
            return TenantMembershipRole(value)
        except (TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_role_invalid",
                "canonical tenant membership role is invalid",
            ) from exc

    def assign_tenant_membership(
        self,
        *,
        tenant_id: str,
        canonical_subject_id: str,
        now: datetime,
        role: TenantMembershipRole | str | None = None,
    ) -> TenantMembership:
        """Bind an existing canonical subject to an existing active tenant.

        Re-assigning an active membership is idempotent; a revoked membership
        is deterministically reactivated. Subjects and tenants must already
        exist as canonical rows. A role is stored only when explicitly
        supplied; omitted roles remain roleless for legacy compatibility.
        """
        observed_at = _utc(now, "now")
        role = self._coerce_role(role)
        tenant = self.get_tenant(tenant_id=tenant_id)
        canonical_subject_id = self._require_subject_id(canonical_subject_id)
        if tenant.state is not CanonicalTenantState.ACTIVE:
            raise ControlPlaneContractError(
                "canonical_tenant_inactive", "canonical tenant is not active"
            )
        subject_rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id FROM canonical_identity_subject "
                "WHERE canonical_subject_id=?",
                canonical_subject_id,
            )
        )
        if not subject_rows:
            raise ControlPlaneContractError(
                "canonical_subject_not_found",
                "membership requires an existing canonical subject",
            )
        try:
            relation = TenantMembership(
                tenant_id=tenant.tenant_id,
                canonical_subject_id=str(subject_rows[0]["canonical_subject_id"]),
                state=TenantMembershipState.ACTIVE,
                created_at=observed_at,
                role=role,
            )
        except ControlPlaneTenantError as exc:
            raise ControlPlaneContractError(exc.code, exc.message) from exc

        return self._storage.transactionSync(
            lambda: self._assign_tenant_membership_in_transaction(relation, observed_at)
        )

    def _assign_tenant_membership_in_transaction(
        self, relation: TenantMembership, observed_at: datetime
    ) -> TenantMembership:
        """Idempotent insert/reactivate used inside one storage transaction."""
        existing = _rows(
            self._sql.exec(
                "SELECT state, role, created_at FROM canonical_tenant_membership "
                "WHERE tenant_id=? AND canonical_subject_id=?",
                relation.tenant_id,
                relation.canonical_subject_id,
            )
        )
        if len(existing) > 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership is ambiguous",
            )
        if existing:
            row = existing[0]
            try:
                existing_state = TenantMembershipState(str(row["state"]))
                raw_role = row.get("role")
                existing_role = (
                    TenantMembershipRole(str(raw_role))
                    if raw_role is not None
                    else None
                )
                created_at = _parse_iso(row["created_at"], "created_at")
            except (KeyError, TypeError, ValueError) as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical tenant membership row is invalid",
                ) from exc
            effective_role = relation.role if relation.role is not None else existing_role
            if existing_state is not TenantMembershipState.ACTIVE:
                self._sql.exec(
                    "UPDATE canonical_tenant_membership SET state=? "
                    "WHERE tenant_id=? AND canonical_subject_id=?",
                    TenantMembershipState.ACTIVE.value,
                    relation.tenant_id,
                    relation.canonical_subject_id,
                )
            if effective_role != existing_role:
                self._sql.exec(
                    "UPDATE canonical_tenant_membership SET role=? "
                    "WHERE tenant_id=? AND canonical_subject_id=?",
                    effective_role.value if effective_role is not None else None,
                    relation.tenant_id,
                    relation.canonical_subject_id,
                )
            return TenantMembership(
                tenant_id=relation.tenant_id,
                canonical_subject_id=relation.canonical_subject_id,
                state=TenantMembershipState.ACTIVE,
                created_at=created_at,
                role=effective_role,
            )
        self._sql.exec(
            "INSERT INTO canonical_tenant_membership "
            "(tenant_id, canonical_subject_id, state, created_at, role) "
            "VALUES (?, ?, ?, ?, ?)",
            relation.tenant_id,
            relation.canonical_subject_id,
            relation.state.value,
            _iso(observed_at),
            relation.role.value if relation.role is not None else None,
        )
        return relation

    def ensure_personal_tenant_membership(
        self,
        *,
        canonical_subject_id: str,
        now: datetime,
        role: TenantMembershipRole | str | None = TenantMembershipRole.OWNER,
    ) -> tuple[CanonicalTenant, TenantMembership]:
        """Resolve or create the subject's one personal tenant membership.

        The whole decision runs in one storage transaction. A Durable Object
        serializes calls, and the CPython host's ``transactionSync`` starts an
        immediate transaction, so two concurrent first logins cannot both see
        zero memberships and mint two personal tenants. Existing memberships
        keep their tenant; a roleless membership is repaired to OWNER. More
        than one active membership is ambiguous and fails closed.
        """
        observed_at = _utc(now, "now")
        subject_ref = self._require_subject_id(canonical_subject_id)
        coerced_role = self._coerce_role(role)

        def operation() -> tuple[CanonicalTenant, TenantMembership]:
            subject_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id FROM canonical_identity_subject "
                    "WHERE canonical_subject_id=?",
                    subject_ref,
                )
            )
            if not subject_rows:
                raise ControlPlaneContractError(
                    "canonical_subject_not_found",
                    "membership requires an existing canonical subject",
                )
            active_tenants = self._active_membership_tenant_ids(subject_ref)
            if len(active_tenants) > 1:
                raise ControlPlaneContractError(
                    "canonical_tenant_membership_ambiguous",
                    "canonical subject has an ambiguous tenant membership",
                )
            if active_tenants:
                tenant = self.get_tenant(tenant_id=active_tenants[0])
                try:
                    existing = self.resolve_active_tenant_membership(
                        tenant_id=tenant.tenant_id,
                        canonical_subject_id=subject_ref,
                        now=observed_at,
                    )
                except ControlPlaneContractError as exc:
                    if exc.code != "canonical_tenant_membership_role_missing":
                        raise
                    existing = None
                if existing is not None:
                    return tenant, existing
            else:
                tenant = self._create_tenant_row(observed_at)
            try:
                relation = TenantMembership(
                    tenant_id=tenant.tenant_id,
                    canonical_subject_id=subject_ref,
                    state=TenantMembershipState.ACTIVE,
                    created_at=observed_at,
                    role=coerced_role,
                )
            except ControlPlaneTenantError as exc:
                raise ControlPlaneContractError(exc.code, exc.message) from exc
            membership = self._assign_tenant_membership_in_transaction(
                relation, observed_at
            )
            return tenant, membership

        return self._storage.transactionSync(operation)

    def revoke_tenant_membership(
        self, *, tenant_id: str, canonical_subject_id: str, now: datetime
    ) -> TenantMembership:
        _utc(now, "now")
        tenant = self.get_tenant(tenant_id=tenant_id)
        rows = _rows(
            self._sql.exec(
                "SELECT state, role, created_at FROM canonical_tenant_membership "
                "WHERE tenant_id=? AND canonical_subject_id=?",
                tenant.tenant_id,
                canonical_subject_id,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_not_found",
                "canonical tenant membership was not found",
            )
        if len(rows) != 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership is ambiguous",
            )
        row = rows[0]
        try:
            role = (
                TenantMembershipRole(str(row["role"]))
                if row.get("role") is not None
                else None
            )
            created_at = _parse_iso(row["created_at"], "created_at")
        except (KeyError, TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership row is invalid",
            ) from exc
        self._sql.exec(
            "UPDATE canonical_tenant_membership SET state=? "
            "WHERE tenant_id=? AND canonical_subject_id=?",
            TenantMembershipState.INACTIVE.value,
            tenant.tenant_id,
            canonical_subject_id,
        )
        try:
            return TenantMembership(
                tenant_id=tenant.tenant_id,
                canonical_subject_id=str(canonical_subject_id),
                state=TenantMembershipState.INACTIVE,
                created_at=created_at,
                role=role,
            )
        except ControlPlaneTenantError as exc:
            raise ControlPlaneContractError(exc.code, exc.message) from exc

    def _active_membership_tenant_ids(self, canonical_subject_id: str) -> list[str]:
        """Deterministic active-tenant view: active membership on an active tenant."""
        rows = _rows(
            self._sql.exec(
                "SELECT m.tenant_id FROM canonical_tenant_membership m "
                "JOIN canonical_tenant t ON t.tenant_id = m.tenant_id "
                "WHERE m.canonical_subject_id=? "
                "AND m.state=? AND t.state=? ORDER BY m.tenant_id",
                canonical_subject_id,
                TenantMembershipState.ACTIVE.value,
                CanonicalTenantState.ACTIVE.value,
            )
        )
        return sorted({str(row["tenant_id"]) for row in rows})

    def resolve_active_tenant_membership(
        self,
        *,
        tenant_id: str,
        canonical_subject_id: str,
        now: datetime,
    ) -> TenantMembership:
        observed_at = _utc(now, "now")
        tenant_ref = self._require_tenant_id(tenant_id)
        subject_ref = self._require_subject_id(canonical_subject_id)
        tenant = self.get_tenant(tenant_id=tenant_ref)
        if tenant.tenant_id != tenant_ref:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant correlation is invalid",
            )
        if tenant.state is not CanonicalTenantState.ACTIVE:
            raise ControlPlaneContractError(
                "canonical_tenant_inactive", "canonical tenant is not active"
            )
        subject_rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id FROM canonical_identity_subject "
                "WHERE canonical_subject_id=?",
                subject_ref,
            )
        )
        if not subject_rows:
            raise ControlPlaneContractError(
                "canonical_subject_not_found",
                "canonical subject was not found",
            )
        if len(subject_rows) != 1 or str(subject_rows[0]["canonical_subject_id"]) != subject_ref:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical subject correlation is invalid",
            )
        rows = _rows(
            self._sql.exec(
                "SELECT tenant_id, canonical_subject_id, state, role, created_at "
                "FROM canonical_tenant_membership "
                "WHERE tenant_id=? AND canonical_subject_id=?",
                tenant_ref,
                subject_ref,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_not_found",
                "canonical tenant membership was not found",
            )
        if len(rows) != 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership is ambiguous",
            )
        row = rows[0]
        if (
            str(row.get("tenant_id")) != tenant_ref
            or str(row.get("canonical_subject_id")) != subject_ref
        ):
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership correlation is invalid",
            )
        try:
            state = TenantMembershipState(str(row["state"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership state is invalid",
            ) from exc
        if state is not TenantMembershipState.ACTIVE:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_inactive",
                "canonical tenant membership is not active",
            )
        raw_role = row.get("role")
        if raw_role is None:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_role_missing",
                "canonical tenant membership has no role",
            )
        try:
            role = TenantMembershipRole(str(raw_role))
        except (TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "canonical_tenant_membership_role_invalid",
                "canonical tenant membership role is invalid",
            ) from exc
        try:
            created_at = _parse_iso(row["created_at"], "created_at")
            if created_at > observed_at:
                raise ControlPlaneContractError(
                    "canonical_tenant_membership_not_yet_active",
                    "canonical tenant membership is not yet active",
                )
            membership = TenantMembership(
                tenant_id=tenant_ref,
                canonical_subject_id=subject_ref,
                state=state,
                created_at=created_at,
                role=role,
            )
        except ControlPlaneTenantError as exc:
            raise ControlPlaneContractError(exc.code, exc.message) from exc
        if (
            membership.tenant_id != tenant_ref
            or membership.canonical_subject_id != subject_ref
        ):
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical tenant membership correlation is invalid",
            )
        return membership

    def establish_auth_session(
        self,
        *,
        product_id: str,
        subject: CanonicalSubjectRef,
        authenticated_at: datetime,
        not_after: datetime,
        now: datetime,
    ) -> AuthSessionSnapshot:
        product = self._require_product(product_id)
        if not isinstance(subject, CanonicalSubjectRef) or subject.subject_type is not SubjectType.USER:
            raise ControlPlaneContractError(
                "identity_authority_subject_invalid",
                "canonical user subject is required",
            )
        authenticated = _utc(authenticated_at, "authenticated_at")
        expires = _utc(not_after, "not_after")
        issued = _utc(now, "now")
        issued = max(issued, authenticated)
        if issued >= expires:
            raise ControlPlaneContractError(
                "identity_authority_session_expired",
                "product authentication evidence is already expired",
            )

        rows = _rows(
            self._sql.exec(
                "SELECT state FROM canonical_product_identity_link "
                "WHERE product_id=? AND canonical_subject_id=?",
                product,
                subject.subject_id,
            )
        )
        if not rows or not any(str(row.get("state")) == IdentityLinkState.ACTIVE.value for row in rows):
            raise ControlPlaneContractError(
                "identity_authority_link_missing",
                "canonical subject has no active link for the caller product",
            )

        session_id = self._new_ref("sess_", 16)
        # Server-side tenant enrichment (#2176): exactly one active
        # membership resolves to its tenant; zero or multiple resolve to
        # None. The store never auto-selects an ambiguous tenant and never
        # trusts a caller-asserted tenant value.
        memberships = self._active_membership_tenant_ids(subject.subject_id)
        tenant_id = memberships[0] if len(memberships) == 1 else None
        snapshot = AuthSessionSnapshot(
            session_id=session_id,
            product_id=product,
            subject=subject,
            issued_at=issued,
            expires_at=expires,
            state=AuthSessionState.ACTIVE,
            revision=1,
            tenant_id=tenant_id,
        )
        self._sql.exec(
            "INSERT INTO canonical_auth_session "
            "(session_id, product_id, subject_type, subject_id, issued_at, expires_at, state, revision, tenant_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            snapshot.session_id,
            snapshot.product_id,
            snapshot.subject.subject_type.value,
            snapshot.subject.subject_id,
            _iso(snapshot.issued_at),
            _iso(snapshot.expires_at),
            snapshot.state.value,
            snapshot.revision,
            tenant_id,
        )
        return snapshot

    def revoke_auth_session(
        self,
        *,
        product_id: str,
        session_id: str,
        now: datetime,
        reason_code: str = "user_logout",
    ) -> AuthSessionSnapshot:
        """Revoke exactly one canonical auth session (#5225).

        The single canonical session store is the revocation authority: a product
        logout materializes the existing terminal REVOKE transition here instead
        of minting a second, parallel session or logout registry. No other
        session of the same subject is touched, so a second device that signed in
        normally keeps its own session.

        The transition is applied through the canonical
        :func:`apply_auth_session_transition` contract, so expiry/revocation stay
        monotonic and a terminal session can never reactivate in place.

        Revocation is idempotent: a session that is already REVOKED (or EXPIRED)
        is returned unchanged instead of raising, so a repeated logout is safe.
        """

        product = self._require_product(product_id)
        if not isinstance(session_id, str) or not _SAFE_ID_RE.fullmatch(session_id):
            raise ControlPlaneContractError(
                "invalid_identity_authority",
                "session_id must be a bounded safe identifier",
            )
        rows = _rows(
            self._sql.exec(
                "SELECT session_id, product_id, subject_type, subject_id, issued_at, "
                "expires_at, state, revision, tenant_id FROM canonical_auth_session "
                "WHERE session_id=?",
                session_id,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_auth_session_not_found",
                "canonical auth session was not found",
            )
        if len(rows) != 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical auth session is ambiguous",
            )
        snapshot = self._session_from_row(rows[0])
        if snapshot.product_id != product:
            # A session of another product is never revocable through this
            # product's authority, so a product-scoped caller cannot end a
            # foreign session.
            raise ControlPlaneContractError(
                "identity_authority_product_mismatch",
                "caller product is not authorized by this identity authority",
            )
        if snapshot.state is not AuthSessionState.ACTIVE:
            # Already terminal (revoked or expired): revocation is idempotent and
            # the current state is the truthful answer.
            return snapshot
        occurred_at = _utc(now, "now")
        if occurred_at < snapshot.issued_at:
            # A transition cannot occur before issuance; the server clock is
            # authoritative and is never backdated by a caller.
            occurred_at = snapshot.issued_at
        transition = AuthSessionTransition(
            event_id=self._new_ref("ev_", 16),
            session_id=snapshot.session_id,
            kind=AuthSessionTransitionKind.REVOKE,
            occurred_at=occurred_at,
            from_revision=snapshot.revision,
            reason_code=reason_code,
        )
        applied = apply_auth_session_transition(snapshot, transition)
        self._sql.exec(
            "UPDATE canonical_auth_session SET state=?, revision=? WHERE session_id=?",
            applied.current.state.value,
            applied.current.revision,
            snapshot.session_id,
        )
        return applied.current

    def _revoke_snapshot(
        self,
        snapshot: AuthSessionSnapshot,
        *,
        now: datetime,
        reason_code: str,
    ) -> AuthSessionSnapshot:
        """Materialize the terminal REVOKE transition of one session row."""

        occurred_at = _utc(now, "now")
        if occurred_at < snapshot.issued_at:
            occurred_at = snapshot.issued_at
        transition = AuthSessionTransition(
            event_id=self._new_ref("ev_", 16),
            session_id=snapshot.session_id,
            kind=AuthSessionTransitionKind.REVOKE,
            occurred_at=occurred_at,
            from_revision=snapshot.revision,
            reason_code=reason_code,
        )
        applied = apply_auth_session_transition(snapshot, transition)
        self._sql.exec(
            "UPDATE canonical_auth_session SET state=?, revision=? WHERE session_id=?",
            applied.current.state.value,
            applied.current.revision,
            snapshot.session_id,
        )
        return applied.current

    def revoke_all_auth_sessions_for_product_user(
        self,
        *,
        product_id: str,
        product_user_id: str,
        now: datetime,
        reason_code: str = "credential_reset",
    ) -> list[AuthSessionSnapshot]:
        """Revoke every canonical auth session of one product user (#5441).

        A lost-password reset has to end every session that the replaced
        credential could still authenticate, on every device. The single
        canonical session store is the only revocation authority, so the
        revocation happens here instead of in a second, product-local session
        registry.

        The canonical subject is derived from the server-owned identity link.
        No caller-supplied subject, provider, provider_subject, tenant or clock
        is trusted: the caller names the product and the product user, and this
        method resolves the subject and the sessions itself.

        Already terminal rows (revoked or expired) are left untouched, so the
        method is idempotent and safe to retry.
        """

        product = self._require_product(product_id)
        user_ref = _product_user_id(product_user_id)
        link_rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                "WHERE product_id=? AND product_user_id=?",
                product,
                user_ref,
            )
        )
        if not link_rows:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_found",
                "canonical product identity link was not found",
            )
        active_subjects: list[str] = []
        for row in link_rows:
            try:
                state = IdentityLinkState(str(row["state"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link state is invalid",
                ) from exc
            if state is IdentityLinkState.ACTIVE:
                active_subjects.append(str(row["canonical_subject_id"]))
        if len(active_subjects) > 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link is ambiguous",
            )
        if not active_subjects:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_active",
                "canonical product identity link is not active",
            )
        subject_ref = self._require_subject_id(active_subjects[0])
        session_rows = _rows(
            self._sql.exec(
                "SELECT session_id, product_id, subject_type, subject_id, issued_at, "
                "expires_at, state, revision, tenant_id FROM canonical_auth_session "
                "WHERE product_id=? AND subject_id=?",
                product,
                subject_ref,
            )
        )
        revoked: list[AuthSessionSnapshot] = []
        for row in session_rows:
            snapshot = self._session_from_row(row)
            if snapshot.state is not AuthSessionState.ACTIVE:
                continue
            revoked.append(
                self._revoke_snapshot(snapshot, now=now, reason_code=reason_code)
            )
        return revoked

    @staticmethod
    def _session_from_row(row: dict[str, Any]) -> AuthSessionSnapshot:
        """Decode one canonical_auth_session row under the canonical contract.

        Every stored field is validated here — session id, product, subject type
        and id, both timestamps, state, revision and tenant — so a malformed row
        can never be quietly reinterpreted as "no session". Any invalid shape
        raises ``identity_authority_storage_error``; the caller decides whether
        that means "this row cannot be a candidate" or "fail the whole read".
        """

        try:
            raw_tenant = row.get("tenant_id", None)
            return AuthSessionSnapshot(
                session_id=str(row["session_id"]),
                product_id=str(row["product_id"]),
                subject=CanonicalSubjectRef(
                    subject_type=SubjectType(str(row["subject_type"])),
                    subject_id=str(row["subject_id"]),
                ),
                issued_at=_parse_iso(row["issued_at"], "issued_at"),
                expires_at=_parse_iso(row["expires_at"], "expires_at"),
                state=AuthSessionState(str(row["state"])),
                revision=int(row["revision"]),
                tenant_id=str(raw_tenant) if raw_tenant is not None else None,
            )
        except (KeyError, TypeError, ValueError) as exc:
            # ControlPlaneContractError subclasses ValueError, so this also
            # normalizes the field-level contract errors into the one canonical
            # corruption code.
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical auth session row is invalid",
            ) from exc

    def resolve_auth_session(self, *, session_id: str) -> AuthSessionSnapshot:
        if not isinstance(session_id, str) or not _SAFE_ID_RE.fullmatch(session_id):
            raise ControlPlaneContractError(
                "invalid_identity_authority",
                "session_id must be a bounded safe identifier",
            )
        rows = _rows(
            self._sql.exec(
                "SELECT session_id, product_id, subject_type, subject_id, issued_at, expires_at, state, revision, tenant_id "
                "FROM canonical_auth_session WHERE session_id=?",
                session_id,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_auth_session_not_found",
                "canonical auth session was not found",
            )
        if len(rows) != 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical auth session is ambiguous",
            )
        row = rows[0]
        return self._session_from_row(row)

    def resolve_current_auth_session_for_product_user(
        self,
        *,
        product_id: str,
        product_user_id: str,
        now: datetime,
    ) -> AuthSessionSnapshot:
        """Resolve the CURRENT active canonical session for one product user (#3243).

        A read-only companion to :meth:`resolve_auth_session`. That one is
        keyed by a caller-held ``session_id``; this one is server-derived and
        takes no session reference at all, so a subsequent server-side request
        can re-resolve the same canonical session without any product-local
        shadow of it.

        Flow, entirely inside this private Durable Object:

        1. ``product_id`` passes the allowlist and ``product_user_id`` the
           existing bounded-identifier check — the caller cannot widen either;
        2. the ACTIVE ``canonical_product_identity_link`` row for that exact
           ``(product_id, product_user_id)`` yields the canonical subject id;
        3. ``canonical_auth_session`` is read for that ``(product_id,
           subject_id)`` pair, served by the existing index;
        4. state, expiry, ordering and ``LIMIT 1`` are applied by SQL itself
           against the ``(product_id, subject_id, state, expires_at)`` index, in
           the same order the Python selection used: ``issued_at``, then
           ``revision``, then ``session_id``;
        5. that single winning row is decoded under the canonical contract.

        Repeated logins can leave more than one ACTIVE session, so multiple
        active rows are not an error: the newest is selected deterministically.
        An expired or revoked row is never a fallback, and when nothing is
        active this fails closed. Rows that cannot be candidates are filtered by
        SQL and never decoded; the winning row is still decoded, so a malformed
        selected row fails the read rather than reading as an absent session.

        ``resolve_auth_session(session_id)`` is unchanged; this is a separate
        lookup and neither creates, extends, revokes nor writes any row.
        """

        product = self._require_product(product_id)
        user_id = _product_user_id(product_user_id)
        observed_at = _utc(now, "now")

        link_rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                "WHERE product_id=? AND product_user_id=?",
                product,
                user_id,
            )
        )
        if len(link_rows) > 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link is ambiguous",
            )
        if not link_rows:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_found",
                "canonical product identity link was not found",
            )
        link_state = str(link_rows[0]["state"])
        try:
            parsed_link_state = IdentityLinkState(link_state)
        except ValueError as exc:
            # ControlPlaneContractError subclasses ValueError, so an unparsable
            # state is converted here and nothing below is swallowed.
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link state is invalid",
            ) from exc
        if parsed_link_state is not IdentityLinkState.ACTIVE:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_active",
                "canonical product identity link is not active",
            )
        canonical_subject_id = str(link_rows[0]["canonical_subject_id"])

        issued_key = _iso_sort_key("issued_at")
        expires_key = _iso_sort_key("expires_at")
        session_rows = _rows(
            self._sql.exec(
                "SELECT session_id, product_id, subject_type, subject_id, issued_at, "
                "expires_at, state, revision, tenant_id FROM canonical_auth_session "
                f"WHERE product_id=? AND subject_id=? AND state=? AND {expires_key} > ? "
                f"ORDER BY {issued_key} DESC, revision DESC, session_id DESC LIMIT 1",
                product,
                canonical_subject_id,
                AuthSessionState.ACTIVE.value,
                _iso_sort_bound(observed_at),
            )
        )
        if not session_rows:
            raise ControlPlaneContractError(
                "canonical_auth_session_not_found",
                "no active canonical auth session exists for this product user",
            )
        # #3243 integrity: the selected row is decoded under the canonical
        # contract, so a malformed newest row is corruption and never reads as
        # an absent session.
        snapshot = self._session_from_row(session_rows[0])
        if snapshot.product_id != product or snapshot.subject.subject_id != canonical_subject_id:
            # The query is scoped to exactly this product and subject; a row
            # that disagrees is corruption too.
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical auth session row is out of scope",
            )
        return snapshot

    def resolve_canonical_subject_for_product_user(
        self,
        *,
        product_id: str,
        product_user_id: str,
    ) -> str:
        """Read-only forward lookup: product user -> canonical subject (PR-B).

        ``resolve_or_create_product_link`` stays the only writer; this never
        creates, extends or rebinds a row. Exactly one row must exist for the
        product user and it must be ACTIVE: no row is
        `canonical_product_identity_link_not_found`, a non-active row is
        `canonical_product_identity_link_not_active`, and several rows are an
        ambiguous-storage error. The caller supplies only the product and the
        product user; the link state is the only authority.
        """
        product = self._require_product(product_id)
        user_id = _product_user_id(product_user_id)
        rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                "WHERE product_id=? AND product_user_id=?",
                product,
                user_id,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_found",
                "canonical product identity link was not found",
            )
        if len(rows) > 1:  # tier-limit-keep: 3 one link per product user is the storage contract
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link is ambiguous",
            )
        try:
            state = IdentityLinkState(str(rows[0]["state"]))
        except (KeyError, TypeError, ValueError) as exc:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link state is invalid",
            ) from exc
        if state is not IdentityLinkState.ACTIVE:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_active",
                "canonical product identity link is not active",
            )
        return self._require_subject_id(str(rows[0]["canonical_subject_id"]))

    def resolve_product_user_for_subject(
        self,
        *,
        product_id: str,
        canonical_subject_id: str,
    ) -> str:
        """Read-only reverse lookup: canonical subject -> product user id (#3247).

        The forward direction (``resolve_or_create_product_link``) is the only
        writer of ``canonical_product_identity_link``; this resolver never
        creates, extends, revokes or rebinds a row. It answers exactly one
        question for a server-owned background lane — "which product user is
        linked to this canonical subject for this product" — and fails closed
        on every other outcome:

        1. ``product_id`` passes the allowlist and ``canonical_subject_id`` the
           exact bounded-subject check, so neither can be widened;
        2. rows are read for the exact ``(product_id, canonical_subject_id)``
           pair served by ``idx_canonical_product_link_subject``;
        3. no row at all is ``canonical_product_identity_link_not_found``;
        4. an unparsable or malformed row is storage corruption, never an
           absent link;
        5. exactly one ACTIVE link must remain; zero ACTIVE rows are
           ``canonical_product_identity_link_not_active`` and more than one is
           an ambiguous-storage error.

        No provider, provider_subject, product-user assertion or clock is
        accepted from the caller: the link state is the only authority.
        """

        product = self._require_product(product_id)
        subject_ref = self._require_subject_id(canonical_subject_id)
        rows = _rows(
            self._sql.exec(
                "SELECT product_user_id, state FROM canonical_product_identity_link "
                "WHERE product_id=? AND canonical_subject_id=?",
                product,
                subject_ref,
            )
        )
        if not rows:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_found",
                "canonical product identity link was not found",
            )
        active_users: list[str] = []
        for row in rows:
            try:
                state = IdentityLinkState(str(row["state"]))
            except (KeyError, TypeError, ValueError) as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link state is invalid",
                ) from exc
            try:
                user_id = _product_user_id(row.get("product_user_id"))
            except ControlPlaneContractError as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link row is invalid",
                ) from exc
            if state is IdentityLinkState.ACTIVE:
                active_users.append(user_id)
        if len(active_users) > 1:
            raise ControlPlaneContractError(
                "identity_authority_storage_error",
                "canonical product identity link is ambiguous",
            )
        if not active_users:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_active",
                "canonical product identity link is not active",
            )
        return active_users[0]

    def list_active_product_links_for_subject(
        self, *, canonical_subject_id: str
    ) -> list[dict[str, str]]:
        """Return the server-owned active product links for one canonical subject."""
        subject_ref = self._require_subject_id(canonical_subject_id)
        rows = _rows(
            self._sql.exec(
                "SELECT product_id, product_user_id, state "
                "FROM canonical_product_identity_link WHERE canonical_subject_id=?",
                subject_ref,
            )
        )
        links: list[dict[str, str]] = []
        seen: set[str] = set()
        for row in rows:
            try:
                # A link-only product's row is a valid row: refusing it here
                # would fail the whole listing for that subject (#7541).
                product = self._require_link_product(row.get("product_id"))
                product_user_id = _product_user_id(row.get("product_user_id"))
                state = IdentityLinkState(str(row["state"]))
            except (ControlPlaneContractError, KeyError, TypeError, ValueError) as exc:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link row is invalid",
                ) from exc
            if product in seen and state is IdentityLinkState.ACTIVE:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            if state is IdentityLinkState.ACTIVE:
                seen.add(product)
                links.append({
                    "product_id": product,
                    "product_user_id": product_user_id,
                    "state": state.value,
                })
        links.sort(key=lambda item: (item["product_id"], item["product_user_id"]))
        return links

    def account_deletion_recorded(self, *, canonical_subject_id: str) -> bool:
        """Read-only: was this account number removed by account deletion (#7542).

        ``remove_product_link`` keeps only the hash of a deleted account
        number. A caller that keys on the account number can therefore tell
        "this account was deleted" from "this account never existed" without
        the store keeping the number itself. The audit row is pruned after its
        retention window; from then on the account simply reads as absent.
        Nothing is written.
        """

        subject_ref = self._require_subject_id(canonical_subject_id)
        rows = _rows(
            self._sql.exec(
                "SELECT user_id_hash FROM canonical_account_deletion_audit "
                "WHERE user_id_hash=?",
                hashlib.sha256(subject_ref.encode("utf-8")).hexdigest(),
            )
        )
        return bool(rows)

    def subject_removed_by_account_deletion(
        self, *, canonical_subject_id: str, now: datetime
    ) -> bool:
        """Read-only: is this account number gone because account deletion removed it (#7604).

        True only when both hold at ``now``:

        * no ``canonical_identity_subject`` row carries the number, and
        * ``canonical_account_deletion_audit`` holds the number's hash (the same
          SHA-256 ``remove_product_link`` writes) inside the 365-day window that
          ``remove_product_link`` and the deletion-audit alarm prune with.

        A number that is still stored, one never issued and one absent for any
        other reason all read False. A row past the window reads False even
        while the alarm has not removed it yet, so the answer turns False at the
        same instant ``remove_product_link`` stops reporting ``already_deleted``.
        Only SELECT is issued: nothing is written, pruned or extended, and the
        number itself is not stored.
        """

        subject_ref = self._require_subject_id(canonical_subject_id)
        observed_at = _utc(now, "now")
        subject_rows = _rows(
            self._sql.exec(
                "SELECT canonical_subject_id FROM canonical_identity_subject "
                "WHERE canonical_subject_id=?",
                subject_ref,
            )
        )
        if subject_rows:
            return False
        # ``deleted_at >= bound`` is exactly the rows ``deleted_at < bound`` keeps.
        audit_rows = _rows(
            self._sql.exec(
                "SELECT user_id_hash FROM canonical_account_deletion_audit "
                "WHERE user_id_hash=? AND deleted_at >= ?",
                hashlib.sha256(subject_ref.encode("utf-8")).hexdigest(),
                _iso(observed_at - timedelta(days=365)),
            )
        )
        return len(audit_rows) == 1

    def _revoke_subject_sessions(
        self, *, subject_id: str, now: datetime, product_id: str | None = None,
        reason_code: str = "account_deletion",
    ) -> int:
        query = (
            "SELECT session_id, product_id, subject_type, subject_id, issued_at, "
            "expires_at, state, revision, tenant_id FROM canonical_auth_session "
            "WHERE subject_type=? AND subject_id=?"
        )
        args: tuple[Any, ...] = (SubjectType.USER.value, subject_id)
        if product_id is not None:
            query += " AND product_id=?"
            args += (product_id,)
        rows = _rows(self._sql.exec(query, *args))
        revoked = 0
        for row in rows:
            snapshot = self._session_from_row(row)
            if snapshot.state is not AuthSessionState.ACTIVE:
                continue
            self._revoke_snapshot(snapshot, now=now, reason_code=reason_code)
            revoked += 1
        return revoked

    def _removal_target(self, product_id, product_user_id, canonical_subject_id,
                        account_deletion_operation_id):
        product = self._require_link_product(product_id)
        if product not in self._removable_product_ids:
            raise ControlPlaneContractError(
                "identity_authority_product_mismatch", "product link removal is not enabled",
            )
        user_ref = _product_user_id(product_user_id)
        subject_ref = self._require_subject_id(canonical_subject_id)
        if account_deletion_operation_id is not None and (
            not isinstance(account_deletion_operation_id, str)
            or re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
                account_deletion_operation_id,
            ) is None
        ):
            raise ControlPlaneContractError(
                "invalid_identity_authority", "account deletion operation identifier is invalid",
            )
        return product, user_ref, subject_ref

    def validate_product_link_removal(
        self, *, product_id: str, product_user_id: str, canonical_subject_id: str,
        account_deletion_operation_id: str | None = None,
    ) -> None:
        """Read-only policy and ownership check before any product data is erased.

        This does not reserve the link or replace the last-link preparation
        required by the actual removal. No audit pruning or session mutation.
        """
        product, user_ref, subject_ref = self._removal_target(
            product_id, product_user_id, canonical_subject_id, account_deletion_operation_id,
        )
        rows = _rows(self._sql.exec(
            "SELECT l.canonical_subject_id, l.state FROM canonical_product_identity_link l "
            "JOIN canonical_identity_subject s ON s.canonical_subject_id=l.canonical_subject_id "
            "WHERE l.product_id=? AND l.product_user_id=?", product, user_ref,
        ))
        if len(rows) != 1:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_found", "active product link was not found",
            )
        if rows[0].get("canonical_subject_id") != subject_ref:
            raise ControlPlaneContractError(
                "identity_rebind_forbidden", "product link belongs to a different canonical subject",
            )
        if rows[0].get("state") != IdentityLinkState.ACTIVE.value:
            raise ControlPlaneContractError(
                "canonical_product_identity_link_not_active", "product link is not active",
            )

    def remove_product_link(
        self,
        *,
        product_id: str,
        product_user_id: str,
        canonical_subject_id: str,
        account_deletion_operation_id: str | None = None,
        now: datetime,
    ) -> dict[str, Any]:
        """Unlink after product data deletion; destroy the subject on its last link.

        The local service must finish its own deletion before calling this
        method. Link removal and last-link finalization are one SQLite
        transaction, so retries cannot leave a half-removed Control Plane
        identity. The deletion audit stores only a subject hash and timestamp.
        """
        product, user_ref, subject_ref = self._removal_target(
            product_id, product_user_id, canonical_subject_id, account_deletion_operation_id,
        )
        observed_at = _utc(now, "now")
        audit_hash = hashlib.sha256(subject_ref.encode("utf-8")).hexdigest()

        def operation() -> dict[str, Any]:
            self._sql.exec(
                "DELETE FROM canonical_account_deletion_audit WHERE deleted_at < ?",
                _iso(observed_at - timedelta(days=365)),
            )
            subject_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id FROM canonical_identity_subject "
                    "WHERE canonical_subject_id=?",
                    subject_ref,
                )
            )
            if not subject_rows:
                audit_rows = _rows(
                    self._sql.exec(
                        "SELECT user_id_hash, deleted_at FROM canonical_account_deletion_audit "
                        "WHERE user_id_hash=?",
                        audit_hash,
                    )
                )
                if len(audit_rows) == 1:
                    return {
                        "removed": False,
                        "remaining_links": 0,
                        "common_account_deleted": True,
                        "revoked_sessions": 0,
                        "already_deleted": True,
                    }
                raise ControlPlaneContractError(
                    "canonical_subject_not_found",
                    "canonical subject was not found",
                )

            link_rows = _rows(
                self._sql.exec(
                    "SELECT canonical_subject_id, state FROM canonical_product_identity_link "
                    "WHERE product_id=? AND product_user_id=?",
                    product,
                    user_ref,
                )
            )
            if len(link_rows) > 1:
                raise ControlPlaneContractError(
                    "identity_authority_storage_error",
                    "canonical product identity link is ambiguous",
                )
            active_before_rows = _rows(
                self._sql.exec(
                    "SELECT product_id, product_user_id FROM canonical_product_identity_link "
                    "WHERE canonical_subject_id=? AND state=?",
                    subject_ref,
                    IdentityLinkState.ACTIVE.value,
                )
            )
            state = None
            linked_subject = None
            if link_rows:
                linked_subject = self._require_subject_id(
                    str(link_rows[0].get("canonical_subject_id", ""))
                )
                try:
                    state = IdentityLinkState(str(link_rows[0]["state"]))
                except (KeyError, TypeError, ValueError) as exc:
                    raise ControlPlaneContractError(
                        "identity_authority_storage_error",
                        "canonical product identity link state is invalid",
                    ) from exc
                if linked_subject != subject_ref:
                    raise ControlPlaneContractError(
                        "identity_rebind_forbidden",
                        "product link belongs to a different canonical subject",
                    )

            remaining_after_unlink = len(active_before_rows) - int(
                bool(link_rows) and state is IdentityLinkState.ACTIVE
            )
            if remaining_after_unlink <= 0 and account_deletion_operation_id is None:
                raise ControlPlaneContractError(
                    "account_deletion_unprepared",
                    "last product link requires prepared Auth session revocation",
                )

            revoked_sessions = 0
            if link_rows:
                if state is IdentityLinkState.ACTIVE:
                    revoked_sessions = self._revoke_subject_sessions(
                        subject_id=subject_ref, now=observed_at, product_id=product
                    )
                self._sql.exec(
                    "DELETE FROM canonical_product_identity_link "
                    "WHERE product_id=? AND product_user_id=? AND canonical_subject_id=?",
                    product,
                    user_ref,
                    subject_ref,
                )

            active_rows = _rows(
                self._sql.exec(
                    "SELECT product_id, product_user_id FROM canonical_product_identity_link "
                    "WHERE canonical_subject_id=? AND state=?",
                    subject_ref,
                    IdentityLinkState.ACTIVE.value,
                )
            )
            if active_rows:
                return {
                    "removed": bool(link_rows),
                    "remaining_links": len(active_rows),
                    "common_account_deleted": False,
                    "revoked_sessions": revoked_sessions,
                    "already_deleted": False,
                }

            revoked_sessions += self._revoke_subject_sessions(
                subject_id=subject_ref, now=observed_at
            )
            self._sql.exec(
                "DELETE FROM canonical_tenant_membership WHERE canonical_subject_id=?",
                subject_ref,
            )
            self._sql.exec(
                "DELETE FROM canonical_identity_subject WHERE canonical_subject_id=?",
                subject_ref,
            )
            self._sql.exec(
                "DELETE FROM canonical_product_identity_link WHERE canonical_subject_id=?",
                subject_ref,
            )
            self._sql.exec(
                "INSERT INTO canonical_account_deletion_audit (user_id_hash, deleted_at) "
                "VALUES (?, ?) ON CONFLICT(user_id_hash) DO UPDATE SET deleted_at=excluded.deleted_at",
                audit_hash,
                _iso(observed_at),
            )
            return {
                "removed": bool(link_rows),
                "remaining_links": 0,
                "common_account_deleted": True,
                "revoked_sessions": revoked_sessions,
                "already_deleted": False,
            }

        return self._storage.transactionSync(operation)

    def prune_expired_deletion_audits(self, *, now: datetime) -> None:
        observed_at = _utc(now, "now")
        self._sql.exec(
            "DELETE FROM canonical_account_deletion_audit WHERE deleted_at < ?",
            _iso(observed_at - timedelta(days=365)),
        )

    def next_deletion_audit_expiry(self) -> datetime | None:
        rows = _rows(
            self._sql.exec(
                "SELECT MIN(deleted_at) AS first_deleted_at FROM canonical_account_deletion_audit"
            )
        )
        value = rows[0].get("first_deleted_at") if rows else None
        if not isinstance(value, str) or not value:
            return None
        return _parse_iso(value, "deleted_at") + timedelta(days=365)

    def safe_dict(self) -> dict[str, Any]:
        return {
            "canonical_identity_authority": True,
            "sqlite_durable_object": True,
            "provider_subject_persisted": False,
            "provider_subject_hmac_fingerprint_only": True,
            "product_shadow_authoritative": False,
            "allowed_product_ids": sorted(self._allowed_product_ids),
            "link_only_product_ids": sorted(self._link_only_product_ids),
            "removable_product_ids": sorted(self._removable_product_ids),
            "public_http": False,
            "canonical_tenant_producer": True,
            "tenant_membership_authority": True,
            "membership_role_authority": True,
            "default_membership_role": False,
            "sessionless_membership_resolver": True,
            "auth_session_tenant_enrichment": True,
            "request_asserted_tenant_authority": False,
            "default_tenant": False,
            "schema_version": SCHEMA_VERSION,
        }
