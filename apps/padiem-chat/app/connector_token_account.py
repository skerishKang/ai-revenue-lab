"""The account behind a verified connector token, for the PC tools only.

The PC tools ask the identity authority for the member's live web login. A
connector outlives that login, so this module answers the same question from the
connector's own proof instead: the bearer token this request already verified.

* ``remember_verified_connector_token`` is called by the bearer check alone, after
  the token and its PC link passed. No request body, tool argument or header can
  name an owner here.
* ``connector_token_account`` asks the authority for that owner's account and PC
  scope. Off, no proof, another owner, a refusal or no answer all mean no account.

It never creates, extends or revives a login. The result is not an auth session:
its ``session_id`` is a random handle the authority has never issued, so any lane
that does not explicitly know this module refuses it.
"""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import secrets
from typing import Any, Awaitable, Callable

from padiem_control_plane.contracts import CanonicalSubjectRef, SubjectType

from .chat_pc_errors import ChatPCDriveError
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)
_SEAL = object()
#: The owner refusals that say the member's login could not be used. The authority
#: judges the account again before the token's proof is accepted for any of them.
_LOGIN_REFUSALS = frozenset({
    "chat_pc_login_expired", "chat_pc_b54_session_expired", "chat_pc_identity_unavailable",
})


@dataclass(frozen=True, slots=True)
class VerifiedConnectorToken:
    """One live connector token, as the credential store just proved it."""

    owner_id: str = field(repr=False)
    token_id: str = field(repr=False)
    seal: Any = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if (self.seal is not _SEAL
                or not all(isinstance(v, str) and v for v in (self.owner_id, self.token_id))):
            raise ValueError("verified_connector_token_required")


@dataclass(frozen=True, slots=True)
class ConnectorTokenAccount:
    """The authority's answer for one verified token owner, for one request."""

    owner_id: str = field(repr=False)
    subject: CanonicalSubjectRef = field(repr=False)
    tenant_id: str = field(repr=False)
    account_ref: str = field(repr=False)
    workspace_ref: str = field(repr=False)
    session_id: str = field(repr=False)
    seal: Any = field(repr=False, compare=False, default=None)

    def __post_init__(self) -> None:
        if self.seal is not _SEAL:
            raise ValueError("verified_connector_token_required")
        if not self.subject.subject_id.startswith("sub_"):
            raise ValueError("connector_token_account_invalid")

    def owner_scope(self) -> dict[str, str]:
        return {"account_ref": self.account_ref, "workspace_ref": self.workspace_ref,
                "owner_subject_id": self.subject.subject_id}


# Each HTTP request runs in its own task, so neither value outlives its request.
_token: ContextVar[VerifiedConnectorToken | None] = ContextVar("verified_connector_token", default=None)
_account: ContextVar[ConnectorTokenAccount | None] = ContextVar("connector_token_account", default=None)


def connector_token_account_enabled(state: Any) -> bool:
    return getattr(getattr(state, "settings", None), "connector_token_account_enabled", False) is True


def remember_verified_connector_token(*, owner_id: Any, token_id: Any) -> None:
    """The bearer check's hook: the credential store has just accepted this token."""
    _account.set(None)
    _token.set(VerifiedConnectorToken(owner_id=owner_id, token_id=token_id, seal=_SEAL))


def forget_connector_token() -> None:
    _token.set(None)
    _account.set(None)


async def connector_token_account(state: Any, *, owner_id: str) -> ConnectorTokenAccount | None:
    """This request's token owner as an account, or None. Never raises a refusal."""
    if not connector_token_account_enabled(state):
        return None
    token = _token.get()
    if token is None or token.owner_id != owner_id:
        return None
    known = _account.get()
    if known is not None and known.owner_id == owner_id:
        return known
    lookup = getattr(getattr(state, "control_plane_identity_authority", None),
                     "resolve_connector_account_for_product_user", None)
    if not callable(lookup):
        return None
    try:
        wire = await lookup(product_user_id=owner_id)
        account = ConnectorTokenAccount(
            owner_id=owner_id,
            subject=CanonicalSubjectRef(subject_type=SubjectType.USER, subject_id=wire["canonical_subject_id"]),
            tenant_id=wire["tenant_id"], account_ref=wire["account_ref"],
            workspace_ref=wire["workspace_ref"],
            session_id="connector-token." + secrets.token_hex(16), seal=_SEAL,
        )
    except Exception as exc:
        log_swallowed_failure(_LOG, event="connector_token_account", stage="lookup", exc=exc)
        return None
    _account.set(account)
    return account


def granted_account(
    *, owner_id: str | None = None, session_id: str | None = None,
) -> ConnectorTokenAccount | None:
    """The account this request already proved, by its owner or its exact handle."""
    account = _account.get()
    if account is None:
        return None
    if session_id is not None:
        return account if session_id == account.session_id else None
    return account if owner_id is not None and owner_id == account.owner_id else None


async def resolve_connector_owner(
    request: Any, owner_id: str, resolver: Callable[..., Awaitable[tuple[Any, str, str]]],
) -> tuple[Any, str, str]:
    """The PC tools' owner: the live login first, then the token's own account.

    A live login answers exactly as before. Only when it cannot be used does the
    verified token stand in, and a token that proves nothing keeps the refusal.
    """
    try:
        return await resolver(request, owner_id)
    except ChatPCDriveError as exc:
        if exc.code not in _LOGIN_REFUSALS:
            raise
        account = await connector_token_account(request.app.state, owner_id=owner_id)
        if account is None:
            raise
        return account, account.subject.subject_id, account.tenant_id
