"""Generic platform-owned multi-provider credential plane for Business 14.

This module defines the credential-source contract shared by every
platform-owned upstream Provider. Concrete registrations live in
``app/pilot/platform.py`` (Kilo, Poolside, SenseNova), but this module is
intentionally Provider-agnostic: any Provider is onboarded one at a time
through :func:`register_platform_provider` with its own credential boundary
and a fixed upstream origin.

Credential sources
-------------------
- ``platform_secret`` — B14 server owns the Provider account/key; the secret is
  read from a server-side environment variable (the *binding name*), never from
  the request. The secret value is never logged, returned, stored, or reused.
- ``request_byok`` — the caller supplies a per-request key (handled by the
  separate BYOK gateway path; this plane only records the source).
- ``none`` — no credential is required by the fixed Provider route.

Security invariants enforced here:
- fixed/server-configured upstream origin only (no caller-supplied URL);
- host allow-list per Provider (defense in depth on top of SSRF validation);
- cross-Provider key isolation (each Provider reads only its own binding);
- missing required secret fails closed (``resolve_secret`` returns ``""``);
- keyless routes never synthesize or borrow another Provider's credential.
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse

from .worker_env import scoped_secret, secret_status


class CredentialSource(str, Enum):
    """Minimum supported credential-source contract for platform Providers."""

    PLATFORM_SECRET = "platform_secret"
    REQUEST_BYOK = "request_byok"
    NONE = "none"


@dataclass(frozen=True)
class PlatformProviderSpec:
    """A registered platform-owned upstream Provider (non-secret metadata only)."""

    provider_id: str
    credential_source: CredentialSource
    credential_binding_name: str
    base_origin: str
    allowed_hosts: tuple[str, ...] = ()
    enabled: bool = True
    # Static, non-secret request headers declared by the registry row. The auth
    # header is built by the adapter and can never be replaced from here.
    extra_headers: tuple[tuple[str, str], ...] = ()
    # Some upstreams close the stream after the finish chunk without ever
    # sending the "[DONE]" sentinel. When this row opts in, a finish_reason
    # of "stop" followed by connection close counts as complete instead.
    # Every other stream keeps requiring the sentinel.
    stream_done_on_finish: bool = False

    def __post_init__(self) -> None:
        if not self.provider_id:
            raise ValueError("provider_id is required")
        if not isinstance(self.credential_source, CredentialSource):
            raise ValueError("credential_source must be a CredentialSource")
        if (
            self.credential_source == CredentialSource.PLATFORM_SECRET
            and not self.credential_binding_name
        ):
            raise ValueError("platform_secret providers require credential_binding_name")
        _validate_origin(self.base_origin, self.allowed_hosts)
        if not self.allowed_hosts:
            raise ValueError("platform providers must declare allowed_hosts")
        if not isinstance(self.stream_done_on_finish, bool):
            raise ValueError("stream_done_on_finish must be a boolean")
        for pair in self.extra_headers:
            if (
                not isinstance(pair, tuple)
                or len(pair) != 2
                or not all(isinstance(part, str) and part for part in pair)
            ):
                raise ValueError("extra_headers must be name/value string pairs")


_PLATFORM_PROVIDERS: dict[str, PlatformProviderSpec] = {}


def register_platform_provider(spec: PlatformProviderSpec) -> None:
    """Register (or replace) a platform-owned Provider.

    Generic by design: onboarding Agnes AI or any later Provider is a single
    ``register_platform_provider(...)`` call with that Provider's own credential
    contract and fixed origin. No Provider-specific execution path is added here.
    """
    global _PLATFORM_PROVIDERS
    _PLATFORM_PROVIDERS[spec.provider_id] = spec


def unregister_platform_provider(provider_id: str) -> None:
    """Drop one process-local registration (the onboarding probe's cleanup)."""
    _PLATFORM_PROVIDERS.pop(provider_id, None)


def get_platform_provider(provider_id: str) -> PlatformProviderSpec | None:
    return _PLATFORM_PROVIDERS.get(provider_id)


def list_platform_providers() -> list[PlatformProviderSpec]:
    return list(_PLATFORM_PROVIDERS.values())


def reset_platform_providers() -> None:
    """Clear the registry (used by tests to isolate registrations)."""
    _PLATFORM_PROVIDERS.clear()


_PLACEHOLDER_SUBSTRINGS = (
    "your-",
    "sk-your",
    "test-key",
    "demo-key",
    "placeholder",
    "example",
    "$agnes",
    "$openrouter",
    "change-me",
    "xxxx",
)


def _looks_like_placeholder(value: str) -> bool:
    low = value.strip().lower()
    if len(low) < 8:
        return True
    for token in _PLACEHOLDER_SUBSTRINGS:
        if token in low:
            return True
    return False


def looks_like_placeholder(value: str) -> bool:
    """Public shape test, shared with the COM2 secret manager.

    A slot saved with a template value resolves to nothing at call time, so the
    surface that accepts the value must reject it where the Owner can see why.
    """
    return _looks_like_placeholder(value)


def resolve_secret(spec: PlatformProviderSpec) -> str:
    """Return the platform secret for ``spec``, or ``""`` when none is used.

    The secret value is NEVER logged, stored in metadata, or returned outside
    the single outbound Authorization header of the Provider ``spec`` describes.
    Cross-Provider reuse is structurally impossible: this function reads only
    ``spec.credential_binding_name`` for ``platform_secret`` Providers.
    """
    if spec.credential_source != CredentialSource.PLATFORM_SECRET:
        return ""
    # Worker requests use request-scoped Secrets Store values; no previously
    # cached global credential can satisfy a missing/rotated binding.
    scoped = scoped_secret(spec.credential_binding_name)
    raw = (
        os.environ.get(spec.credential_binding_name, "")
        if scoped is None else scoped
    )
    if not raw:
        return ""
    if _looks_like_placeholder(raw):
        return ""
    return raw


async def ensure_any_platform_secret() -> None:
    """Find one usable credential for workspace has_key without reading all keys.

    Unlike provider-readiness, this is a boolean existence check. It may stop
    at the first valid credential, retaining accurate false/true semantics.
    """
    from .worker_env import load_request_secret

    for spec in list_platform_providers():
        if spec.credential_source == CredentialSource.PLATFORM_SECRET:
            await load_request_secret(spec.credential_binding_name)
            if is_secret_present(spec):
                break


async def ensure_all_platform_secrets() -> None:
    """Resolve keys only for an explicit cross-provider readiness/health view.

    Ordinary Worker entry and a single-model POST never pay for these reads.
    """
    from .worker_env import load_request_secret

    for spec in list_platform_providers():
        if spec.credential_source == CredentialSource.PLATFORM_SECRET:
            await load_request_secret(spec.credential_binding_name)


async def ensure_route_secrets(
    model_id: str, *, product_tier: str = "free", image_input: bool = False,
) -> None:
    """Load only the permitted candidates' keys ahead of synchronous routing.

    The current canonical router has a synchronous credential-ready guard.
    Preparing the actual candidate set retains that fail-closed contract and
    prevents unrelated Provider bindings from being fetched for one model.
    """
    from .tier_fallback import effective_tier_fallback, tier_full_order, tier_image_order
    if image_input:
        # Owner decision 2026-12-17: an image request walks its grade's image
        # order, so those are the candidates whose keys this request may read.
        image_order = tier_image_order(product_tier)
        if image_order:
            candidates = list(image_order) if model_id == image_order[0] else [model_id]
            await _load_candidate_secrets(candidates)
            return
        # No image order assigned: the request keeps the route it always had.
    full_order = tier_full_order(product_tier)
    tier_primary = full_order[0] if full_order else ""
    tier_rosters = effective_tier_fallback()
    # The router attaches a grade's roster whenever the selected model is
    # that grade's own primary, for every grade alike. Loading must prepare
    # the same candidate set: inside a Worker request an unloaded binding
    # reads empty, so a paid roster whose keys were never loaded would be
    # filtered to the primary alone and never walk.
    if tier_primary and model_id == tier_primary:
        if product_tier not in tier_rosters:
            from .errors import InvalidRequest
            raise InvalidRequest("Unsupported product tier.")
        candidates = [model_id, *tier_rosters[product_tier]]
    elif full_order and model_id in full_order:
        # #10261: the caller started on an order this grade held a moment ago.
        candidates = list(full_order)
    else:
        candidates = [model_id]
    await _load_candidate_secrets(candidates)


async def _load_candidate_secrets(candidates: list[str]) -> None:
    """Load each candidate Provider's platform key once, by binding name."""
    from .catalog import get_catalog_by_id
    from .worker_env import load_request_secret

    seen: set[str] = set()
    for candidate in candidates:
        model = get_catalog_by_id(candidate)
        if model is None:
            continue
        spec = get_platform_provider(model.platform_provider_id)
        if spec is None or spec.credential_source != CredentialSource.PLATFORM_SECRET:
            continue
        binding = spec.credential_binding_name
        if binding not in seen:
            seen.add(binding)
            await load_request_secret(binding)


def is_secret_present(spec: PlatformProviderSpec) -> bool:
    """Return whether the Provider's credential requirement is satisfied.

    Keyless ``none`` routes are ready by definition once the fixed Provider spec
    exists. ``request_byok`` is intentionally not satisfied by this server-owned
    plane; it must use the separate BYOK request path.
    """
    if spec.credential_source == CredentialSource.NONE:
        return True
    if spec.credential_source == CredentialSource.REQUEST_BYOK:
        return False
    return bool(resolve_secret(spec))


def credential_failure_reason(spec: PlatformProviderSpec | None) -> str:
    """Return a value-free reason a platform credential is unusable.

    Distinguishes an unresolved binding (``missing``), a runtime fetch failure
    (``error:<token>``), and an empty/placeholder value. Used only for bounded
    diagnostics; the secret value is never included.
    """
    if spec is None or spec.credential_source != CredentialSource.PLATFORM_SECRET:
        return ""
    scoped = scoped_secret(spec.credential_binding_name)
    if scoped is None:
        return ""  # Not inside a Worker request; no request-scoped binding.
    status = secret_status(spec.credential_binding_name)
    if status.startswith("error:") or status in ("missing", "empty"):
        return status
    if not scoped:
        return "empty" if status == "resolved" else "unresolved"
    if _looks_like_placeholder(scoped):
        return "placeholder"
    return ""


def any_platform_secret_present() -> bool:
    """Return whether any platform_secret Provider has a resolved secret.

    Keyless (``none``) and per-request (``request_byok``) Providers never count:
    this answers "does the platform own at least one live credential?" used by
    the health/workspace surface (#1933 S2). Secret values are never exposed.
    """
    for spec in _PLATFORM_PROVIDERS.values():
        if spec.credential_source == CredentialSource.PLATFORM_SECRET:
            if bool(resolve_secret(spec)):
                return True
    return False


def live_ready() -> bool:
    """Return whether the gateway is live and has a usable credential source.

    Live readiness no longer depends on the OpenRouter key (#1933 S2): it is
    satisfied when provider mode is live AND either (a) a platform-owned secret
    is configured, or (b) a keyless (``none``) platform Provider route is
    registered (e.g. the anonymous Kilo route). Never exposes values.
    """
    from app.pilot.b14_runtime_config import runtime_config

    if not runtime_config.is_live:
        return False
    if any_platform_secret_present():
        return True
    for spec in _PLATFORM_PROVIDERS.values():
        if spec.credential_source == CredentialSource.NONE:
            return True
    return False


def _validate_origin(origin: str, allowed_hosts: tuple[str, ...]) -> None:
    """Validate a fixed Provider origin (SSRF + host allow-list)."""
    parsed = urlparse(origin)
    if parsed.scheme != "https":
        raise ValueError("platform provider base origin must use https://")
    if parsed.username or parsed.password:
        raise ValueError("platform provider base origin must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("platform provider base origin must not contain query/fragment")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("platform provider base origin must have a hostname")
    if host in ("localhost", "localhost.localdomain", "local", "broadcasthost"):
        raise ValueError("platform provider base origin must not point to localhost")
    if allowed_hosts and host not in allowed_hosts:
        raise ValueError(f"platform provider host {host} not in allow-list")
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return
    if (
        addr.is_loopback
        or addr.is_private
        or addr.is_link_local
        or addr.is_unspecified
        or addr.is_multicast
        or addr.is_reserved
    ):
        raise ValueError("platform provider base origin must not point to a non-routable address")
