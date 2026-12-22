"""#4428: read central product/tier routes at the product selection point.

The product resolves one exact B14 model before dispatch. B14 remains the final
catalog/credential/execution authority. Failure policy is deliberate:

* no store configured, or no row for the grade -> the historical static product
  contract, never a wider model set;
* a ledger read that raises (#10034) -> the last answer the same store gave,
  while that answer is recent enough (``kept_ledger_read``). With no such
  answer the grade resolves to nothing: unknown blocks are never treated as no
  blocks, and an unread route ledger is never treated as a ledger with no row;
* an explicit disabled row -> fail closed;
* an explicit primary/fallback -> only those two exact models are candidates.

No provider connection, credential or B14 registry mutation happens here.
"""
from __future__ import annotations

import asyncio
import logging

from contextlib import asynccontextmanager

from starlette.requests import Request

from padiem_ai_core.conversation_bounds import conversation_turn_scope

from padiem_control_plane.model_assignment_policy import (
    ModelPolicySnapshot,
    TIERS,
    product_scope_set,
)
from padiem_control_plane.model_tier_routes import (
    TierRouteResolution,
    TierRouteSnapshot,
    effective_tier_route,
    static_tier_route,
)
from padiem_control_plane.product_tier_routes import (
    ProductTierLabel,
    ProductTierRoutesError,
)
from padiem_control_plane.product_tier_routes_private import (
    effective_active_route_for,
    free_fallback_model_id,
    tier_fallback_rosters,
)

from .kept_ledger_read import KeptLedgerRead, LedgerUnreadable
from . import tier_order_runtime
from .model_policy import (
    ADMIN_B14_MODEL_ID,
    FREE_B14_MODEL_ID,
    ModelPolicyError,
    request_tier_context,
)

_LOG = logging.getLogger(__name__)
WORKSPACE = "padiem-global"
#: The reason of a route whose blocks or route ledger could not be read. It is
#: the reason the pre-dispatch advice already gives for a policy store that does
#: not answer.
POLICY_UNREADABLE = "model_policy_evaluation_unavailable"
#: What the route ledger read hands back when the store was asked, did not
#: answer, and no recent answer is kept. Never the same as ``None`` (no store).
_ROUTE_LEDGER_UNREAD = object()
_TIER_BY_ID = {
    "free": "FREE",
    "plus": "PLUS",
    "pro": "PRO",
    "max": "MAX",
}
_LABEL_BY_ID = {
    "free": ProductTierLabel.FREE,
    "plus": ProductTierLabel.PLUS,
    "pro": ProductTierLabel.PRO,
    "max": ProductTierLabel.MAX,
}


class CentralRouteUnavailable(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


class PolicyBlocksUnreadable(Exception):
    """The block policy was asked and did not answer. Never the same as no blocks."""


def _store(request: Request):
    return getattr(request.app.state, "central_model_route_store", None)


async def _blocked_models_from_store(
    store: object, product: str, tier: str,
) -> frozenset[str]:
    """Existing allow/block rows stay advisory except for explicit blocks.

    Runtime route selection reads blocks so an operator's explicit block is
    never silently routed around. Three answers are kept apart (#10034):

    * no store, or a store with no reader: nothing is configured, so no blocks;
    * the store answered: its block rows for this grade, which may be none;
    * the read raised: the block rows of the last answer this store gave, while
      that answer is recent enough (``kept_ledger_read``). With no such answer,
      ``PolicyBlocksUnreadable``: the blocks are unknown, and the caller must not
      route as if there were none.

    #2505: the Chat and Claw surfaces share one grade setting, so a block on
    either screen of the shared product blocks the shared setting for both.
    """
    read = getattr(store, "snapshot", None)
    if not callable(read):
        return frozenset()
    try:
        with KeptLedgerRead(
            store, WORKSPACE, kind=ModelPolicySnapshot, logger=_LOG,
            event="central_model_route_runtime", stage="blocked_models",
        ) as ledger:
            if ledger.unread:
                value = read(WORKSPACE)
                ledger.answer = await value if hasattr(value, "__await__") else value
    except LedgerUnreadable:
        raise PolicyBlocksUnreadable() from None
    snapshot = ledger.answer
    if not isinstance(snapshot, ModelPolicySnapshot) or snapshot.workspace_id != WORKSPACE:
        return frozenset()
    blocked_scope = frozenset({"central"}) | product_scope_set(product)
    return frozenset(
        rule.model_id for rule in snapshot.rules
        if rule.action == "block" and rule.tier == tier and rule.product in blocked_scope
    )


async def _blocks_or_none(store: object, product: str, tier: str) -> frozenset[str] | None:
    """The blocks, or ``None`` when they could not be read (never an empty set)."""
    try:
        return await _blocked_models_from_store(store, product, tier)
    except PolicyBlocksUnreadable:
        return None


async def _read_route_snapshot(route_store: object) -> object | None:
    """Read the applied route ledger once.

    Three answers are kept apart (#10034):

    * ``None``: no store is configured. There is no ledger, and the caller keeps
      the historical static product contract;
    * the store answered: its snapshot. A ledger with no row for the grade is
      the static contract too, which ``effective_tier_route`` decides as before;
    * the read raised: the last answer this store gave, while that answer is
      recent enough (``kept_ledger_read``). With no such answer,
      ``_ROUTE_LEDGER_UNREAD``: the ledger may disable this grade or name other
      models, so the caller must not answer with the static contract.
    """
    read = getattr(route_store, "snapshot", None)
    if not callable(read):
        return None
    try:
        with KeptLedgerRead(
            route_store, WORKSPACE, kind=TierRouteSnapshot, logger=_LOG,
            event="central_model_route_runtime", stage="route_snapshot",
        ) as ledger:
            if ledger.unread:
                value = read(WORKSPACE)
                ledger.answer = await value if hasattr(value, "__await__") else value
    except LedgerUnreadable:
        return _ROUTE_LEDGER_UNREAD
    return ledger.answer


def _applied_revision(snapshot: object) -> int:
    """Ledger revision of this workspace read, 0 when there is no ledger."""
    if isinstance(snapshot, TierRouteSnapshot) and snapshot.workspace_id == WORKSPACE:
        return snapshot.revision
    return 0


async def resolve_tier_route_view_from_stores(
    route_store: object,
    policy_store: object,
    *,
    product: str,
    tier: str,
    static_primary: str | None,
    static_fallback: str | None = None,
) -> tuple[TierRouteResolution, int]:
    """Store-based resolver plus the applied ledger revision (one read).

    The revision is the ledger revision of the stored row that governs this
    product/tier. A grade that no stored row governs reports 0, so a reader
    never mistakes an unrelated ledger revision for an applied decision.
    """
    if tier not in TIERS:
        raise ValueError("invalid route tier")
    # The policy ledger is independent of the route ledger. A route read
    # outage must not silently remove a policy block that remains readable.
    # #4317 perf: the two stores are unrelated, so the two reads are issued
    # together instead of one after the other, and one store round trip leaves
    # the chat TTFT path.
    blocked_model_ids, snapshot = await asyncio.gather(
        _blocks_or_none(policy_store, product, tier),
        _read_route_snapshot(route_store),
    )
    if blocked_model_ids is None:
        # #10034: no candidate can be shown to be unblocked, so the grade
        # resolves to nothing, the closed answer a disabled row already gives.
        return TierRouteResolution(False, None, None, "policy", POLICY_UNREADABLE), 0
    if snapshot is _ROUTE_LEDGER_UNREAD:
        # #10034: an operator may have disabled this grade in the ledger that
        # did not answer. The grade resolves to nothing instead of the static
        # contract, the closed answer a disabled row already gives.
        return TierRouteResolution(False, None, None, "central", POLICY_UNREADABLE), 0
    if snapshot is None:
        return static_tier_route(
            static_primary, static_fallback, blocked_model_ids=blocked_model_ids,
        ), 0
    resolution = effective_tier_route(
        snapshot,
        workspace_id=WORKSPACE,
        product=product,
        tier=tier,
        static_primary=static_primary,
        static_fallback=static_fallback,
        blocked_model_ids=blocked_model_ids,
    )
    revision = _applied_revision(snapshot) if resolution.source == "central" else 0
    return resolution, revision


async def resolve_tier_route_from_stores(
    route_store: object,
    policy_store: object,
    *,
    product: str,
    tier: str,
    static_primary: str | None,
    static_fallback: str | None = None,
) -> TierRouteResolution:
    """Store-based resolver for callers that have no HTTP Request (cron)."""
    resolution, _revision = await resolve_tier_route_view_from_stores(
        route_store,
        policy_store,
        product=product,
        tier=tier,
        static_primary=static_primary,
        static_fallback=static_fallback,
    )
    return resolution


async def resolve_tier_route(
    request: Request,
    *,
    product: str,
    tier: str,
    static_primary: str | None,
    static_fallback: str | None = None,
) -> TierRouteResolution:
    return await resolve_tier_route_from_stores(
        _store(request),
        getattr(request.app.state, "central_model_policy_store", None),
        product=product,
        tier=tier,
        static_primary=static_primary,
        static_fallback=static_fallback,
    )


def _static_chat_route(tier_id: str) -> tuple[str | None, str | None]:
    # #10261: the model server's stored grade order, once fetched, replaces the
    # registry order for Chat. No fetched order keeps the registry order.
    order = tier_order_runtime.cached_order(tier_id)
    if order is not None:
        return next(iter(order), None), next(iter(order[1:]), None)
    if tier_id == "free":
        return FREE_B14_MODEL_ID, free_fallback_model_id()
    label = _LABEL_BY_ID[tier_id]
    try:
        route = effective_active_route_for(label)
    except ProductTierRoutesError:
        return None, None
    primary = route.model_id if route is not None else None
    roster = tier_fallback_rosters().get(tier_id, ())
    fallback = next(
        (candidate for candidate in roster if candidate and candidate != primary),
        None,
    )
    return primary, fallback


async def resolve_chat_tier_route(request: Request, tier_id: str) -> TierRouteResolution:
    await tier_order_runtime.refresh_from_request(request)
    static_primary, static_fallback = _static_chat_route(tier_id)
    return await resolve_tier_route(
        request, product="chat", tier=_TIER_BY_ID[tier_id],
        static_primary=static_primary, static_fallback=static_fallback,
    )


async def resolve_chat_fallback_model_id(
    request: Request,
    tier_id: object,
    *,
    failed_model_id: str,
) -> str | None:
    """Return the one authorized next-candidate model for ``tier_id``, or ``None``.

    Honors central route overrides, explicit policy blocks, and the private
    registry's per-grade fallback roster without widening beyond the tier's
    declared candidates (#7459).
    """
    if not isinstance(tier_id, str):
        return None
    normalized = tier_id.strip().lower()
    if normalized not in _TIER_BY_ID:
        return None
    resolution = await resolve_chat_tier_route(request, normalized)
    if not resolution.ok:
        return None
    for candidate in (resolution.model_id, resolution.fallback_model_id):
        if isinstance(candidate, str) and candidate and candidate != failed_model_id:
            return candidate
    # #9632: both resolved candidates name the failed model (e.g. a central
    # row still pinning a model the B14 registry no longer declares). Retry
    # on the tier's current static default route instead of failing the
    # turn. The fail-closed not-ok case above stays untouched.
    for candidate in _static_chat_route(normalized):
        if isinstance(candidate, str) and candidate and candidate != failed_model_id:
            return candidate
    return None


@asynccontextmanager
async def chat_request_tier_context(request: Request, tier_id: str):
    """Resolve a centrally assigned Chat model, then bind the request tier.

    ``admin`` is a separate verified administrator lane and never a product
    grade route; it keeps the existing exact administrator model. Yields the
    resolved ``(tier_id, model_id)`` binding so a caller whose model dispatch
    runs later (the streaming response body) can re-bind the same server-
    resolved pair without a second route read.
    """
    if tier_id is None:
        # Preserve the pre-existing "no tier binding" request shape.
        with request_tier_context(None):
            yield (None, None)
        return
    if not isinstance(tier_id, str):
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    normalized = tier_id.strip().lower()
    plan = getattr(getattr(request, "state", None), "conversation_model_plan", None)
    # A server-built plan also applies when its grade is the administrator
    # grade: verified administrators always route on that grade order even
    # when the client payload named a member tier (stored preference).
    if plan is not None and (plan.wire.grade == normalized or plan.wire.grade == "admin"):
        with conversation_turn_scope(plan.wire), request_tier_context(plan.wire.grade, model_id=plan.model_id):
            yield plan.wire.grade, plan.model_id
        return
    if normalized == "admin":
        # #10261: the administrator grade's primary follows the same stored
        # order as every other grade instead of the import-time constant.
        await tier_order_runtime.refresh_from_request(request)
        admin_primary = tier_order_runtime.cached_primary("admin") or ADMIN_B14_MODEL_ID
        with request_tier_context("admin", model_id=admin_primary):
            yield ("admin", admin_primary)
        return
    if normalized not in _TIER_BY_ID:
        raise ModelPolicyError("unknown_product_tier", "지원하지 않는 AI 등급입니다.")
    resolution = await resolve_chat_tier_route(request, normalized)
    if resolution.reason == POLICY_UNREADABLE:
        # #10034: not a grade on hold. The route answers "try again shortly".
        raise CentralRouteUnavailable(POLICY_UNREADABLE, "model policy could not be read")
    if not resolution.ok or resolution.model_id is None:
        raise ModelPolicyError(
            "tier_unavailable",
            "선택한 AI 등급은 현재 준비 중입니다. 다른 등급을 선택해 주세요.",
        )
    with request_tier_context(normalized, model_id=resolution.model_id):
        yield (normalized, resolution.model_id)


async def resolve_claw_tier_model_view_from_stores(
    route_store: object, policy_store: object, tier_id: str,
) -> tuple[TierRouteResolution, int]:
    """Resolve the Claw grade route and report the applied ledger revision.

    The revision lets a product read path state which applied central route it
    is serving, so an operator can tell an applied decision from the static
    declaration without reading the admin ledger separately.
    """
    label = _LABEL_BY_ID.get(tier_id)
    if label is None:
        raise ValueError("invalid Claw tier")
    static_primary: str | None = None
    static_fallback: str | None = None
    try:
        route = effective_active_route_for(label)
        static_primary = route.model_id if route is not None else None
    except ProductTierRoutesError:
        static_primary = None
    if tier_id == "free":
        static_fallback = free_fallback_model_id()
    return await resolve_tier_route_view_from_stores(
        route_store, policy_store, product="claw", tier=_TIER_BY_ID[tier_id],
        static_primary=static_primary, static_fallback=static_fallback,
    )


async def resolve_claw_tier_model_from_stores(
    route_store: object, policy_store: object, tier_id: str,
) -> TierRouteResolution:
    resolution, _revision = await resolve_claw_tier_model_view_from_stores(
        route_store, policy_store, tier_id,
    )
    return resolution


async def resolve_claw_tier_model_view(
    request: Request, tier_id: str,
) -> tuple[TierRouteResolution, int]:
    return await resolve_claw_tier_model_view_from_stores(
        _store(request),
        getattr(request.app.state, "central_model_policy_store", None),
        tier_id,
    )


async def resolve_claw_tier_model(
    request: Request, tier_id: str,
) -> TierRouteResolution:
    resolution, _revision = await resolve_claw_tier_model_view(request, tier_id)
    return resolution


__all__ = [
    "CentralRouteUnavailable",
    "POLICY_UNREADABLE",
    "PolicyBlocksUnreadable",
    "WORKSPACE",
    "chat_request_tier_context",
    "resolve_chat_fallback_model_id",
    "resolve_chat_tier_route",
    "resolve_claw_tier_model",
    "resolve_claw_tier_model_from_stores",
    "resolve_claw_tier_model_view",
    "resolve_claw_tier_model_view_from_stores",
    "resolve_tier_route",
    "resolve_tier_route_from_stores",
    "resolve_tier_route_view_from_stores",
]
