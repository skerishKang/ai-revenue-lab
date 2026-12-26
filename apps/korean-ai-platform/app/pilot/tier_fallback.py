"""B14 owner-pinned default and ordered fallback roster per validated product tier.

Free's Google primary uses its owner-pinned recovery chain on recoverable
429, 5xx, and timeout failures. Other grades retain their own model routes.

Owner decision 2026-10-25: the test-phase Plus/Pro/Max/admin lanes use
Google with the same ordered backups as the shared Control Plane.
Free retains its primary and uses Gemma 4 31B as its first recovery model per Owner instruction 2026-11-04.

Owner decision 2026-11-04: Plus/Pro/Max/admin insert TokenHarbor DeepSeek as
the first fallback, then Kilo Crouton Alpha and OpenRouter Crouton Alpha,
keeping Gemma as the last. Free inserts Kilo Crouton Alpha as its first
fallback and OpenRouter Crouton Alpha as its second, ahead of Gemma and
Gemini 3.5.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

_LOG = logging.getLogger(__name__)

#: Empty declarations, kept as names for the importers (#7241 3단계). The
#: effective answers below always come from the private registry document: a
#: host without one serves no tier at all rather than a repository default.
TIER_DEFAULT_B14_MODEL = ""
TIER_FALLBACK_B14_MODELS: dict[str, tuple[str, ...]] = {}

_ROSTER_GRADES = ("free", "plus", "pro", "max", "admin")
_ORDER_UNSET = object()
_ORDER_SCOPE: ContextVar[object] = ContextVar("b14_tier_order_scope", default=_ORDER_UNSET)


@contextmanager
def tier_order_scope():
    """One stored-order snapshot for the whole request (#10261).

    The grade primary, its roster, the previous version and the image order
    are then read from the same table, so an order change mid-request cannot
    mix two tables. A failure to read the order (or the registry) never fails
    the request: the scope keeps the registry order and logs the reason, which
    is what main did before any stored order existed.
    """
    table: tuple[dict, dict] = ({}, {})
    try:
        from .tier_order_store import order_file_present, stored_table

        # No stored order file answers the registry order and reads nothing
        # else, exactly as main did before the stored order existed.
        if order_file_present():
            registry = _private_registry()
            if registry is not None:
                table = stored_table(_registered_capabilities(registry))
    except Exception as exc:
        _LOG.warning(
            "model_order_unavailable code=model_order_scope_failed error=%s",
            type(exc).__name__,
        )
        table = ({}, {})
    token = _ORDER_SCOPE.set(table)
    try:
        yield
    finally:
        _ORDER_SCOPE.reset(token)


class TierOrderSnapshotMiddleware:
    """ASGI middleware: capture the stored order once per HTTP request."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with tier_order_scope():
            await self.app(scope, receive, send)


def _private_registry():
    """The private registry when the host switched to it, else ``None``."""
    from .model_registry_file import private_registry_enabled, private_registry_snapshot
    if not private_registry_enabled():
        return None
    load = private_registry_snapshot()
    return load.registry if load is not None else None


def effective_tier_default() -> str:
    """Free's primary, read from the private registry document.

    No switch, or an unusable document, answers an empty identity: the roster
    never falls back to a repository default (#7241 3단계).
    """
    registry = _private_registry()
    if registry is None:
        return ""
    tier = registry.tiers.get("free")
    return tier["primary"] if tier else ""


def _registered_capabilities(registry) -> dict[str, frozenset[str]]:
    """Registered model ids and their capabilities: the registry plus the overlay.

    An order file may name a model the Owner registered through the overlay;
    one retired afterwards is no longer registered.
    """
    from .model_registry_file import read_overlay
    from .tier_order_store import KnownModel

    try:
        overlay = read_overlay()
    except Exception:
        overlay = {}
    disabled_providers: set[str] = set()
    overlay_providers = overlay.get("providers")
    if isinstance(overlay_providers, dict):
        for provider_id, entry in overlay_providers.items():
            if isinstance(entry, dict) and entry.get("enabled") is False:
                disabled_providers.add(str(provider_id))
    known: dict[str, KnownModel] = {}
    for row in list(registry.models) + list(overlay.get("models") or []):
        if isinstance(row, dict) and isinstance(row.get("id"), str):
            enabled = (row.get("enabled", True) is not False
                       and row.get("provider_id") not in disabled_providers)
            known[row["id"]] = KnownModel(frozenset(row.get("capabilities") or ()), enabled)
    for model_id in list(registry.retired_models) + list(overlay.get("retired_models") or []):
        known.pop(model_id, None)
    return known


def _order_table(registry) -> tuple[dict, dict]:
    """``(current grades, previous version grades)`` from one read."""
    scoped = _ORDER_SCOPE.get()
    if scoped is not _ORDER_UNSET:
        return scoped
    from .tier_order_store import order_file_present, stored_table

    # A host without a stored order file behaves exactly as before: the
    # registry and overlay are not read for an absent file.
    if not order_file_present():
        return {}, {}
    return stored_table(_registered_capabilities(registry))


def _stored_orders(registry) -> dict:
    """The Owner's stored grade order, or ``{}`` when none is usable."""
    return _order_table(registry)[0]


def _registry_full_order(registry, grade: str) -> tuple[str, ...]:
    """The grade's order from the registry document and the overlay append."""
    if registry is None:
        return ()
    tier = registry.tiers.get(grade)
    if tier is None:
        return ()
    from .model_registry_file import _validated_fallback_append, read_overlay

    order = [tier["primary"], *tier["fallback"]]
    seen = set(order)
    additions = _validated_fallback_append(read_overlay().get("tier_fallback_append", {}))
    for model_id in additions.get(grade, ()):
        if model_id not in seen:
            order.append(model_id)
            seen.add(model_id)
    return tuple(order)


def tier_full_order(grade: str) -> tuple[str, ...]:
    """The enabled order of one grade, primary first (stored order or registry)."""
    registry = _private_registry()
    if registry is None:
        return ()
    stored = _stored_orders(registry)
    if grade in stored:
        return stored[grade].effective()
    return _registry_full_order(registry, grade)


def route_fallback_decision(model_id: str, grade: str) -> tuple[str, tuple[str, ...]]:
    """Whether this request continues the grade order, and its candidates.

    Returns ``(kind, candidates)`` where kind is:

    * ``"primary"`` — the model is the grade's current primary (main behavior,
      stored order or registry order);
    * ``"previous_primary"`` — a stored order exists for the grade and the
      model was that grade's primary in the immediately previous version (the
      previous version comes from the same stored table read for this request;
      no previous entry, as on the first save, means the registry order);
    * ``""`` — anything else, a manually chosen model with no candidates.

    ``candidates`` never repeats ``model_id``. Both the router and the secret
    preparation call this one judgment.
    """
    registry = _private_registry()
    if registry is None:
        return "", ()
    grades, previous = _order_table(registry)
    if grade in grades:
        full_order = grades[grade].effective()
    else:
        # Registry path: keep main's roster source so a host-side roster
        # answer (and its overlay append) is honored exactly as before.
        roster = effective_tier_fallback().get(grade)
        if roster is None:
            return "", ()
        primary = tier_primary_for_grade(grade)
        if grade == "free":
            full_order = (primary, *[item for item in roster if item != primary]) if primary else tuple(roster)
        else:
            full_order = tuple(dict.fromkeys(roster))
    if not full_order:
        return "", ()
    if model_id == full_order[0]:
        return "primary", tuple(item for item in full_order if item != model_id)
    if grade in grades:
        prior = previous.get(grade)
        prior_order = prior.effective() if prior is not None else ()
        if not prior_order:
            prior_order = _registry_full_order(registry, grade)
        if prior_order and prior_order[0] == model_id:
            return "previous_primary", tuple(item for item in full_order if item != model_id)
    return "", ()


def _rosters(registry, stored: dict) -> dict[str, tuple[str, ...]]:
    rosters = {}
    for grade in _ROSTER_GRADES:
        if grade in stored:
            enabled = stored[grade].effective()
            rosters[grade] = enabled[1:] if grade == "free" else enabled
            continue
        tier = registry.tiers.get(grade)
        if tier is None:
            continue
        rosters[grade] = (tuple(tier["fallback"]) if grade == "free"
                          else (tier["primary"], *tier["fallback"]))
    return rosters


def _snapshot_rosters(registry) -> dict[str, tuple[str, ...]]:
    return _rosters(registry, _stored_orders(registry))


def selectable_tier_fallback() -> dict[str, tuple[str, ...]]:
    """Private snapshot rosters for member selection, without recovery-only appends."""
    registry = _private_registry()
    return _snapshot_rosters(registry) if registry is not None else {}


def fallback_only_model_ids() -> set[str]:
    """New overlay candidates have no member-selection authority."""
    registry = _private_registry()
    if registry is None:
        return set()
    from .model_registry_file import read_overlay

    rows = read_overlay().get("models", [])
    base_ids = {row["id"] for row in registry.models}
    return {row["id"] for row in rows if "visible_tiers" not in row
            and row.get("default_candidate") is False and row["id"] not in base_ids}


def effective_tier_fallback() -> dict:
    """Per-grade roster, in the shape this module always had.

    The free grade keeps its fallbacks without the primary, because the router
    compares the request to the default first; every other grade keeps the
    primary at the head. With the switch on and an unusable document the answer
    is empty, which the callers already treat as an unsupported tier.
    """
    registry = _private_registry()
    if registry is None:
        return {}
    from .model_registry_file import _validated_fallback_append, read_overlay

    stored = _stored_orders(registry)
    additions = _validated_fallback_append(read_overlay().get("tier_fallback_append", {}))
    rosters = _rosters(registry, stored)
    for grade, base_roster in rosters.items():
        if grade in stored:
            # A stored order is the complete order the Owner set.
            continue
        tier = registry.tiers[grade]
        roster = list(base_roster)
        seen = {tier["primary"], *roster}
        for model_id in additions.get(grade, ()):
            if model_id not in seen:
                roster.append(model_id)
                seen.add(model_id)
        rosters[grade] = tuple(roster)
    return rosters


def tier_primary_for_grade(grade: str) -> str:
    """The exact model id routing compares against for one grade's roster.

    The four product grades answer from ``effective_tier_primaries`` (the
    same authority the proven-caller model detail projects). ``admin`` is the
    verified administrator grade: only a service-proven caller may name it
    (see the gateway), and it routes on the registry's administrator roster
    like any other grade while staying out of the public projection.
    """
    if grade != "admin":
        return effective_tier_primaries().get(grade, "")
    registry = _private_registry()
    if registry is None:
        return ""
    stored = _stored_orders(registry)
    if grade in stored:
        enabled = stored[grade].effective()
        return enabled[0] if enabled else ""
    tier = registry.tiers.get("admin")
    if tier is None:
        return ""
    model_id = tier["primary"]
    return model_id if isinstance(model_id, str) else ""


def tier_image_order(grade: str) -> tuple[str, ...]:
    """The grade's ordered image models (Owner decision 2026-12-17), or ``()``.

    Read from the private registry document only, through the same loader the
    text rosters use. No switch, an unusable document, a grade the document does
    not name and a grade without the field all answer empty: the gateway then
    refuses an image request it would have to move, instead of guessing a model.
    """
    registry = _private_registry()
    if registry is None:
        return ()
    stored = _stored_orders(registry)
    if grade in stored:
        return stored[grade].image_order
    from .model_registry_file import _private_module

    return tuple(_private_module().tier_image_order(registry, grade))


def _registry_base_order(registry, grade: str) -> list[str]:
    tier = registry.tiers.get(grade)
    return [tier["primary"], *tier["fallback"]] if tier else []


def registry_grade_orders() -> dict[str, dict[str, list[str]]]:
    """The registry's own order and image order per grade, as a base view."""
    registry = _private_registry()
    if registry is None:
        return {}
    from .model_registry_file import _private_module

    result: dict[str, dict[str, list[str]]] = {}
    for grade in _ROSTER_GRADES:
        if grade not in registry.tiers:
            continue
        result[grade] = {
            "order": _registry_base_order(registry, grade),
            "image_order": list(_private_module().tier_image_order(registry, grade)),
        }
    return result


def effective_grade_orders() -> dict[str, dict[str, list[str]]]:
    """The full enabled order and image order each grade routes on right now."""
    registry = _private_registry()
    if registry is None:
        return {}
    from .model_registry_file import _private_module

    stored = _stored_orders(registry)
    result: dict[str, dict[str, list[str]]] = {}
    for grade in _ROSTER_GRADES:
        if grade in stored:
            order = list(stored[grade].effective())
            image_order = list(stored[grade].image_order)
        else:
            if grade not in registry.tiers:
                continue
            order = list(_registry_full_order(registry, grade))
            image_order = list(_private_module().tier_image_order(registry, grade))
        result[grade] = {"order": order, "image_order": image_order}
    return result


def effective_tier_primaries() -> dict[str, str]:
    """The exact model id serving each product grade, or ``{}`` without a usable document.

    #7450: the nightly grade smoke holds the service proof but not the private
    registry file, so the proven-caller model detail carries the serving route
    from this same authority. Only the four product grades are named; admin
    stays internal. A grade the usable document does not name is absent, and a
    missing switch or unusable document answers empty - never a repository
    value (#7241 3단계).
    """
    registry = _private_registry()
    if registry is None:
        return {}
    stored = _stored_orders(registry)
    primaries: dict[str, str] = {}
    for grade in ("free", "plus", "pro", "max"):
        if grade in stored:
            enabled = stored[grade].effective()
            if enabled:
                primaries[grade] = enabled[0]
            continue
        tier = registry.tiers.get(grade)
        if tier is None:
            continue
        model_id = tier["primary"]
        if isinstance(model_id, str) and model_id:
            primaries[grade] = model_id
    return primaries
