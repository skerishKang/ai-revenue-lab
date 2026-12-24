from __future__ import annotations

import logging
import re
from collections.abc import Mapping
import inspect
from dataclasses import dataclass, field, replace
from typing import Any

from .config import (
    MOCK_REASON_LIVE_DEADMAN,
    MOCK_REASON_RUNTIME_BINDING_MISSING,
    ConfigError,
    Settings,
)
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

WORKER_BINDING_NAMES = frozenset({
    "PADIEM_CHAT_RUNTIME_MODE",
    "BYOK_VIA_B14",
    "PADIEM_CHAT_B14_BASE_URL",
    # #5784: the upstream switch. Plain vars on both platforms — a Worker binding
    # here, an environment variable on a host — so the same names read everywhere.
    "B14_UPSTREAM_MODE",
    "B14_UPSTREAM_URL",
    "PADIEM_CHAT_B66_QUOTE_BASE_URL",
    "PADIEM_CHAT_TIMEOUT_SECONDS",
    "PADIEM_CHAT_LIVE_ENABLED",
    "PADIEM_CHAT_WEB_PROVIDER",
    "FIRECRAWL_API_KEY",
    "PADIEM_CHAT_DAUM_REST_API_KEY",
    "TINYFISH_API_KEY",
    "PADIEM_CHAT_WEB_TIMEOUT_SECONDS",
    "PADIEM_CHAT_AUTH_MODE",
    "PADIEM_CHAT_PUBLIC_BASE_URL",
    "PADIEM_CHAT_GOOGLE_CLIENT_ID",
    "PADIEM_CHAT_GOOGLE_CLIENT_SECRET",
    "PADIEM_CHAT_SESSION_SECRET",
    "PADIEM_CHAT_CUSTOM_KEY_SECRET",
    "PADIEM_CHAT_CUSTOM_KEY_PREVIOUS_SECRETS",
    "PADIEM_CHAT_CUSTOM_KEY_LEGACY_SESSION_SECRETS",
    "PADIEM_CHAT_SESSION_MAX_AGE_SECONDS",
    "PADIEM_CHAT_QUOTA_SALT",
    "PADIEM_CHAT_ANONYMOUS_BURST_LIMIT",
    "PADIEM_CHAT_ANONYMOUS_DAILY_LIMIT",
    "PADIEM_CHAT_USER_BURST_LIMIT",
    "PADIEM_CHAT_USER_DAILY_LIMIT",
    "PADIEM_CHAT_GLOBAL_DAILY_LIMIT",
})
D1_BINDING_NAME = "PADIEM_CHAT_DB"
B14_SERVICE_BINDING_NAME = "B14_SERVICE"
# Deployment-owned server-to-server proof secret for the B14 platform-credential
# execution lane. The value lives only in Cloudflare Secrets Store; the browser
# never holds it and it is never part of a request body.
B14_SERVICE_PROOF_SECRET_BINDING_NAME = "PADIEM_B14_SERVICE_PROOF_SECRET"
# #4643: the Service Binding this Chat Worker uses to reach the private
# `padiem-voice-stt` Worker. The browser never holds this binding; it posts to
# /api/voice/transcribe and this Worker forwards. No entry exists in
# apps/padiem-chat/wrangler.toml yet, so until CENTRAL adds it the app resolves
# to None and every voice route fails closed with `voice_stt_unavailable`.
VOICE_STT_SERVICE_BINDING_NAME = "VOICE_STT_SERVICE"
B66_PDF_RENDERER_SERVICE_BINDING_NAME = "B66_PDF_RENDERER_SERVICE"
# #2824: the private isolated Parser Authority Worker. Chat forwards the bounded
# Core request envelope over this Service Binding; absent binding keeps the
# async parser authority uninstalled, so binary parsing fails closed.
DOCUMENT_PARSER_SERVICE_BINDING_NAME = "DOCUMENT_PARSER_SERVICE"
IDENTITY_AUTHORITY_SERVICE_BINDING_NAME = "IDENTITY_AUTHORITY_SERVICE"
WORKSPACE_R2_BINDING_NAME = "PADIEM_WORKSPACE_FILES"
# #2830 B-1B private Google OAuth workspace-truth Service Binding. Resolved from
# trusted Worker bindings only and never from request input. No entry exists in
# apps/padiem-chat/wrangler.toml yet: a separate activation slice owns that, so
# until then this resolves to None and every composition path fails closed.
GOOGLE_OAUTH_SERVICE_BINDING_NAME = "GOOGLE_OAUTH_STATE_SERVICE"

# #3094 local-access truth source boundary. Resolved from trusted Worker
# bindings only and never from request input. No entry exists in
# apps/padiem-chat/wrangler.toml: the #3080 broker authority runtime is not a
# deployed service yet, so this resolves to None and the app keeps the
# fail-closed unconfigured local-access source until a trusted boundary exists.
LOCAL_AGENT_BROKER_AUTHORITY_SERVICE_BINDING_NAME = "LOCAL_AGENT_BROKER_AUTHORITY_SERVICE"

# Worker-native P01/Engine configuration surface (#2229). Owned by B62 deployment
# composition and read only from trusted Worker bindings — never from os.environ
# and never from browser/request input. The Engine target is the fixed
# ``P01_ENGINE_SERVICE`` Service Binding; caller identity/credential are
# server/deployment-owned. Missing or malformed values fail closed.
P01_ENGINE_SERVICE_BINDING_NAME = "P01_ENGINE_SERVICE"
P01_ENGINE_CALLER_ID_ENV = "P01_ENGINE_CALLER_ID"
P01_ENGINE_CREDENTIAL_ENV = "P01_ENGINE_CREDENTIAL"
P01_ENGINE_BINDING_NAMES = frozenset({
    P01_ENGINE_SERVICE_BINDING_NAME,
    P01_ENGINE_CALLER_ID_ENV,
    P01_ENGINE_CREDENTIAL_ENV,
})
_P01_CALLER_ID_MAX = 64
_P01_CREDENTIAL_MIN_BYTES = 32
_P01_CREDENTIAL_MAX_BYTES = 512
_P01_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,127}$")

# Bounded public-safe binding diagnostics (#2413). Fixed constants only: they
# classify *which* validation step failed closed without ever carrying a
# credential value, credential length, caller value, binding content, or any
# exception text.
P01_DIAG_ENGINE_SERVICE_MISSING = "engine_service_missing"
P01_DIAG_CALLER_ID_SHAPE_INVALID = "caller_id_shape_invalid"
P01_DIAG_CREDENTIAL_LENGTH_INVALID = "credential_length_invalid"
P01_DIAG_CLIENT_CONSTRUCTOR_ERROR = "client_constructor_error"
P01_DIAG_COMPOSITION_UNAVAILABLE = "composition_unavailable"
P01_DIAG_TRANSPORT_CONSTRUCTOR_ERROR = "transport_constructor_error"
P01_DIAG_CLIENT_CONSTRUCTOR_UNEXPECTED = "client_constructor_unexpected"
P01_DIAG_P01_LANES_CONTRACT_ERROR = "p01_lanes_contract_error"
P01_DIAG_P01_LANES_COMPOSITION_ERROR = "p01_lanes_composition_error"
P01_DIAG_CALENDAR_READ_ACTIVATION_UNAVAILABLE = "calendar_read_activation_unavailable"
P01_DIAG_CALENDAR_READ_STATE_UNAVAILABLE = "calendar_read_state_unavailable"
P01_DIAG_CONNECTOR_TOOL_UNAVAILABLE = "connector_tool_unavailable"
P01_COMPOSITION_DIAGNOSTICS = frozenset({
    P01_DIAG_ENGINE_SERVICE_MISSING,
    P01_DIAG_CALLER_ID_SHAPE_INVALID,
    P01_DIAG_CREDENTIAL_LENGTH_INVALID,
    P01_DIAG_CLIENT_CONSTRUCTOR_ERROR,
    P01_DIAG_COMPOSITION_UNAVAILABLE,
    P01_DIAG_TRANSPORT_CONSTRUCTOR_ERROR,
    P01_DIAG_CLIENT_CONSTRUCTOR_UNEXPECTED,
    P01_DIAG_P01_LANES_CONTRACT_ERROR,
    P01_DIAG_P01_LANES_COMPOSITION_ERROR,
    P01_DIAG_CALENDAR_READ_ACTIVATION_UNAVAILABLE,
    P01_DIAG_CALENDAR_READ_STATE_UNAVAILABLE,
    P01_DIAG_CONNECTOR_TOOL_UNAVAILABLE,
})

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "base-uri 'none'; "
    "object-src 'none'; "
    "frame-src blob:; "
    "frame-ancestors 'none'; "
    "script-src 'self'; "
    "connect-src 'self' https://www.googleapis.com; "
    "img-src 'self' data: blob:; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; "
    "form-action 'self'"
)
# #4643: the shared Chat/Claw voice composer needs `getUserMedia` on this origin
# only. `microphone=(self)` re-enables the microphone for same-origin documents
# and nothing else: camera and geolocation stay fully denied, and a cross-origin
# iframe still cannot capture audio. This header change is necessary but NOT
# sufficient for live STT: the STT Worker deployment gate, the canonical Control
# Plane bindings and the `voice.stt.*` entitlement grants remain separate,
# CENTRAL-owned activation steps. Nothing here weakens auth or the cost guard.
PERMISSIONS_POLICY = "camera=(), microphone=(self), geolocation=()"

BASE_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "Permissions-Policy": PERMISSIONS_POLICY,
}


def binding_value(env: Any, key: str) -> Any:
    if isinstance(env, Mapping):
        return env.get(key)
    return getattr(env, key, None)


async def resolve_secret_binding(env: Any, name: str) -> str | None:
    """Resolve one trusted Worker secret binding without exposing its value.

    A missing, unreadable, or empty binding resolves to None so the caller
    fails closed on its own boundary instead of crashing the Worker. The
    resolved value is returned to the caller only; it is never logged.
    """
    bound = binding_value(env, name)
    if bound is None:
        return None
    if isinstance(bound, str):
        return bound or None
    try:
        getter = getattr(bound, "get", None)
    except Exception:
        # A binding whose own attribute access raises is unreadable, not
        # fatal: the documented contract is that the caller fails closed on
        # its own boundary instead of the Worker crashing at composition time.
        return None
    if not callable(getter):
        return None
    try:
        pending = getter()
        if inspect.isawaitable(pending):
            pending = await pending
    except Exception as exc:
        # Never chain or publish the binding exception: it may carry secret
        # material, account identifiers, or internal endpoints.
        log_swallowed_failure(
            _LOG, event="worker_config", stage="resolve_secret_binding", exc=exc)
        return None
    if isinstance(pending, str) and pending:
        return pending
    return None


#: #5441: the transactional-mail credential is ONE channel credential, reused.
#:
#: The order is reuse-first. The already provisioned owner-side channel names
#: come first, so a deployment never has to mint a second credential for the
#: lost-password reset mail, and the account Secrets Store (where every other
#: PADIEM credential of this account lives) is a valid home for the very same
#: value. A Secrets Store binding is an async ``.get()`` capability, not a
#: string, so every one of these names is resolved through
#: :func:`resolve_secret_binding` and never read raw.
MAIL_API_KEY_BINDING_NAMES: tuple[str, ...] = (
    "B66_ALERT_RESEND_API_KEY",
    "PADIEM_CHAT_PASSWORD_RESET_RESEND_API_KEY",
    "PADIEM_RESEND_API_KEY",
)
MAIL_FROM_BINDING_NAMES: tuple[str, ...] = (
    "B66_ALERT_EMAIL_FROM",
    "PADIEM_CHAT_PASSWORD_RESET_EMAIL_FROM",
    "PADIEM_RESEND_EMAIL_FROM",
)


async def resolve_first_secret_binding(env: Any, names: tuple[str, ...]) -> str | None:
    """Resolve the first readable secret among ``names``.

    Every candidate is resolved through :func:`resolve_secret_binding`, so a
    plain Worker secret and an account Secrets Store secret are both accepted
    and a missing or unreadable binding never raises. The first name that
    resolves wins, which keeps the reuse order explicit and auditable.
    """
    for name in names:
        value = await resolve_secret_binding(env, name)
        if value:
            return value
    return None


async def resolve_web_secrets_store_keys(env: Any) -> dict[str, str]:
    """Resolve only the selected public Search keys from trusted Worker bindings.

    Cloudflare Secrets Store bindings are async .get() capabilities; they are
    NOT plaintext. Never read a key in mock/off mode, expose errors, or
    substitute a missing TinyFish credential with the Daum credential.
    Ordinary direct secret_text bindings remain backward compatible.
    """
    mode = str(binding_value(env, "PADIEM_CHAT_RUNTIME_MODE") or "mock").strip().lower()
    armed = str(binding_value(env, "PADIEM_CHAT_LIVE_ENABLED") or "false").strip().lower() == "true"
    selected = binding_value(env, "PADIEM_CHAT_WEB_PROVIDER")
    if selected is None:
        selected = "tinyfish_daum" if mode == "b14" and armed else "off"
    selected = str(selected).strip().lower()
    names: tuple[str, ...]
    if selected == "tinyfish":
        names = ("TINYFISH_API_KEY",)
    elif selected == "daum":
        names = ("PADIEM_CHAT_DAUM_REST_API_KEY",)
    elif selected == "tinyfish_daum":
        names = ("TINYFISH_API_KEY", "PADIEM_CHAT_DAUM_REST_API_KEY")
    else:
        return {}

    resolved: dict[str, str] = {}
    for name in names:
        bound = binding_value(env, name)
        if bound is None:
            continue  # Settings.from_values enforces the missing-key gate.
        if isinstance(bound, str):
            value = bound
        else:
            getter = getattr(bound, "get", None)
            if not callable(getter):
                raise ConfigError("selected public web credential binding is invalid")
            try:
                pending = getter()
                if not inspect.isawaitable(pending):
                    raise TypeError("unexpected synchronous Secrets Store capability")
                value = await pending
            except Exception:
                # Never chain or publish provider/FFI exceptions: they may carry
                # credential contents, headers, URLs, or account identifiers.
                raise ConfigError("selected public web credential unavailable") from None
        if not isinstance(value, str) or not value.strip():
            raise ConfigError("selected public web credential unavailable")
        resolved[name] = value
    return resolved


def settings_from_worker_bindings(
    env: Any, *, resolved_web_keys: Mapping[str, str] | None = None
) -> Settings:
    runtime_mode = binding_value(env, "PADIEM_CHAT_RUNTIME_MODE") or "mock"
    live_enabled = binding_value(env, "PADIEM_CHAT_LIVE_ENABLED") or "false"
    explicit_web_provider = binding_value(env, "PADIEM_CHAT_WEB_PROVIDER")
    # Source default only when real public B14 execution has been explicitly armed.
    # Mock and B14 deadman-switch-off modes retain zero-network off default.
    default_web_provider = (
        "tinyfish_daum"
        if str(runtime_mode).strip().lower() == "b14"
        and str(live_enabled).strip().lower() == "true"
        else "off"
    )
    settings = Settings.from_values(
        runtime_mode=runtime_mode,
        file_lane_origin=binding_value(env, "PADIEM_CHAT_FILE_LANE_ORIGIN"),
        b14_base_url=binding_value(env, "PADIEM_CHAT_B14_BASE_URL"),
        b14_upstream_mode=binding_value(env, "B14_UPSTREAM_MODE"),
        b14_upstream_url=binding_value(env, "B14_UPSTREAM_URL"),
        byok_via_b14=binding_value(env, "BYOK_VIA_B14") or "true",
        b66_quote_base_url=binding_value(env, "PADIEM_CHAT_B66_QUOTE_BASE_URL"),
        timeout_seconds=binding_value(env, "PADIEM_CHAT_TIMEOUT_SECONDS") or "600",
        completed_timeout_seconds=binding_value(env, "PADIEM_CHAT_COMPLETED_TIMEOUT_SECONDS") or "600",
        live_enabled=live_enabled,
        web_provider=default_web_provider if explicit_web_provider is None else explicit_web_provider,
        firecrawl_api_key=binding_value(env, "FIRECRAWL_API_KEY"),
        daum_rest_api_key=(
            binding_value(env, "PADIEM_CHAT_DAUM_REST_API_KEY")
            if resolved_web_keys is None
            else resolved_web_keys.get("PADIEM_CHAT_DAUM_REST_API_KEY")
        ),
        tinyfish_api_key=(
            binding_value(env, "TINYFISH_API_KEY")
            if resolved_web_keys is None
            else resolved_web_keys.get("TINYFISH_API_KEY")
        ),
        web_timeout_seconds=binding_value(env, "PADIEM_CHAT_WEB_TIMEOUT_SECONDS") or "30",
        auth_mode=binding_value(env, "PADIEM_CHAT_AUTH_MODE") or "off",
        public_base_url=binding_value(env, "PADIEM_CHAT_PUBLIC_BASE_URL"),
        public_base_urls=binding_value(env, "PADIEM_CHAT_PUBLIC_BASE_URLS"),
        google_client_id=binding_value(env, "PADIEM_CHAT_GOOGLE_CLIENT_ID"),
        google_client_secret=binding_value(env, "PADIEM_CHAT_GOOGLE_CLIENT_SECRET"),
        session_secret=binding_value(env, "PADIEM_CHAT_SESSION_SECRET"),
        custom_key_secret=binding_value(env, "PADIEM_CHAT_CUSTOM_KEY_SECRET"),
        custom_key_previous_secrets=binding_value(
            env, "PADIEM_CHAT_CUSTOM_KEY_PREVIOUS_SECRETS"
        ),
        custom_key_legacy_session_secrets=binding_value(
            env, "PADIEM_CHAT_CUSTOM_KEY_LEGACY_SESSION_SECRETS"
        ),
        session_max_age_seconds=binding_value(env, "PADIEM_CHAT_SESSION_MAX_AGE_SECONDS") or str(7 * 24 * 3600),
        quota_salt=binding_value(env, "PADIEM_CHAT_QUOTA_SALT"),
        anonymous_burst_limit=binding_value(env, "PADIEM_CHAT_ANONYMOUS_BURST_LIMIT") or "4",
        anonymous_daily_limit=binding_value(env, "PADIEM_CHAT_ANONYMOUS_DAILY_LIMIT") or "20",
        user_burst_limit=binding_value(env, "PADIEM_CHAT_USER_BURST_LIMIT") or "8",
        feedback_daily_limit=binding_value(env, "PADIEM_CHAT_FEEDBACK_DAILY_LIMIT") or "10",
        feedback_max_chars=binding_value(env, "PADIEM_CHAT_FEEDBACK_MAX_CHARS") or "4000",
         user_daily_limit=binding_value(env, "PADIEM_CHAT_USER_DAILY_LIMIT") or "100",
         global_daily_limit=binding_value(env, "PADIEM_CHAT_GLOBAL_DAILY_LIMIT") or "1000",
         conversion_daily_limits=binding_value(env, "PADIEM_CHAT_CONVERSION_DAILY_LIMITS"),
         conversion_max_bytes=binding_value(env, "PADIEM_CHAT_CONVERSION_MAX_BYTES"),
         conversion_max_pages=binding_value(env, "PADIEM_CHAT_CONVERSION_MAX_PAGES"),
         lovetree_account_delete_url=binding_value(env, "PADIEM_CHAT_LOVETREE_ACCOUNT_DELETE_URL"),
        account_delete_rpc_secret=binding_value(env, "PADIEM_CHAT_ACCOUNT_DELETE_RPC_SECRET"),
        password_rpc_secret=binding_value(env, "PADIEM_CHAT_PASSWORD_RPC_SECRET"),
        auth_admin_secret=binding_value(env, "PADIEM_AUTH_ADMIN_SECRET"),
        email_login_via_shared=binding_value(env, "PADIEM_CHAT_EMAIL_LOGIN_VIA_SHARED"),
        local_verify_enabled=binding_value(env, "PADIEM_CHAT_LOCAL_VERIFY_ENABLED"),
        email_recovery_enabled=binding_value(env, "PADIEM_AUTH_EMAIL_RECOVERY_ENABLED"),
        password_find_enabled=binding_value(env, "PADIEM_AUTH_PASSWORD_FIND_ENABLED"),
        email_confirmation_enabled=binding_value(env, "PADIEM_AUTH_EMAIL_CONFIRMATION_ENABLED"),
        connector_account_shadow_enabled=binding_value(env, "PADIEM_CHAT_CONNECTOR_ACCOUNT_SHADOW_ENABLED"),
        connector_account_key_enabled=binding_value(env, "PADIEM_CHAT_CONNECTOR_ACCOUNT_KEY_ENABLED"),
        pc_scope_tenant_only_enabled=binding_value(env, "PADIEM_CHAT_PC_SCOPE_TENANT_ONLY_ENABLED"),
        connector_token_account_enabled=binding_value(env, "PADIEM_CHAT_CONNECTOR_TOKEN_ACCOUNT_ENABLED"),
    )
    if not binding_value(env, "PADIEM_CHAT_RUNTIME_MODE"):
        # No runtime-mode binding: the mock above is a default, not a choice.
        return replace(settings, mock_reason=MOCK_REASON_RUNTIME_BINDING_MISSING)
    return settings


@dataclass(frozen=True, slots=True)
class P01EngineWorkerConfig:
    service_binding: Any = field(repr=False)
    caller_id: str
    credential: str = field(repr=False)


def p01_engine_config_from_worker_bindings(env: Any) -> P01EngineWorkerConfig | None:
    """Project the Worker-native P01/Engine surface from trusted bindings.

    Returns ``None`` (fail closed, before any transport) unless the Engine
    Service Binding is present and both server-owned caller values are well
    formed. Never consults ``os.environ``.
    """
    config, _ = _p01_engine_config_and_diagnostic(env)
    return config


def p01_engine_binding_diagnostic(env: Any) -> str | None:
    """Classify why the P01 binding surface fails closed (#2413).

    Returns one bounded public-safe constant
    (``engine_service_missing`` / ``caller_id_shape_invalid`` /
    ``credential_length_invalid``) or ``None`` when the binding surface is
    valid. The diagnostic is derived from the same validation order as
    ``p01_engine_config_from_worker_bindings`` and never exposes values,
    lengths, hashes, or exception text.
    """
    _, diagnostic = _p01_engine_config_and_diagnostic(env)
    return diagnostic


def validate_p01_caller_and_credential(caller_id: str, credential: str) -> str | None:
    """The single P01 caller-identity validation (#2229), shared by both hosts.

    The deployed Worker projects these values from bindings and the CPython host
    reads them from its own environment; both must accept exactly the same
    shape, so the rule lives here once and returns one bounded constant or
    ``None``. No value, length or hash is returned.
    """
    if (
        not caller_id
        or len(caller_id) > _P01_CALLER_ID_MAX
        or not _P01_SAFE_ID_RE.fullmatch(caller_id)
    ):
        return P01_DIAG_CALLER_ID_SHAPE_INVALID
    credential_bytes = len(credential.encode("utf-8"))
    if not _P01_CREDENTIAL_MIN_BYTES <= credential_bytes <= _P01_CREDENTIAL_MAX_BYTES:
        return P01_DIAG_CREDENTIAL_LENGTH_INVALID
    return None


def _p01_engine_config_and_diagnostic(
    env: Any,
) -> tuple[P01EngineWorkerConfig | None, str | None]:
    service_binding = binding_value(env, P01_ENGINE_SERVICE_BINDING_NAME)
    raw_caller = binding_value(env, P01_ENGINE_CALLER_ID_ENV)
    raw_credential = binding_value(env, P01_ENGINE_CREDENTIAL_ENV)
    caller_id = raw_caller.strip() if isinstance(raw_caller, str) else ""
    credential = raw_credential if isinstance(raw_credential, str) else ""

    if service_binding is None and not caller_id and not credential:
        return None, P01_DIAG_ENGINE_SERVICE_MISSING
    if service_binding is None:
        return None, P01_DIAG_ENGINE_SERVICE_MISSING
    diagnostic = validate_p01_caller_and_credential(caller_id, credential)
    if diagnostic is not None:
        return None, diagnostic
    return (
        P01EngineWorkerConfig(
            service_binding=service_binding,
            caller_id=caller_id,
            credential=credential,
        ),
        None,
    )


def apply_live_deadman_switch(settings: Settings) -> Settings:
    """Keep the public Worker on mock unless live execution is explicitly armed.

    B14 may be configured or independently live for owner verification without that
    implicitly exposing public B62 live execution. The switch is deployment-owned
    and browser input cannot influence it.
    """
    if settings.runtime_mode == "b14" and not settings.live_enabled:
        return replace(
            settings, runtime_mode="mock", mock_reason=MOCK_REASON_LIVE_DEADMAN)
    return settings


# #5568: the PDF→Markdown util page previews the owner's original PDF by
# framing this exact path. The default policy denies all framing, so the frame
# was refused even same-origin and the preview pane could never render the
# document. This is the one inline-preview exception, the same SAMEORIGIN
# contract the Drive case PDF preview ships; the query string is not part of
# `path`, so both display modes of this one owner-scoped route share it.
# Cross-origin framing stays denied and every other path keeps the strict
# default.
_DOCUMENT_CONVERT_ORIGINAL_RE = re.compile(
    r"^/api/document-conversions/items/[A-Za-z0-9_-]{1,128}/original$"
)


def response_headers_for_path(
    path: str,
    *,
    b66_quote_base_url: str | None = None,
) -> dict[str, str]:
    headers = dict(BASE_SECURITY_HEADERS)
    if b66_quote_base_url:
        # Settings already validate this as one HTTPS root origin. Derive the
        # sole frame authority from the same deployment-owned value that powers
        # /api/b66/runtime-config; browser/request input cannot widen CSP.
        headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY.replace(
            "frame-src blob:;",
            f"frame-src blob: {b66_quote_base_url};",
        )
    if _DOCUMENT_CONVERT_ORIGINAL_RE.match(path):
        headers["X-Frame-Options"] = "SAMEORIGIN"
        headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY.replace(
            "frame-ancestors 'none';",
            "frame-ancestors 'self';",
        )
    if path == "/health" or path.startswith("/api/") or path.startswith("/auth/"):
        headers["Cache-Control"] = "no-store"
    return headers
