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
#: Empty declarations, kept as names for the importers (#7241 3단계). The
#: effective answers below always come from the private registry document: a
#: host without one serves no tier at all rather than a repository default.
TIER_DEFAULT_B14_MODEL = ""
TIER_FALLBACK_B14_MODELS: dict[str, tuple[str, ...]] = {}

_ROSTER_GRADES = ("free", "plus", "pro", "max", "admin")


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


def _snapshot_rosters(registry) -> dict[str, tuple[str, ...]]:
    rosters = {}
    for grade in _ROSTER_GRADES:
        tier = registry.tiers.get(grade)
        if tier is None:
            continue
        rosters[grade] = (tuple(tier["fallback"]) if grade == "free"
                          else (tier["primary"], *tier["fallback"]))
    return rosters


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

    additions = _validated_fallback_append(read_overlay().get("tier_fallback_append", {}))
    rosters = _snapshot_rosters(registry)
    for grade, base_roster in rosters.items():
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
    from .model_registry_file import _private_module

    return tuple(_private_module().tier_image_order(registry, grade))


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
    primaries: dict[str, str] = {}
    for grade in ("free", "plus", "pro", "max"):
        tier = registry.tiers.get(grade)
        if tier is None:
            continue
        model_id = tier["primary"]
        if isinstance(model_id, str) and model_id:
            primaries[grade] = model_id
    return primaries
