"""Router Core for Business 14 Alpha.

Implements manual routing with deterministic model selection, fallback
logic, and no-safe-route handling.

Manual:
  - Specific catalog model ID → single upstream call
  - No provider switching unless explicit
  - The owner-selected free-tier primary with a trusted product grade
    receives exactly one preselected grade fallback (tier_fallback);
    no other route offers catalog substitutions (#2085 no-auto policy).
  - Fallback on: every failure that belongs to the candidate that produced
    it (timeout, transport failure, any upstream HTTP status answer, an
    unusable/empty/oversize answer, a candidate's own provisioning problem)
  - No fallback on: a rejection of the request itself before dispatch and
    unknown internal exceptions (fail closed)

Resolve endpoint does NOT make upstream calls.
"""

from __future__ import annotations

import enum
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.pilot.catalog import (
    get_catalog_by_id,
    get_catalog_models,
)
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.owner_model_exclusions import (
    excluded_from_owner_customer_selection,
    free_candidate_excluded_from_execution,
)
from app.pilot.errors import NoSafeRoute, RoutingError


class RouteMode(str, enum.Enum):
    MANUAL = "manual"


class EvidenceStatus(str, enum.Enum):
    MOCK_NO_UPSTREAM_CALL = "mock_no_upstream_call"
    LIVE_VERIFIED = "live_verified"
    RESOLVED_NOT_CALLED = "resolved_not_called"
    LIVE_FAILED = "live_failed"


@dataclass(frozen=True)
class RouteCandidate:
    """A single routing candidate from the catalog."""
    model_id: str
    upstream_model: str
    provider: str
    provider_type: str
    reason: str
    route_id: str


@dataclass(frozen=True)
class AttemptEvidence:
    """Explicit per-attempt record kept for every upstream attempt.

    The successful attempt's evidence is the source of truth for response
    metadata (selected model/provider/upstream, actual response model and
    cost estimate) — never the primary decision's candidate.
    """
    attempt: int
    model_id: str
    upstream_model: str
    provider: str
    outcome: str  # "success" | "error"
    error_code: str | None = None
    actual_response_model: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt": self.attempt,
            "model_id": self.model_id,
            "upstream_model": self.upstream_model,
            "provider": self.provider,
            "outcome": self.outcome,
            "error_code": self.error_code,
            "actual_response_model": self.actual_response_model,
        }


@dataclass(frozen=True)
class RouteDecision:
    """Result of router core resolution (NO upstream call made)."""
    route_mode: str  # "manual" | "auto"
    selected_provider: str
    selected_model: str  # catalog model_id
    selected_upstream_model: str
    selected_route_id: str
    reason_codes: list[str]
    fallback_allowed: bool
    eligible_fallback: list[dict[str, str]]  # remaining candidates
    excluded_candidates: list[dict[str, str]]  # filtered-out candidates
    credential_available: bool
    credential_status: str  # key_available | no_key_set | live_mode_requires_key
    evidence_status: str
    request_id: str
    provider_mode: str
    # There is no attempt limit here. The number of candidates one dispatch
    # may try is the number of candidates the declared product grade allows:
    # the selected model plus ``eligible_fallback``. B14 walks that list in
    # order, advances only on a recoverable provider error, visits each
    # candidate once, and stops when the list is exhausted (#4317).
    credential_source: str = ""  # platform_secret (OpenRouter retired, D14 #2044)
    platform_provider_id: str = ""


def _new_request_id() -> str:
    return f"b14req_{uuid.uuid4().hex[:12]}"


def _credential_status_for(cm) -> tuple[bool, str, str, str]:
    """Resolve credential availability/status for a catalog model.

    Returns ``(available, status, source, platform_provider_id)``.
    Every routable model is a platform route (``platform_secret`` marker with
    its own Provider binding); any other credential source is a retired
    configuration and fails closed (D14 #2044: the OpenRouter adapter is gone).
    """
    if cm.credential_source == "platform_secret":
        from app.pilot import platform_secrets as ps

        spec = ps.get_platform_provider(cm.platform_provider_id)
        present = ps.is_secret_present(spec) if spec else False
        return (
            present,
            "key_available" if present else "no_key_set",
            "platform_secret",
            cm.platform_provider_id or "",
        )
    raise RoutingError(
        code="unsupported_credential_source",
        message=(
            f"model '{cm.model_id}' uses retired credential source "
            f"'{cm.credential_source}'."
        ),
    )


def _platform_secret_present(cm) -> bool:
    """True if a platform_secret model's secret is present; non-secret models always True."""
    from app.pilot import platform_secrets as ps

    if cm.credential_source != "platform_secret":
        return True
    spec = ps.get_platform_provider(cm.platform_provider_id)
    return ps.is_secret_present(spec) if spec else False


def resolve_manual_route(
    model_id: str,
    product_tier: str = "free",
    *,
    image_input: bool = False,
    needs_tools: bool = False,
) -> RouteDecision:
    """Resolve a manual route for a specific model ID.

    Returns a RouteDecision. Does NOT make upstream calls.
    Raises NoSafeRoute if the model is not in the catalog or is disabled.

    Manual routes default to no arbitrary catalog substitutions. An owner-
    selected primary with trusted product grade instead receives
    exactly one preselected grade fallback on recoverable provider failure.

    The number of candidates this route may try is the number of candidates
    it allows: the selected model plus its eligible fallback list. No separate
    attempt count narrows that list, so a grade with more allowed candidates
    is tried in full without any numeric ceiling to maintain (#4317).

    ``needs_tools`` leaves out grade candidates that cannot use tools. The
    selected model itself is the caller's choice and is not judged here.
    """
    request_id = _new_request_id()
    # Owner exclusions override historical B14 registration in live mode.
    # Preserve mock fixture compatibility; this never authorizes a model.
    if runtime_config.is_live and excluded_from_owner_customer_selection(model_id):
        raise NoSafeRoute(
            reason_code="owner_model_excluded",
            message="OWNER가 제외한 모델은 실행할 수 없습니다.",
            upstream_called=False,
        )
    # #2505 (owner decision 2026-10-21): an excluded free candidate is never
    # an execution candidate, so a customer that sends the exact id, or a
    # resolver that answers with it, gets no route at all.
    if free_candidate_excluded_from_execution(model_id):
        raise NoSafeRoute(
            reason_code="free_candidate_excluded",
            message="제외된 무료 모델은 실행할 수 없습니다.",
            upstream_called=False,
        )
    cm = get_catalog_by_id(model_id)

    if cm is None:
        raise NoSafeRoute(
            reason_code="model_not_in_catalog",
            message=f"모델 '{model_id}'은(는) 카탈로그에 없습니다.",
            upstream_called=False,
        )

    if not cm.enabled:
        raise NoSafeRoute(
            reason_code="model_disabled",
            message=f"모델 '{model_id}'은(는) 현재 비활성화되어 있습니다.",
            upstream_called=False,
        )

    # Free-only TokenHarbor routes may never fall back to another provider's
    # paid model; external fallback is not offered to any manual route.
    cred_ok, cred_status, cred_source, plat_pid = _credential_status_for(cm)

    # Platform-owned secret missing -> fail closed with zero upstream calls.
    if cred_source == "platform_secret" and not cred_ok:
        from app.pilot import platform_secrets as ps

        raise NoSafeRoute(
            reason_code="provider_secret_missing",
            message=f"모델 '{model_id}'의 Provider 비밀키가 설정되지 않았습니다.",
            upstream_called=False,
            credential_reason=ps.credential_failure_reason(
                ps.get_platform_provider(plat_pid)
            ),
        )

    route_id = f"platform:{cm.model_id}"

    if image_input:
        from .tier_fallback import tier_image_order
        image_order = tier_image_order(product_tier)
        # A grade with no image order keeps the route it always had; the order
        # changes nothing until the registry assigns one.
        if image_order:
            return _image_order_route(cm, product_tier, image_order, request_id=request_id,
                                      route_id=route_id, cred_ok=cred_ok,
                                      cred_status=cred_status, cred_source=cred_source,
                                      plat_pid=plat_pid)

    from .tier_fallback import effective_tier_fallback, route_fallback_decision
    # #10261: one shared judgment decides whether this model continues a grade
    # order: the current primary (main behavior), or the immediately previous
    # version's primary when a stored order exists. A manually chosen model
    # keeps no fallback candidates, exactly as before.
    decision_kind, candidates = route_fallback_decision(model_id, product_tier)
    owner_tier_pair = decision_kind == "primary"
    fallback_candidates: list[dict[str, str]] = []
    if decision_kind:
        tier_rosters = effective_tier_fallback()
        if product_tier not in tier_rosters:
            raise NoSafeRoute(reason_code="invalid_product_tier", message="Unsupported product tier.", upstream_called=False)
        for candidate_id in candidates:
            # The shared judgment never repeats the selected model as its own
            # fallback. The filters below ban specific models in every grade.
            target = get_catalog_by_id(candidate_id)
            if target is not None and needs_tools and "tools" not in target.capabilities:
                continue
            if target is not None and target.enabled and not excluded_from_owner_customer_selection(target.model_id) and not free_candidate_excluded_from_execution(target.model_id) and _platform_secret_present(target):
                fallback_candidates.append({
                    "model_id": target.model_id,
                    "upstream_model": target.upstream_model,
                    "provider": target.provider,
                    "platform_provider_id": target.platform_provider_id,
                    "route_id": f"platform:{target.model_id}",
                    "reason": "owner_selected_tier_fallback",
                })

    reason_codes = ["manual_selection"]
    if owner_tier_pair:
        reason_codes.append("owner_selected_tier_fallback:" + product_tier)
    elif decision_kind == "previous_primary":
        reason_codes.append("grade_roster_continuation:" + product_tier)

    return RouteDecision(
        route_mode=RouteMode.MANUAL.value,
        selected_provider=cm.provider,
        selected_model=cm.model_id,
        selected_upstream_model=cm.upstream_model,
        selected_route_id=route_id,
        reason_codes=reason_codes,
        fallback_allowed=bool(fallback_candidates),
        eligible_fallback=fallback_candidates,
        excluded_candidates=[],
        credential_available=cred_ok,
        credential_status=cred_status,
        evidence_status=EvidenceStatus.RESOLVED_NOT_CALLED.value,
        request_id=request_id,
        provider_mode=runtime_config.provider_mode,
        credential_source=cred_source,
        platform_provider_id=plat_pid,
    )




def _image_order_route(cm, product_tier: str, image_order: tuple[str, ...], *,
                       request_id: str, route_id: str,
                       cred_ok, cred_status, cred_source, plat_pid) -> RouteDecision:
    """The route of a request that carries an image (Owner decision 2026-12-17).

    Such a request walks only its grade's image order, never the text roster:
    a text-only model in that roster could not read the image. When the selected
    model is the order's first model the rest of the order is its recovery list,
    filtered like every other roster and also by the image capability. Any other
    image-capable model stays pinned, exactly like a manual text route.
    """
    fallback_candidates: list[dict[str, str]] = []
    reason_codes = ["manual_selection"]
    if cm.model_id == image_order[0]:
        reason_codes.append("owner_selected_image_order:" + product_tier)
        for candidate_id in image_order[1:]:
            target = get_catalog_by_id(candidate_id)
            if (target is not None and target.enabled and "image" in target.capabilities
                    and not excluded_from_owner_customer_selection(target.model_id)
                    and not free_candidate_excluded_from_execution(target.model_id)
                    and _platform_secret_present(target)):
                fallback_candidates.append({
                    "model_id": target.model_id,
                    "upstream_model": target.upstream_model,
                    "provider": target.provider,
                    "platform_provider_id": target.platform_provider_id,
                    "route_id": f"platform:{target.model_id}",
                    "reason": "owner_selected_image_order",
                })
    return RouteDecision(
        route_mode=RouteMode.MANUAL.value,
        selected_provider=cm.provider,
        selected_model=cm.model_id,
        selected_upstream_model=cm.upstream_model,
        selected_route_id=route_id,
        reason_codes=reason_codes,
        fallback_allowed=bool(fallback_candidates),
        eligible_fallback=fallback_candidates,
        excluded_candidates=[],
        credential_available=cred_ok,
        credential_status=cred_status,
        evidence_status=EvidenceStatus.RESOLVED_NOT_CALLED.value,
        request_id=request_id,
        provider_mode=runtime_config.provider_mode,
        credential_source=cred_source,
        platform_provider_id=plat_pid,
    )


def resolve_route(
    model_id: str,
    business14_options: dict[str, Any] | None = None,
    *,
    image_input: bool = False,
) -> RouteDecision:
    """Resolve a manual route without making upstream calls.

    There is no automatic route of any kind: every resolved route is manual,
    and an id outside the registered catalog is refused by the ordinary
    unknown-model handling. ``image_input`` marks a request that carries an
    image: it follows the grade's image order instead of the text roster.

    Returns RouteDecision. Raises NoSafeRoute if routing fails.
    """
    opts = business14_options or {}

    return resolve_manual_route(
        model_id,
        product_tier=opts.get("product_tier", "free"),
        **({"image_input": True} if image_input else {}),
        **({"needs_tools": True} if "tools" in (opts.get("required_capabilities") or ()) else {}),
    )


# Fallback-allowable error codes:
# transport failure, timeout, HTTP 429/5xx and unreadable provider responses.
# #7156: a provider that completes with no text answer is a provider-side
# failure too. While a pinned candidate remains, the walk must try it instead
# of ending the request with 502: the 2026-11-08 grade smoke lost the whole
# Free chain that way on its second of five candidates. This grants no
# same-route retry (see gateway._SAME_ROUTE_RETRYABLE_CODES), and the last
# candidate still ends the walk.
# #7389 (2026-11-10): an upstream 401/403/404/429 before the first answer byte
# is a failure of THAT candidate, not of the request. One unverified registry
# row (or one expired key) must not take down the whole grade chain, so these
# advance to the next candidate.
# Owner decision 2026-12-22: the walk advances to the next-ranked candidate on
# EVERY candidate-attributable failure, with no same-candidate retry and no
# wait: an upstream 400/409/413/422, any other unclassifiable upstream status
# (``unexpected_http_status``), an oversize response, and a candidate's own
# provisioning problem (missing key, rejected placeholder key, unknown or
# disabled model, model that cannot serve the request) are all failures of
# THAT candidate. Only a rejection of the request itself before any dispatch
# (invalid body/request, pilot not configured, no safe route) and an unknown
# internal exception (fail closed) stay terminal. The public error codes and
# response shapes are unchanged; the walk still visits each candidate once and
# returns the last error when the chain is exhausted.
_FALLBACK_ALLOWED_CODES = frozenset({
    "upstream_timeout",
    "malformed_upstream_response",
    "upstream_server_error",
    "upstream_rate_limited",
    "upstream_rate_limited_busy",
    "kilo_free_rate_limited",
    "upstream_auth_failed",
    "upstream_empty_answer",
    # #7156's streamed twin: a completed stream with no visible answer is the
    # same candidate-side failure on the streaming walk.
    "empty_stream_answer",
    # Owner decision 2026-12-22: a candidate's own provisioning problem is a
    # failure of THAT candidate, not of the request.
    "upstream_response_too_large",
    "missing_provider_key",
    "placeholder_key_rejected",
    "model_not_found",
    "model_disabled",
    "unsupported_model",
})

#: The adapter classifies every upstream HTTP status it can see as a
#: ``upstream_http_<status>`` reason (``platform._raise_upstream_error``).
# #10054: 402 and an upstream body declaring insufficient_quota mean this
#: provider's account cannot serve now, so the walk moves to the next
#: candidate. The public error code (502 upstream_client_error) is unchanged.
# Owner decision 2026-12-22: a candidate that answered with *any* upstream
#: status is that candidate's failure — the status NUMBER never decides the
#: walk — so every ``upstream_http_<n>`` advances, 405/408/410/415/451 and
#: 3xx included. Listing statuses one by one is what stopped the walk on the
#: numbers nobody had listed yet.
_UPSTREAM_HTTP_REASON_PREFIX = "upstream_http_"

#: The one code those numbered reasons travel on (``UpstreamClientError``).
_UPSTREAM_CLIENT_ERROR_CODE = "upstream_client_error"

#: Status-shaped reasons that are not numbered: a quota refusal and an
#: unclassifiable upstream answer both still name that candidate's failure.
_FALLBACK_ALLOWED_STATUS_REASONS = frozenset({
    "upstream_insufficient_quota",
    # Owner decision 2026-12-22: any other unclassifiable upstream status is
    # still an answer that candidate gave, so it advances too.
    "unexpected_http_status",
})

# Fallback-prohibited error codes: a rejection of the request itself before
# any provider dispatch, and an unknown internal exception (fail closed).
_FALLBACK_PROHIBITED_CODES = frozenset({
    "invalid_body",
    "invalid_request",
    "pilot_not_configured",
    "no_safe_route",
    "internal_error",
})


def is_error_fallback_allowed(code: str, *, reason: str | None = None) -> bool:
    """Return True if an error code permits fallback to another candidate.

    Owner decision 2026-12-22: every candidate-attributable failure advances,
    so the allow-list carries the candidate-provisioning codes and any
    ``upstream_http_<status>`` reason advances whatever the number is. Anything
    not explicitly allowed is still prohibited (fail closed): the request
    itself rejected before dispatch, unknown internal exceptions and unknown
    codes stay terminal.
    """
    if code in _FALLBACK_PROHIBITED_CODES:
        return False
    if code in _FALLBACK_ALLOWED_CODES:
        return True
    if reason in _FALLBACK_ALLOWED_STATUS_REASONS:
        return True
    # An upstream status answer: the number is never the decision, so every
    # ``upstream_http_<n>`` advances. An unknown code stays terminal either way
    # — the reason lifts only the status code the adapter raises it on.
    if code == _UPSTREAM_CLIENT_ERROR_CODE and isinstance(reason, str) and reason.startswith(
        _UPSTREAM_HTTP_REASON_PREFIX
    ):
        return True
    return False
