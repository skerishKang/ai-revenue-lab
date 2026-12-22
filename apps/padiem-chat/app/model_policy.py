from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from padiem_control_plane.product_tier_routes import (
    RETIRED_PRODUCT_MODEL_IDS,
    ProductTierLabel,
    ProductTierRoutesError,
)
from padiem_control_plane.product_tier_routes_private import (
    effective_active_route_for,
    free_fallback_model_id,
    free_primary_model_id,
    paid_primary_model_id,
    tier_image_order,
)
from padiem_control_plane.product_tier_routes import (
    MAX_HOLD_MODEL_ID as _CONTRACT_MAX_HOLD_MODEL_ID,
    PLUS_HOLD_MODEL_ID as _CONTRACT_PLUS_HOLD_MODEL_ID,
    PRO_HOLD_MODEL_ID as _CONTRACT_PRO_HOLD_MODEL_ID,
)

# #2099 STEP-2: the Plus/Pro/Max route IDs are no longer literals owned here.
# They are derived from the neutral shared declaration contract
# (padiem_control_plane.product_tier_routes), which Chat and — from #2100 —
# Claw consume as their single product-side source of truth. Business 14's
# catalog remains the final execution authority: a contract route that B14
# unregisters fails closed at dispatch time.

def _contract_route_or_hold_id(
    label: ProductTierLabel,
    hold_model_id: str,
) -> str:
    try:
        route = effective_active_route_for(label)
    except ProductTierRoutesError as exc:  # fail closed before any dispatch
        raise RuntimeError(f"product tier route contract is invalid: {exc}") from exc
    if route is None or not route.model_id:
        return hold_model_id
    return route.model_id


def _contract_executable_ids() -> frozenset[str]:
    model_ids: set[str] = set()
    for label in ProductTierLabel:
        try:
            route = effective_active_route_for(label)
        except ProductTierRoutesError as exc:
            raise RuntimeError(f"product tier route contract is invalid: {exc}") from exc
        if route is not None and route.model_id:
            model_ids.add(route.model_id)
    return frozenset(model_ids)


DEFAULT_CHAT_PROFILE = "free"
# The Free, Plus, Pro and Max primary model is declared per tier in the
# shared Control Plane. A shared upstream model ID does not grant a higher
# membership tier; the request's verified tier remains authoritative.
FREE_B14_MODEL_ID = free_primary_model_id()
# Kept as a name for the lanes that import it from here; the value is the
# private registry's answer at import time, never a repository literal.


def current_free_model_id() -> str:
    """#10261: the model server's stored free primary, else the registry one."""
    from .tier_order_runtime import cached_primary

    return cached_primary("free") or FREE_B14_MODEL_ID


def current_admin_model_id() -> str:
    """#10261: the model server's stored administrator primary, else the registry one."""
    from .tier_order_runtime import cached_primary

    return cached_primary("admin") or ADMIN_B14_MODEL_ID


FREE_FALLBACK_B14_MODEL_ID = free_fallback_model_id()
PADIEM_FREE = "Padiem Free"
# Administrator lane model follows the shared Control Plane declaration:
# #5685 declares an interim ADMIN route (the Free Google route), so the Muse
# hold model below applies only while that route is absent. Provisioned by
# the verified global model admin gate in member_grade_access/chat_routes;
# never part of the Free..Max product-tier routes, aliases, or hold lanes.
#: Last-resort marker. It is never dispatched to: it only names the lane when
#: the registry document declares neither an admin route nor a paid primary.
_ADMIN_LAST_RESORT_HOLD_ID = "padiem-profile/admin-hold"
# #7238 issue: a registry document without an admin grade used to leave this
# lane on the marker, which the dispatcher cannot resolve. The fallback is now
# the registry's own paid primary, so an admin request runs on a provisioned
# route; the marker survives only when the document is unusable altogether
# (where every lane fails closed).
ADMIN_B14_MODEL_ID = _contract_route_or_hold_id(
    ProductTierLabel.ADMIN, paid_primary_model_id() or _ADMIN_LAST_RESORT_HOLD_ID
)

TIER_ID_TO_LABEL: dict[str, ProductTierLabel] = {
    "plus": ProductTierLabel.PLUS,
    "pro": ProductTierLabel.PRO,
    "max": ProductTierLabel.MAX,
}

# #5223: the administrator lane is NOT a member grade. It is the separately
# authorized exact model above, granted by the operator admin authority, and it
# never appears in the Free..Max product-tier routes.
ADMIN_TIER_ID = "admin"

# #5223: the browser-supplied grade -> the product transport profile. ONE map
# for every Claw lane. #5229 showed that a lane carrying its own copy of this
# map refused a valid administrator with ``422 invalid_tier``, so the map lives
# with the grade vocabulary and the lanes resolve it through
# ``resolve_claw_execution_grade``.
TIER_TRANSPORT_LABEL_BY_ID: dict[str, ProductTierLabel] = {
    "free": ProductTierLabel.FREE,
    "plus": ProductTierLabel.PLUS,
    "pro": ProductTierLabel.PRO,
    "max": ProductTierLabel.MAX,
}


@dataclass(frozen=True)
class ClawExecutionGrade:
    """The resolved grade of one Claw execution request.

    ``admin_lane`` marks the separately authorized administrator lane. Its
    authority is the operator admin store, never the browser-supplied grade.
    ``product_tier`` is the transport profile the P01 wire carries; it is not
    an entitlement and never widens a membership.
    """

    tier_id: str
    admin_lane: bool
    product_tier: ProductTierLabel


def resolve_claw_execution_grade(raw_tier: Any) -> ClawExecutionGrade | None:
    """Resolve a browser-supplied grade for a Claw execution lane.

    Returns ``None`` for a grade that does not exist, so the caller refuses it
    with the one existing ``422 invalid_tier`` contract. Every Claw lane
    resolves the grade here, so the lanes cannot drift apart again.
    """

    if not isinstance(raw_tier, str):
        return None
    tier_id = raw_tier.strip().lower()
    if tier_id == ADMIN_TIER_ID:
        # P01 transports only member-tier enums. The administrator lane uses
        # the existing PLUS transport profile and the exact administrator
        # model, exactly like the composer lane.
        return ClawExecutionGrade(tier_id, True, ProductTierLabel.PLUS)
    product_tier = TIER_TRANSPORT_LABEL_BY_ID.get(tier_id)
    if product_tier is None:
        return None
    return ClawExecutionGrade(tier_id, False, product_tier)
TIER_ID_TO_PROFILE: dict[str, str] = {
    "free": "free",
    "plus": "low",
    "pro": "medium",
    "max": "high",
}

_REQUEST_TIER_ID: ContextVar[str | None] = ContextVar(
    "padiem_request_tier_id",
    default=None,
)
_VERIFIED_MEMBER_GRADE: ContextVar[str | None] = ContextVar(
    "padiem_verified_member_grade", default=None
)


def bind_verified_member_grade(tier_id: str | None) -> None:
    """Bind a server-read membership grade to this request task."""
    normalized = tier_id.strip().lower() if isinstance(tier_id, str) else None
    _VERIFIED_MEMBER_GRADE.set(normalized if normalized in {"free", "plus", "pro", "max"} else None)


def current_verified_member_grade() -> str | None:
    return _VERIFIED_MEMBER_GRADE.get()
# #4428: an exact model resolved from the central per-tier route for THIS
# request task. It replaces only the static primary of the matching grade and
# is never used to grant a higher membership tier.
_REQUEST_ROUTE_MODEL: ContextVar[str | None] = ContextVar(
    "padiem_request_route_model",
    default=None,
)


def _request_route_override(tier_id: str) -> str | None:
    model_id = _REQUEST_ROUTE_MODEL.get()
    if _REQUEST_TIER_ID.get() != tier_id:
        return None
    return model_id if isinstance(model_id, str) and model_id else None


def current_request_tier_id() -> str | None:
    """Return the normalized request-scoped tier bound for this async task."""
    tier = _REQUEST_TIER_ID.get()
    if not isinstance(tier, str) or not tier:
        return None
    return tier


def current_request_route_model() -> str | None:
    """Return the exact model the central per-tier route bound to this task.

    #4428/#5108: the value is set only by the server-side central route
    resolution for the SAME validated grade. The stored route was validated
    against the live B14 catalog (registered + live-ready) when the
    administrator applied it, so it never widens the model set beyond an
    owner-allowed, live-ready model, and it never grants a higher tier.
    """
    tier = _REQUEST_TIER_ID.get()
    if not isinstance(tier, str) or not tier:
        return None
    model_id = _REQUEST_ROUTE_MODEL.get()
    return model_id if isinstance(model_id, str) and model_id else None

# Product tiers are intentionally decoupled from upstream model/provider names.
# LOW/MEDIUM/HIGH remain internal compatibility identifiers only; users see
# Padiem Plus / Padiem Pro / Padiem Max.
LOW_B14_MODEL_ID = _contract_route_or_hold_id(
    ProductTierLabel.PLUS,
    _CONTRACT_PLUS_HOLD_MODEL_ID,
)
MEDIUM_B14_MODEL_ID = _contract_route_or_hold_id(ProductTierLabel.PRO, _CONTRACT_PRO_HOLD_MODEL_ID)
MAX_HOLD_MODEL_ID = _contract_route_or_hold_id(ProductTierLabel.MAX, _CONTRACT_MAX_HOLD_MODEL_ID)

# Kilo Gateway free lanes that are no longer offered upstream. Re-checked
# against the public Gateway model list on 2026-09-08: neither
# ``minimax/minimax-m3:free`` nor ``tencent/hy3:free`` is listed anymore, so
# both product routes are retired and must never back an executable tier.
# (#2094: the stale minimax default caused every Pro/default chat failure.
# #2099 STEP-2: the set itself is declared once in the shared contract.)
RETIRED_B14_MODEL_IDS = frozenset(RETIRED_PRODUCT_MODEL_IDS)
# Compatibility name retained for callers using low/medium/high profiles.
# High resolves to Max's current active route, not its historical HOLD ID.
HIGH_B14_MODEL_ID = MAX_HOLD_MODEL_ID

PADIEM_PLUS = "Padiem Plus"
PADIEM_PRO = "Padiem Pro"
PADIEM_MAX = "Padiem Max"

PROFILE_MODEL_IDS: dict[str, str] = {
    "free": FREE_B14_MODEL_ID,
    "low": LOW_B14_MODEL_ID,
    "medium": MEDIUM_B14_MODEL_ID,
    "high": HIGH_B14_MODEL_ID,
}

# Product identity and route executability are separate. Retained HOLD
# sentinels are historical identities; active grades resolve via their routes.
PRODUCT_TIER_NAMES: dict[str, str] = {
    # Product identity cannot be recovered from a shared upstream model ID.
    FREE_B14_MODEL_ID: PADIEM_FREE,
    _CONTRACT_PLUS_HOLD_MODEL_ID: PADIEM_PLUS,
    _CONTRACT_PRO_HOLD_MODEL_ID: PADIEM_PRO,
    _CONTRACT_MAX_HOLD_MODEL_ID: PADIEM_MAX,
}
# All four grades resolve an active primary in the shared declaration.
# Whether a caller may use a grade is decided by server-validated membership,
# not by this model-ID set or by the upstream provider name.
EXECUTABLE_B14_MODEL_IDS = _contract_executable_ids() | frozenset({FREE_B14_MODEL_ID})

# The default Chat request uses the Free tier. Each grade resolves its primary
# through the shared declaration. B14 may automatically
# try the exact owner-pinned backup for the verified grade on recoverable
# provider failures; arbitrary automatic selection remains disabled.
# Retired Space Bunny metadata is not an executable fallback.
DEFAULT_B14_MODEL_ID = PROFILE_MODEL_IDS[DEFAULT_CHAT_PROFILE]

# These entries describe reported model capabilities, not tier entitlement or
# provider availability. Rows are keyed by product-tier model identity only;
# raw provider model ids are deliberately not catalog rows. A fallback entry
# does not grant model execution.
MODEL_CAPABILITIES: dict[str, frozenset[str]] = {
    model_id: caps
    for model_id, caps in (
        (free_primary_model_id(), frozenset({"chat", "coding", "image"})),
        (free_fallback_model_id(), frozenset({"chat"})),
    )
    if model_id
}


@dataclass(frozen=True, slots=True)
class ResolvedModelPolicy:
    model_id: str
    messages: list[dict[str, str]]
    profile: str = DEFAULT_CHAT_PROFILE
    #: True only when the user explicitly chose this exact model. A default
    #: tier route is False: the B14 request then omits the model so B14 follows
    #: its own registry order for the declared product tier.
    model_selected: bool = True


class ModelPolicyError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def product_tier_name(model_id: str) -> str:
    """Return the user-facing Padiem tier for a known product-tier identity."""
    try:
        return PRODUCT_TIER_NAMES[model_id]
    except KeyError as exc:
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.") from exc


def resolve_tier_policy(
    messages: list[dict[str, str]],
    tier_id: str,
    *,
    require_executable: bool = True,
) -> ResolvedModelPolicy:
    """Resolve a browser-facing Plus/Pro/Max tier through the shared contract.

    Browser callers send only the bounded tier id. Provider/model authority
    remains server-side in the shared product-tier declaration.
    """

    out = [dict(message) for message in messages]
    if not isinstance(tier_id, str):
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    normalized = tier_id.strip().lower()
    selected = _user_selected_model()
    if normalized == "free":
        # No paid-member entitlement needed: caller authentication and usage
        # controls are enforced by the actual Chat route before provider dispatch.
        override = _request_route_override("free")
        return ResolvedModelPolicy(
            model_id=override or current_free_model_id(),
            messages=out,
            profile="free",
            model_selected=selected,
        )
    if normalized == "admin":
        # Verified global model admins only; entitlement is proven by the
        # Chat route's central admin gate before provider dispatch. The lane
        # follows the shared Control Plane admin route (#5685 interim: the
        # Free Google route), never routes through any automatic selection, and carries the
        # transport profile that matches the resolved model.
        model_id = _request_route_override("admin") or current_admin_model_id()
        return ResolvedModelPolicy(
            model_id=model_id,
            messages=out,
            profile="free" if model_id == current_free_model_id() else "high",
            model_selected=selected,
        )
    label = TIER_ID_TO_LABEL.get(normalized)
    if label is None:
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")

    override = _request_route_override(normalized)
    if override is not None:
        # Validated against the live B14 catalog when the administrator applied
        # the central route; B14 still rejects an unavailable exact model.
        return ResolvedModelPolicy(
            model_id=override,
            messages=out,
            profile=TIER_ID_TO_PROFILE[normalized],
            model_selected=selected,
        )

    try:
        route = effective_active_route_for(label)
    except ProductTierRoutesError as exc:
        raise ModelPolicyError(
            "invalid_product_tier",
            "AI 등급 설정을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ) from exc

    if route is None or not route.model_id:
        if require_executable:
            raise ModelPolicyError(
                "tier_unavailable",
                "선택한 AI 등급은 현재 준비 중입니다. 다른 등급을 선택해 주세요.",
            )
        if label is ProductTierLabel.PLUS:
            model_id = LOW_B14_MODEL_ID
        elif label is ProductTierLabel.PRO:
            model_id = MEDIUM_B14_MODEL_ID
        elif label is ProductTierLabel.MAX:
            model_id = MAX_HOLD_MODEL_ID
        else:  # pragma: no cover - exhaustive enum guard
            model_id = ""
    else:
        model_id = route.model_id

    return ResolvedModelPolicy(
        model_id=model_id,
        messages=out,
        profile=TIER_ID_TO_PROFILE[normalized],
        model_selected=False,
    )


def resolve_request_model_policy(
    messages: list[dict[str, str]],
    *,
    require_executable: bool = True,
) -> ResolvedModelPolicy:
    """Resolve the request-scoped browser tier, then fall back to legacy policy."""

    tier_id = _REQUEST_TIER_ID.get()
    if tier_id is not None:
        return resolve_tier_policy(
            messages,
            tier_id,
            require_executable=require_executable,
        )
    return resolve_model_policy(messages, require_executable=require_executable)


@contextmanager
def request_tier_context(tier_id: str | None, *, model_id: str | None = None):
    """Temporarily bind a validated browser tier for this async request task.

    ``model_id`` carries an exact central route primary for the same grade. It
    is never accepted from browser input; callers pass only a server-resolved,
    catalog-validated model ID.
    """

    if tier_id is None:
        yield
        return
    if not isinstance(tier_id, str):
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    normalized = tier_id.strip().lower()
    if normalized != "free" and normalized != "admin" and normalized not in TIER_ID_TO_LABEL:
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    if model_id is not None and (
        not isinstance(model_id, str) or not model_id or len(model_id) > 256
    ):
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    tier_token = _REQUEST_TIER_ID.set(normalized)
    model_token = _REQUEST_ROUTE_MODEL.set(model_id)
    try:
        yield
    finally:
        _REQUEST_ROUTE_MODEL.reset(model_token)
        _REQUEST_TIER_ID.reset(tier_token)


def resolve_model_policy(
    messages: list[dict[str, str]],
    *,
    require_executable: bool = True,
) -> ResolvedModelPolicy:
    """Resolve ordinary B62 chat to the default Padiem product tier.

    Ordinary chat always uses the default product tier. Text beginning with a
    slash (for example ``/max``) is ordinary prompt text and never selects or
    changes the dispatch tier; only the browser-supplied, server-validated tier
    field selects a product tier. Callers that only need to recognize a tier may
    set ``require_executable=False``; dispatch retains the fail-closed route gate.
    """
    if require_executable and not model_policy_is_executable(DEFAULT_B14_MODEL_ID):
        raise ModelPolicyError(
            "tier_unavailable",
            "선택한 AI 등급은 현재 준비 중입니다. 다른 등급을 선택해 주세요.",
        )
    return ResolvedModelPolicy(
        DEFAULT_B14_MODEL_ID,
        [dict(message) for message in messages],
        model_selected=False,
    )


def _user_selected_model() -> bool:
    """Whether this turn carries the user's explicit model choice.

    ``ConversationTurnOptions.model_override`` is set by the server-built
    conversation plan only when the selected model differs from the grade
    default. Requests without that plan (central route, legacy default) keep
    the default tier order, so the model is not pinned.
    """
    from padiem_ai_core.conversation_bounds import current_turn_options

    turn = current_turn_options()
    return bool(turn is not None and turn.model_override)


def _registry_capabilities(model_id: str) -> frozenset[str]:
    """Capabilities of a registered model outside the import-time table."""
    try:
        from padiem_control_plane.product_tier_routes_private import private_registry
        registry = private_registry()
    except Exception:
        return frozenset()
    if registry is None:
        return frozenset()
    for row in registry.models:
        if row.get("id") == model_id:
            return frozenset(row.get("capabilities") or ())
    return frozenset()


def model_supports(model_id: str, capability: str) -> bool:
    caps = MODEL_CAPABILITIES.get(model_id)
    if caps is not None:
        return capability in caps
    return capability in _registry_capabilities(model_id)


def current_free_order() -> tuple[str, ...]:
    """The free grade's enabled order (stored order or registry primary/fallback)."""
    from .tier_order_runtime import cached_order

    order = cached_order("free")
    if order:
        return order
    return tuple(
        model_id for model_id in (current_free_model_id(), free_fallback_model_id())
        if model_id
    )


_IMAGE_ORDER_GRADES = frozenset({"free", "plus", "pro", "max", ADMIN_TIER_ID})


def tier_image_model_ids(tier_id: object) -> tuple[str, ...]:
    """The grade's ordered image models from the private registry, or ``()``.

    Owner decision 2026-12-17: B14 moves a turn that carries an image to this
    order, so a grade with one is served whatever its text model is. Without
    one, the image gates keep deciding on the model alone, exactly as before.
    """
    if not isinstance(tier_id, str):
        return ()
    normalized = tier_id.strip().lower()
    if normalized not in _IMAGE_ORDER_GRADES:
        return ()
    from .tier_order_runtime import cached_image_order

    order = cached_image_order(normalized)
    if order is not None:
        return order
    return tier_image_order(normalized)


def model_profile_is_assigned(model_id: str) -> bool:
    """Return whether the identifier belongs to a known Padiem product tier."""
    return model_id in PRODUCT_TIER_NAMES


def model_policy_is_executable(model_id: str) -> bool:
    """Return whether B62 may dispatch this exact product-tier route to B14.

    A model the administrator placed on a grade's stored order counts as an
    owner-chosen route too (#10261), so a newly registered primary is not
    refused by the import-time set.
    """
    if model_id in EXECUTABLE_B14_MODEL_IDS:
        return True
    from .tier_order_runtime import current_grade_orders

    orders = current_grade_orders()
    if orders:
        for entry in orders.values():
            if model_id in entry.order:
                return True
    return False


def model_policy_is_request_executable(model_id: str) -> bool:
    """Return whether B62 may dispatch this exact model for THIS request.

    Two sources are executable:
    * the shared product-tier declaration (``model_policy_is_executable``);
    * the exact model the administrator applied to the bound grade through the
      signed central Preview->Apply route contract. That stored route is
      validated against the live B14 catalog (registered + live-ready) at apply
      time, so honouring it executes an owner-allowed, live-ready model and
      never widens the product's model set.

    #5108: without the second source an applied central route was rejected by
    the Chat pre-dispatch gate with ``model_profile_unassigned``, so the
    administrator's applied decision never reached a real Chat request.
    """
    if model_policy_is_executable(model_id):
        return True
    return current_request_route_model() == model_id
