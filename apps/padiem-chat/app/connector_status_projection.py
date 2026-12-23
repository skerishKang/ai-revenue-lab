"""#2830 Phase A / B-1C backend connector status projection (B62 chat).

Two truths are published from strictly separate axes and are never merged:

1. PLATFORM SUPPORT TRUTH — which READ capabilities the shared platform
   supports today. Canonical contract facts are read from the existing
   network-free Core capability snapshots in ``packages/padiem-ai-core``
   (reused, never copied or reimplemented).
2. WORKSPACE CONNECTED/AUTHORIZED TRUTH — whether a specific workspace is
   actually connected.

For the workspace axis this module is the *projection* only; it never becomes a
workspace authority. It has exactly two sources:

* **No trusted canonical session** (anonymous, or a signed-in session whose
  canonical identity/workspace cannot be resolved). Every row reports
  ``workspace_state="unverified"`` with a closed ``workspace_reason``. The
  projection never guesses ``connected``; a row is only ever
  ``not_connected`` when a trusted authority said so explicitly — either by
  reporting the connector's state, or (CTO decision, #7440) by definitively
  answering that no canonical connector workspace exists for the session's
  subject, which means no connector connect was ever started. Every other
  failure stays ``unverified`` so an operational fault is never disguised.
* **Trusted canonical session** (B-1C). B62 **product authentication is proven
  first** (``auth_ready`` + a live product profile), and only then is the signed
  B62 product session resolved through the existing Control Plane identity
  shadow to a canonical ``auth_session_id``; the existing B-1B private
  composition (``compose_workspace_connector_truth``) yields bounded
  Gmail / Drive / Calendar truth. Only ``workspace_state`` and
  ``workspace_reason`` are updated from it — the private rows are never
  published verbatim.

A signed cookie is never sufficient on its own. ``COOKIE_UID_PRESENT !=
PRODUCT_USER_AUTHENTICATED``: a stale or deleted product user degrades to the
anonymous Phase-A projection and reaches no canonical private authority at all.

The reviewed workspace-truth scope is Gmail, Google Drive and Google Calendar,
mapped through an explicit closed table to the Core canonical connector ids.
Calendar uses the dedicated identity-free private Calendar presence RPC; the
default Gmail/Drive RPC is not widened. Telegram and Slack keep ``unverified``
because no trusted workspace authority exists for them here.

``workspace_state_authority`` is ``True`` only when canonical truth actually
participated in this response, i.e. at least one reviewed row was updated from a
trusted authority. It does **not** mean "every connector has workspace
authority" — each row's own ``workspace_state`` is the final truth source.

The response is a bounded projection: no secret, no raw account/provider
identifier, no credential binding, no OAuth payload, no authorization URL,
no provider/Core scope material, no SEND/WRITE tool identity. SEND/WRITE is
simply not projected as authority anywhere. Reading connector truth never
promotes to SEND/WRITE authority.

No provider call, no OAuth call, no D1 lookup and no workspace identity lookup
happens on the anonymous path; the only private reads on the authenticated path
are the two existing Control Plane Service Binding RPCs reached through the
already-wired ``app.state`` authorities.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from padiem_ai_core.calendar_capability import (
    CALENDAR_CONNECTOR_ID,
    calendar_capability_snapshot,
)
from padiem_ai_core.connectors import GMAIL_CONNECTOR_ID
from padiem_ai_core.drive_capability import DRIVE_CONNECTOR_ID, drive_capability_snapshot
from padiem_ai_core.gmail_capability import gmail_capability_snapshot
from padiem_ai_core.slack_capability import SLACK_CONNECTOR_ID, slack_capability_snapshot
from padiem_ai_core.telegram_capability import (
    TELEGRAM_CONNECTOR_ID,
    telegram_capability_snapshot,
)

from .auth_routes import auth_ready, current_user_id
from .calendar_session_authority import (
    CALENDAR_PATH_STATUS,
    CALENDAR_SESSION_INACTIVE,
    CALENDAR_SESSION_NOT_LINKED,
    CALENDAR_SESSION_NO_TRUSTED_AUTHORITY,
    CALENDAR_SESSION_REJECTED,
    CALENDAR_SESSION_UNAVAILABLE,
    CalendarSession,
    resolve_calendar_session,
)
from .connector_workspace_truth import (
    REVIEWED_WORKSPACE_TRUTH_CONNECTORS,
    compose_workspace_connector_truth,
    reviewed_read_budget_seconds,
)
from .control_plane_identity import IdentityBridgeError
from .request_telemetry import current_request_values
from .request_timing import measure

PROJECTION_VERSION = "b62-connector-status-projection.v1"

WORKSPACE_STATE_UNVERIFIED = "unverified"
WORKSPACE_STATE_CONNECTED = "connected"
WORKSPACE_STATE_NOT_CONNECTED = "not_connected"
WORKSPACE_STATE_AMBIGUOUS = "ambiguous"

# Closed reason vocabulary for the workspace axis. A reason is only ever emitted
# when the state is ``unverified`` (the authority could not be trusted) or
# ``ambiguous`` (the authority was trusted and said the state is ambiguous).
WORKSPACE_REASON_NO_TRUSTED_AUTHORITY = "no_trusted_b62_workspace_state_projection"
WORKSPACE_REASON_IDENTITY_NOT_LINKED = "canonical_identity_not_linked"
WORKSPACE_REASON_NO_CANONICAL_WORKSPACE = "canonical_connector_workspace_not_resolved"
WORKSPACE_REASON_TRUTH_UNAVAILABLE = "canonical_workspace_truth_unavailable"
WORKSPACE_REASON_SESSION_NOT_FOUND = "canonical_workspace_session_not_found"
WORKSPACE_REASON_SESSION_INACTIVE = "canonical_workspace_session_inactive"
WORKSPACE_REASON_SESSION_MISMATCH = "canonical_workspace_session_mismatch"
WORKSPACE_REASON_SESSION_REFERENCE_INVALID = "canonical_workspace_session_reference_invalid"
WORKSPACE_REASON_IDENTITY_SERVICE_UNAVAILABLE = "canonical_identity_service_unavailable"
WORKSPACE_REASON_IDENTITY_RPC_INVALID = "canonical_identity_rpc_invalid"
WORKSPACE_REASON_IDENTITY_STORAGE_UNAVAILABLE = "canonical_identity_storage_unavailable"
WORKSPACE_REASON_CONNECTOR_CONTEXT_STORAGE_UNAVAILABLE = "canonical_connector_context_storage_unavailable"
WORKSPACE_REASON_CONNECTOR_CONTEXT_INVALID = "canonical_connector_context_invalid"
WORKSPACE_REASON_CONNECTOR_CONTEXT_PRODUCT_MISMATCH = "canonical_connector_context_wrong_product"
WORKSPACE_REASON_IDENTITY_UNCLASSIFIED_FAILURE = "canonical_identity_unclassified_failure"
WORKSPACE_REASON_CONNECTOR_NOT_REPORTED = "canonical_workspace_connector_not_reported"
WORKSPACE_REASON_AMBIGUOUS = "canonical_workspace_connector_ambiguous"

# Reviewed Control Plane identity failures that are safe to project as a bounded
# classification. The public API never echoes the upstream code/message and
# never projects any session/workspace/reference value. Unknown errors, and all
# Google OAuth/provider failures, remain the existing generic unavailable reason.
_IDENTITY_ERROR_TO_WORKSPACE_REASON = {
    "identity_workspace_session_not_found": WORKSPACE_REASON_SESSION_NOT_FOUND,
    "identity_workspace_session_inactive": WORKSPACE_REASON_SESSION_INACTIVE,
    "identity_workspace_session_mismatch": WORKSPACE_REASON_SESSION_MISMATCH,
    "identity_workspace_session_reference_invalid": WORKSPACE_REASON_SESSION_REFERENCE_INVALID,
    "identity_workspace_service_unavailable": WORKSPACE_REASON_IDENTITY_SERVICE_UNAVAILABLE,
    "identity_workspace_rpc_invalid": WORKSPACE_REASON_IDENTITY_RPC_INVALID,
    "identity_workspace_storage_unavailable": WORKSPACE_REASON_IDENTITY_STORAGE_UNAVAILABLE,
    "identity_workspace_context_storage_unavailable": WORKSPACE_REASON_CONNECTOR_CONTEXT_STORAGE_UNAVAILABLE,
    "identity_workspace_context_invalid": WORKSPACE_REASON_CONNECTOR_CONTEXT_INVALID,
    "identity_workspace_context_product_mismatch": WORKSPACE_REASON_CONNECTOR_CONTEXT_PRODUCT_MISMATCH,
    "identity_workspace_unclassified": WORKSPACE_REASON_IDENTITY_UNCLASSIFIED_FAILURE,
}

# Explicit closed mapping. Reviewed B-1B internal connector id ->
# (projection row name, public canonical connector id). This is a table, never a
# string heuristic, so no connector can drift into the workspace axis by name
# similarity. ``_require_reviewed_targets`` re-checks it against both the B-1B
# reviewed scope and the Core canonical ids on every authenticated read.
_WORKSPACE_TRUTH_TARGETS = {
    "gmail": ("gmail", GMAIL_CONNECTOR_ID),
    "google-drive": ("drive", DRIVE_CONNECTOR_ID),
    "google-calendar": ("calendar", CALENDAR_CONNECTOR_ID),
}

# Trusted B-1B state -> published (workspace_state, workspace_reason). The B-1B
# ``usable`` / ``expires_present`` / ``ambiguous`` fields are deliberately not
# projected: the public row shape stays exactly what Phase A published.
_B1B_STATE_TO_PUBLIC = {
    "connected": (WORKSPACE_STATE_CONNECTED, None),
    "not_connected": (WORKSPACE_STATE_NOT_CONNECTED, None),
    "ambiguous": (WORKSPACE_STATE_AMBIGUOUS, WORKSPACE_REASON_AMBIGUOUS),
}

# Canonical connector identifiers come from Core unchanged.
_CONNECTOR_IDS = {
    "drive": DRIVE_CONNECTOR_ID,
    "gmail": GMAIL_CONNECTOR_ID,
    "telegram": TELEGRAM_CONNECTOR_ID,
    "slack": SLACK_CONNECTOR_ID,
    "calendar": CALENDAR_CONNECTOR_ID,
}

# Accepted platform facts (#2830 issue body). The Core snapshot remains the
# contract authority; this table only states the approved READ availability.
_READ_AVAILABILITY = {
    "drive": ("complete", None),
    "gmail": ("complete", None),
    "telegram": ("complete", None),
    "slack": ("deferred", "slack_live_deferred"),
    "calendar": ("source_ready", "calendar_source_ready_live_deferred"),
}

_CONNECTOR_ORDER = ("drive", "gmail", "telegram", "slack", "calendar")

_ROW_KEYS = (
    "connector_id",
    "contract_version",
    "supported",
    "read_availability",
    "workspace_state",
    "workspace_reason",
    "deferred_reason",
)


def _core_snapshots() -> dict[str, dict[str, Any]]:
    return {
        "drive": drive_capability_snapshot(),
        "gmail": gmail_capability_snapshot(),
        "telegram": telegram_capability_snapshot(),
        "slack": slack_capability_snapshot(),
        "calendar": calendar_capability_snapshot(),
    }


def _require_read_contract(name: str, snapshot: dict[str, Any]) -> None:
    """Fail closed if Core no longer declares the promoted READ contract."""

    capabilities = snapshot.get("capabilities")
    if not isinstance(capabilities, dict) or "read" not in capabilities:
        raise RuntimeError(f"core snapshot '{name}' lost its READ contract")
    read_contract = capabilities["read"]
    if not isinstance(read_contract, dict):
        raise RuntimeError(f"core snapshot '{name}' READ contract is malformed")
    if not snapshot.get("read_tool_ids"):
        raise RuntimeError(f"core snapshot '{name}' declares no READ tools")


def _row(name: str, snapshot: dict[str, Any]) -> dict[str, Any]:
    _require_read_contract(name, snapshot)
    contract_version = snapshot.get("contract_version")
    if not isinstance(contract_version, str) or not contract_version:
        raise RuntimeError(f"core snapshot '{name}' has no contract version")
    read_availability, deferred_reason = _READ_AVAILABILITY[name]
    connector_id = _CONNECTOR_IDS[name]
    canonical_id = snapshot.get("connector_id")
    if isinstance(canonical_id, str) and canonical_id != connector_id:
        raise RuntimeError(f"core snapshot '{name}' connector id drifted")
    return {
        "connector_id": connector_id,
        "contract_version": contract_version,
        "supported": ["read"],
        "read_availability": read_availability,
        "workspace_state": WORKSPACE_STATE_UNVERIFIED,
        "workspace_reason": WORKSPACE_REASON_NO_TRUSTED_AUTHORITY,
        "deferred_reason": deferred_reason,
    }


def build_connector_status_projection() -> dict[str, Any]:
    """Deterministic projection of the two separated truth axes."""

    snapshots = _core_snapshots()
    rows = [_row(name, snapshots[name]) for name in _CONNECTOR_ORDER]
    return {
        "projection_version": PROJECTION_VERSION,
        "static_support_vs_workspace_state_separated": True,
        "send_write_authorized": False,
        "workspace_state_authority": False,
        "connectors": rows,
    }


_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, max-age=0",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

# Governance pins asserted by the contract tests.
NEW_WORKSPACE_AUTHORITY = False
NEW_IDENTITY_AUTHORITY = False
NEW_OAUTH_AUTHORITY = False
NEW_AUTHENTICATION_AUTHORITY = False
CLIENT_WORKSPACE_ASSERTION = False
IDENTITY_REF_PROJECTED = False
TOKEN_OR_SECRET_PROJECTED = False
SCOPE_PROJECTED = False
READ_TRUTH_PROMOTES_TO_SEND_WRITE = False
# Persisted Calendar READ grant state: read-only projection of the Engine's
# existing grant store. Chat keeps no grant store of its own and this surface
# can never activate, revoke, or write a grant.
SECOND_CALENDAR_GRANT_STORE = False
CALENDAR_READ_GRANT_STATE_WRITE_AUTHORITY = False
# B62 product authentication boundary. The canonical shadow is reached only
# after the local product session is proven against the product authority.
AUTH_READY_REQUIRED = True
PRODUCT_PROFILE_REQUIRED = True
SIGNED_COOKIE_ALONE_AUTHORIZES = False
SHADOW_PRESENCE_AUTHENTICATES_USER = False
CANONICAL_SESSION_REPLACES_PRODUCT_AUTH = False


def _require_reviewed_targets() -> None:
    """Fail closed if the closed mapping drifts from B-1B or Core."""

    for internal_id, (row_name, public_id) in _WORKSPACE_TRUTH_TARGETS.items():
        if internal_id not in REVIEWED_WORKSPACE_TRUTH_CONNECTORS:
            raise RuntimeError(f"workspace truth target '{internal_id}' is not reviewed")
        if row_name not in _CONNECTOR_IDS:
            raise RuntimeError(f"workspace truth row '{row_name}' is not projected")
        if _CONNECTOR_IDS[row_name] != public_id:
            raise RuntimeError(f"workspace truth target '{internal_id}' connector id drifted")


def _composed_overrides(connectors: Any) -> dict[str, tuple[str, str | None]] | None:
    """Map a B-1B connector list onto published row overrides.

    ``None`` means the composition envelope is malformed and must fail closed.
    Rows outside the reviewed scope are ignored rather than published. The
    reviewed-state vocabulary is enforced here as well, so a substituted
    authority cannot introduce an unknown state.
    """

    if not isinstance(connectors, (tuple, list)):
        return None
    overrides: dict[str, tuple[str, str | None]] = {}
    for row in connectors:
        if not isinstance(row, dict):
            return None
        internal_id = row.get("connector_id")
        if internal_id not in _WORKSPACE_TRUTH_TARGETS:
            continue
        published = _B1B_STATE_TO_PUBLIC.get(row.get("state"))
        if published is None:
            return None
        row_name = _WORKSPACE_TRUTH_TARGETS[internal_id][0]
        overrides[row_name] = published
    return overrides


#: The reviewed row names in the order a published connector lists its
#: services (drive, gmail, calendar).
_REVIEWED_SERVICE_ORDER = (
    _WORKSPACE_TRUTH_TARGETS["google-drive"][0],
    _WORKSPACE_TRUTH_TARGETS["gmail"][0],
    _WORKSPACE_TRUTH_TARGETS["google-calendar"][0],
)

_CALENDAR_SESSION_TO_WORKSPACE_REASON = {
    CALENDAR_SESSION_NO_TRUSTED_AUTHORITY: WORKSPACE_REASON_NO_TRUSTED_AUTHORITY,
    CALENDAR_SESSION_NOT_LINKED: WORKSPACE_REASON_IDENTITY_NOT_LINKED,
    CALENDAR_SESSION_INACTIVE: WORKSPACE_REASON_NO_TRUSTED_AUTHORITY,
    CALENDAR_SESSION_REJECTED: WORKSPACE_REASON_NO_TRUSTED_AUTHORITY,
    CALENDAR_SESSION_UNAVAILABLE: WORKSPACE_REASON_TRUTH_UNAVAILABLE,
}


def _row_reasons(reason: str) -> dict[str, str]:
    """One closed fallback reason for every reviewed row."""

    return {row_name: reason for row_name, _ in _WORKSPACE_TRUTH_TARGETS.values()}


def _unchecked_reviewed_services(
    overrides: dict[str, tuple[str, str | None]],
    fallback_reasons: Any,
) -> tuple[str, ...]:
    """The reviewed services whose own check did not answer in this answer.

    A row with a published override was answered. A row without one is
    unchecked only when its closed reason is the unavailable one: a scope that
    answered but did not report the connector is not this case. The names are
    the same service names the connector-intent turn already uses.
    """

    if not isinstance(fallback_reasons, Mapping):
        return ()
    return tuple(
        service
        for service in _REVIEWED_SERVICE_ORDER
        if service not in overrides
        and fallback_reasons.get(service) == WORKSPACE_REASON_TRUTH_UNAVAILABLE
    )


async def _reviewed_workspace_truth_from_session(
    request: Request,
    session: CalendarSession,
    *,
    with_grant: bool = False,
) -> tuple[dict[str, tuple[str, str | None]], dict[str, str], bool, str | None]:
    """Compose reviewed workspace truth for one already resolved session.

    Returns ``(overrides, fallback_reasons, authority, session_id)``. The
    fallback reasons are per reviewed row, so a check that did not answer only
    leaves its own rows unverified while the others publish their real state.

    ``with_grant`` starts the Calendar READ grant read of the status answer
    here, where the trusted session is known and before the Google reads
    begin, so it travels with them instead of after them.
    """

    if not session.resolved:
        return (
            {},
            _row_reasons(
                _CALENDAR_SESSION_TO_WORKSPACE_REASON.get(
                    session.reason, WORKSPACE_REASON_TRUTH_UNAVAILABLE
                )
            ),
            False,
            None,
        )
    session_id = session.session_id
    shadow_session_id = session_id

    try:
        _require_reviewed_targets()
    except RuntimeError:
        return {}, _row_reasons(WORKSPACE_REASON_TRUTH_UNAVAILABLE), False, None
    identity_authority = getattr(request.app.state, "control_plane_identity_authority", None)
    google_oauth_authority = getattr(request.app.state, "google_oauth_workspace_truth", None)
    if identity_authority is None or google_oauth_authority is None:
        return {}, _row_reasons(WORKSPACE_REASON_TRUTH_UNAVAILABLE), False, None
    grant_read = _start_grant_state_read(request, session_id) if with_grant else None

    try:
        result = await compose_workspace_connector_truth(
            identity_authority=identity_authority,
            google_oauth_authority=google_oauth_authority,
            session_id=session_id,
        )
    except asyncio.CancelledError:
        # The request ended before an answer could be read: the check started
        # for it ends with it instead of running on behind a cancelled request.
        _cancel_grant_state_read(grant_read)
        raise
    except IdentityBridgeError as exc:
        return (
            {},
            _row_reasons(
                _IDENTITY_ERROR_TO_WORKSPACE_REASON.get(
                    exc.code, WORKSPACE_REASON_TRUTH_UNAVAILABLE
                )
            ),
            False,
            shadow_session_id,
        )
    except Exception:  # noqa: BLE001 - never leak a driver error into a state
        return {}, _row_reasons(WORKSPACE_REASON_TRUTH_UNAVAILABLE), False, shadow_session_id

    if not isinstance(result, dict) or not isinstance(result.get("available"), bool):
        return {}, _row_reasons(WORKSPACE_REASON_TRUTH_UNAVAILABLE), False, shadow_session_id
    if result["available"] is False:
        # CTO decision (#7440): a trusted composition that definitively
        # reports no canonical workspace means this account never started a
        # connector connect, so the reviewed Google rows are truthfully
        # ``not_connected`` — the same shape a trusted ``not_connected``
        # state projects (no reason on a non-unverified row). Every other
        # failure path below still fails closed to ``unverified``.
        return (
            {
                row_name: (WORKSPACE_STATE_NOT_CONNECTED, None)
                for row_name, _ in _WORKSPACE_TRUTH_TARGETS.values()
            },
            _row_reasons(WORKSPACE_REASON_NO_CANONICAL_WORKSPACE),
            True,
            shadow_session_id,
        )

    overrides = _composed_overrides(result.get("connectors"))
    if overrides is None:
        return {}, _row_reasons(WORKSPACE_REASON_TRUTH_UNAVAILABLE), False, shadow_session_id
    # A reviewed scope whose own read did not answer is unchecked: its rows
    # stay ``unverified`` while the scope that did answer publishes its state.
    unchecked_rows = {
        _WORKSPACE_TRUTH_TARGETS[connector_id][0]
        for connector_id in (result.get("unavailable_connectors") or ())
        if connector_id in _WORKSPACE_TRUTH_TARGETS
    }
    fallback_reasons = {
        row_name: (
            WORKSPACE_REASON_TRUTH_UNAVAILABLE
            if row_name in unchecked_rows
            else WORKSPACE_REASON_CONNECTOR_NOT_REPORTED
        )
        for row_name, _ in _WORKSPACE_TRUTH_TARGETS.values()
    }
    return overrides, fallback_reasons, bool(overrides), shadow_session_id


async def _reviewed_workspace_truth(
    request: Request,
    *,
    path: str = CALENDAR_PATH_STATUS,
) -> tuple[dict[str, tuple[str, str | None]], dict[str, str], bool, str | None]:
    """Compose reviewed workspace truth for the signed-in B62 product user.

    Returns ``(overrides, fallback_reasons, authority, session_id)``:

    * ``overrides`` — published ``(workspace_state, workspace_reason)`` per
      reviewed row that a trusted authority spoke for;
    * ``fallback_reasons`` — the closed reason of every reviewed row without
      an override, row by row;
    * ``authority`` — ``True`` only when canonical truth actually participated;
    * ``session_id`` — the canonical shadow session id once product
      authentication and the shadow proven, else ``None``. The persisted
      Calendar READ grant projection reuses this one resolution so the
      product profile and shadow are read exactly once per request.

    This never raises. Every failure is mapped to a closed, bounded reason, so
    an operational fault (missing binding, malformed RPC, unresolved session)
    can never be projected as ``not_connected``.

    B62 **product authentication is proven first**, using the same product
    authority the rest of the app uses — ``auth_ready`` plus a live product
    profile from the history store — before any canonical private authority is
    reached. A signed cookie is only a *candidate* identity:

        COOKIE_UID_PRESENT != PRODUCT_USER_AUTHENTICATED

    The canonical identity shadow is not a product authentication authority
    (``SHADOW_PRESENCE_AUTHENTICATES_USER=NO``) and a canonical auth session is
    not a substitute for the local B62 product session
    (``CANONICAL_SESSION_REPLACES_PRODUCT_AUTH=NO``). When product auth is not
    ready, absent, or cannot be evaluated, no private call is made at all.
    """

    # #7261: one session resolution for every calendar path. The product
    # profile, the shadow pointer and the authority refresh all live behind
    # ``resolve_calendar_session`` so the status screen, the activation route,
    # the disconnect route, the model-turn tool offer and the READ dispatch can
    # never disagree about which canonical session they are answering for.
    session = await resolve_calendar_session(request, path=path)
    overrides, fallback_reasons, authority, session_id = (
        await _reviewed_workspace_truth_from_session(
            request, session, with_grant=path == CALENDAR_PATH_STATUS
        )
    )
    return overrides, fallback_reasons, authority, session_id


CALENDAR_READ_GRANT_ROW_FIELD = "calendar_read_grant_state"
CALENDAR_READ_GRANT_ACTIVE = "active"
CALENDAR_READ_GRANT_INACTIVE = "inactive"
CALENDAR_READ_GRANT_UNAVAILABLE = "unavailable"
_CALENDAR_ROW_CONNECTOR_ID = CALENDAR_CONNECTOR_ID

#: The per-request holder key of the grant read this request already started.
#: The holder exists for exactly one HTTP request (#10034), so the started read
#: dies with its request and no other request or member can reach it.
_GRANT_READ_TASK_KEY = "connector_status_grant_read"


def _start_grant_state_read(request: Request, session_id: str | None) -> Any:
    """Start the Calendar READ grant read as soon as the session is known.

    The answer only needs the canonical session the workspace truth already
    proved, so it does not have to wait behind the Google reads. Starting it
    only records one task in this request's own holder; a request without a
    holder (a direct call outside the HTTP telemetry layer) keeps the plain
    one-after-another order and starts nothing here. The started task is
    returned so a cancelled request can end it.
    """

    values = current_request_values()
    if values is None or not isinstance(session_id, str) or not session_id:
        return None
    if _GRANT_READ_TASK_KEY in values:
        return None
    if getattr(request.app.state, "calendar_read_state_engine_client", None) is None:
        return None
    task = asyncio.ensure_future(_read_calendar_read_grant_state(request, session_id))
    values[_GRANT_READ_TASK_KEY] = task
    return task


def _cancel_grant_state_read(task: Any) -> None:
    """End a started grant read whose answer will never be read."""

    if not isinstance(task, asyncio.Future) or task.done():
        return
    values = current_request_values()
    if values is not None and values.get(_GRANT_READ_TASK_KEY) is task:
        values.pop(_GRANT_READ_TASK_KEY, None)
    task.cancel()


async def _read_calendar_read_grant_state(request: Request, session_id: str) -> str:
    """One bounded Engine read of the persisted Calendar READ grant state.

    The read answers inside ``reviewed_read_budget_seconds()``, the same
    budget the connector-intent turn waits for this truth. A read that does
    not answer in time, or fails, is ``unavailable``: it is never folded into
    ``inactive`` and it never holds the workspace rows back.
    """

    client = getattr(request.app.state, "calendar_read_state_engine_client", None)
    try:
        with measure("connector_grant_state"):
            state = await asyncio.wait_for(
                client.read_state(session_id=session_id),
                timeout=reviewed_read_budget_seconds(),
            )
    except Exception:  # noqa: BLE001 - a failed check is unavailable, never inactive
        return CALENDAR_READ_GRANT_UNAVAILABLE
    return state if state in (CALENDAR_READ_GRANT_ACTIVE, CALENDAR_READ_GRANT_INACTIVE) else (
        CALENDAR_READ_GRANT_UNAVAILABLE
    )


async def _reviewed_calendar_read_grant_state(
    request: Request,
    session_id: str | None,
) -> str | None:
    """Read-only persisted Calendar READ grant state for the signed-in user.

    ``session_id`` is the canonical shadow session the workspace-truth
    composition already proved (one product-profile/shadow read per request).
    The Engine is asked through the read-only state client (no write, no
    second authority) and only its closed answer travels:

    * ``active`` / ``inactive`` — the Engine's confirmed projection;
    * ``unavailable`` — the check ran but could not be trusted (transport,
      rejection, malformed body, no answer inside the short budget). It is
      never folded into ``inactive``;
    * ``None`` — this session may not be used to infer grant state at all
      (anonymous/untrusted, or the state client is unconfigured). The row
      then carries no grant field, exactly like the pre-feature shape.
    """

    if not isinstance(session_id, str) or not session_id:
        return None
    client = getattr(request.app.state, "calendar_read_state_engine_client", None)
    if client is None:
        return None
    values = current_request_values()
    started = values.pop(_GRANT_READ_TASK_KEY, None) if values is not None else None
    if isinstance(started, asyncio.Future):
        # One read per request: the one started as soon as the session was
        # known is the answer, and it is never asked a second time.
        return await started
    return await _read_calendar_read_grant_state(request, session_id)


async def connectors_status(request: Request) -> JSONResponse:
    """Public read-only GET; adds canonical workspace truth when it is trusted.

    The platform support axis is always published unchanged. The workspace axis
    is only updated from a trusted canonical session; otherwise the Phase-A
    ``unverified`` rows are returned byte-for-byte.
    """

    document = build_connector_status_projection()
    overrides, fallback_reasons, authority, session_id = await _reviewed_workspace_truth(request)
    if overrides or any(
        reason != WORKSPACE_REASON_NO_TRUSTED_AUTHORITY
        for reason in fallback_reasons.values()
    ):
        rows = {row["connector_id"]: row for row in document["connectors"]}
        for row_name, public_id in _WORKSPACE_TRUTH_TARGETS.values():
            row = rows.get(public_id)
            if row is None:
                continue
            row["workspace_state"], row["workspace_reason"] = overrides.get(
                row_name,
                (
                    WORKSPACE_STATE_UNVERIFIED,
                    fallback_reasons.get(row_name, WORKSPACE_REASON_TRUTH_UNAVAILABLE),
                ),
            )
        document["workspace_state_authority"] = authority
    # Additive third axis: the persisted Calendar READ grant, projected for the
    # calendar row only and only when a trusted canonical session allows the
    # question to be asked at all. The support and workspace axes above are
    # untouched; untrusted sessions get the pre-feature shape unchanged.
    grant_state = await _reviewed_calendar_read_grant_state(request, session_id)
    if grant_state is not None:
        for row in document["connectors"]:
            if row.get("connector_id") == _CALENDAR_ROW_CONNECTOR_ID:
                row[CALENDAR_READ_GRANT_ROW_FIELD] = grant_state
    # #7100 follow-up: this projection already paid the identity and Google
    # RPCs for its own document. When its trusted answer is granted, seed the
    # same per-user cache the connector-intent turns read, so a conversation
    # right after the connection screen checks at 0ms. Uncacheable answers
    # (unverified, ambiguous) seed nothing.
    if authority:
        from .chat_connector_tools import (
            GRANT_REASON_GRANTED,
            ConnectorToolGrant,
            seed_connector_grant_cache,
        )

        drive_ok = (overrides.get("drive") or (None,))[0] == WORKSPACE_STATE_CONNECTED
        calendar_ok = (overrides.get("calendar") or (None,))[0] == WORKSPACE_STATE_CONNECTED
        gmail_ok = (overrides.get("gmail") or (None,))[0] == WORKSPACE_STATE_CONNECTED
        if calendar_ok and grant_state == CALENDAR_READ_GRANT_INACTIVE:
            calendar_ok = False
        # A service whose own check did not answer is not an absent service:
        # a partly unchecked answer seeds nothing, so the next turn asks again
        # instead of reading a granted-without-it decision for five minutes.
        unchecked = _unchecked_reviewed_services(overrides, fallback_reasons)
        if not unchecked and (drive_ok or calendar_ok or gmail_ok):
            seed_connector_grant_cache(
                current_user_id(request),
                ConnectorToolGrant(
                    reason=GRANT_REASON_GRANTED,
                    drive=drive_ok, calendar=calendar_ok, gmail=gmail_ok,
                ),
            )
    return JSONResponse(document, headers=dict(_NO_STORE_HEADERS))
