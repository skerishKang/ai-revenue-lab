"""Cloudflare Python Worker entrypoint for Korean AI Platform.

Environment variables from Worker bindings are injected into the request scope
so that downstream handlers can access them without modifying global state.
Security headers are applied to every response, including static assets.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from workers import Response, WorkerEntrypoint

# Restore INFO operations logs even when the Worker runtime already has a
# handler. Preserve those handlers and leave sampling to Workers settings.
logging.basicConfig(level=logging.INFO)
logging.getLogger().setLevel(logging.INFO)

from app.main import app
from app.pilot.model_registry_file import credential_binding_names

# ---------------------------------------------------------------------------
# Static files — read at module load time (survives Pyodide snapshot)
# ---------------------------------------------------------------------------
_STATIC: dict[str, tuple[bytes, str]] = {}

for _sd in (
    Path(__file__).resolve().parent / "static",
    Path(__file__).resolve().parent.parent / "static",
):
    if _sd.is_dir():
        for _f in sorted(_sd.iterdir()):
            if _f.is_file():
                _mime = {
                    ".css": "text/css",
                    ".js": "application/javascript",
                    ".png": "image/png",
                    ".svg": "image/svg+xml",
                    ".ico": "image/x-icon",
                }.get(_f.suffix.lower(), "application/octet-stream")
                _STATIC[_f.name] = (_f.read_bytes(), _mime)


# ENV keys
#
# Provider credential NAMES are not listed here. They come from the registry the
# catalog installs from (app/pilot/b14_models.json), so onboarding a Provider is
# a registry edit plus the credential on the host that serves it — never an edit
# to this entrypoint. What stays fixed below is the non-secret deployment
# surface, the deployment-owned caller proof, and the Secrets Store slots that
# wrangler.toml still declares while no registry Provider occupies them.
#
# A name this deployment has no binding for is simply not collected, so its
# routes resolve no credential and fail closed. That is how a credential held
# only on COM2 stays unusable here instead of borrowing another Provider's key.
_FIXED_ENV_KEYS = frozenset({
    "BUSINESS14_PROVIDER_REGISTRY_JSON",
    "BUSINESS14_PILOT_BASE_URL",
    "BUSINESS14_PILOT_MODEL_ID",
    "BUSINESS14_PILOT_PROVIDER_ID",
    "BUSINESS14_PILOT_UPSTREAM_MODEL",
    "BUSINESS14_PILOT_TIMEOUT_SECONDS",
    "BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS",
    "BUSINESS14_ATTEMPT_TIMEOUT_SECONDS",
    "BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS",
    "BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS",
    "BUSINESS14_CHAIN_BUDGET_SECONDS",
    "B14_PROVIDER_MODE",
    "PADIEM_B14_CREDENTIAL_03",
    # Deployment-owned server-to-server caller proof for the platform-credential
    # execution lanes. The value lives only in Cloudflare Secrets Store.
    "PADIEM_B14_SERVICE_PROOF_SECRET",
    # #9586: lovetree 전용 앱/실행 설정. 키 값은 비공개 저장소에만 둔다.
    "PADIEM_LOVETREE_SCOUT_CLIENT_KEY",
    "PADIEM_LOVETREE_SCOUT_API_KEY",
    "PADIEM_LOVETREE_SCOUT_COMPLETION_URL",
    "PADIEM_LOVETREE_SCOUT_FREE_MODEL",
    "PADIEM_LOVETREE_SCOUT_FREE_FALLBACK_MODEL",
    "PADIEM_LOVETREE_SCOUT_STORE_PATH",
    "PADIEM_LOVETREE_SCOUT_REUSE_ENABLED",
    # #9622: capture 대화 창구의 공통 일일 한도(앱 키·공유 장부 binding은 재사용).
    "PADIEM_LOVETREE_ASSISTANT_DAILY_LIMIT",
})
_ENV_KEYS = _FIXED_ENV_KEYS | credential_binding_names()

_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _apply_security_headers(response: Any) -> Any:
    """Apply the production response policy to ASGI and Worker responses."""
    for name, value in _SECURITY_HEADERS.items():
        if name == "Cache-Control" and response.headers.get("content-type", "").startswith("text/event-stream"):
            # SSE routes require their explicit proxy-safe no-transform policy.
            continue
        response.headers[name] = value
    return response


# ---------------------------------------------------------------------------
# Worker entrypoint
# ---------------------------------------------------------------------------
class Default(WorkerEntrypoint):
    async def fetch(self, request: Any) -> Any:
        path = urlparse(request.url).path
        observed = path.startswith(("/api/pilot/", "/api/b66/"))
        if observed:
            from app.stack_telemetry import start_trace, finish_trace
            route = "/api/pilot/*" if path.startswith("/api/pilot/") else "/api/b66/*"
            state, trace_token = start_trace(request, "korean-ai-platform", route)
        response = None
        import asgi

        # The public Worker root is a product entrypoint, not the legacy demo
        # home page. Intercept it before ASGI so the production URL cannot fail
        # while rendering the legacy template.
        if urlparse(request.url).path == "/":
            return Response(
                "",
                status=307,
                headers={
                    "Location": "/workspace",
                    **_SECURITY_HEADERS,
                },
            )

        from app.pilot.worker_env import (
            bind_request_env,
            collect_request_bindings,
            reset_request_env,
        )

        # Retain only handles; do not fetch every Provider secret on GET/POST.
        env_overrides = collect_request_bindings(self.env, _ENV_KEYS)

        # Deployment config remains bootstrapped once. Provider credentials
        # are resolved lazily by the chosen route within this request, never
        # written to os.environ or reused across concurrent requests.
        if env_overrides:
            _apply_env_once(env_overrides)
        token = bind_request_env(env_overrides)
        # #5318: the call-ledger D1 handle travels as a request-scoped object,
        # never through the env bridge above. That bridge coerces values with
        # str(), which would turn a database binding into a string and destroy
        # it, and it would widen the secret allowlist for a non-secret binding.
        from app.pilot.call_ledger_store import bind_ledger_env, reset_ledger_env
        from app.pilot.deferred_writes import bind, drain, reset

        ledger_token = bind_ledger_env(self.env)
        writes_token = bind()
        try:
            # Optional protected registry: exact digest/immutable R2 object,
            # installed before ASGI touches any model catalog or fallback.
            from app.pilot.private_runtime_registry import (
                PrivateRegistryUnavailable,
                ensure_private_registry,
            )
            try:
                await ensure_private_registry(self.env)
            except PrivateRegistryUnavailable:
                response = Response(
                    "Model configuration unavailable.",
                    status=503,
                    headers=_SECURITY_HEADERS,
                )
                return response
            native_resp = await asgi.fetch(app, request.js_object, self.env)
            response = _apply_security_headers(native_resp)
            return response
        finally:
            reset_request_env(token)
            try:
                await drain(getattr(self, "ctx", None))
            finally:
                reset(writes_token)
                reset_ledger_env(ledger_token)
                if observed:
                    finish_trace(state, trace_token, response, getattr(self, "ctx", None), self.env)


# ---------------------------------------------------------------------------
# Environment overrides — applied once on first request (deployment-level)
# ---------------------------------------------------------------------------
_env_applied = False


def _apply_env_once(overrides: dict[str, str]) -> None:
    """Apply Worker env bindings exactly once (deployment-level immutable).

    Cloudflare deploys each Worker into fresh isolates.  The env bindings
    are the same for every request served by that deployment.  Applying
    them once on first request is safe: there is exactly one set of
    bindings per deployment, and no isolate-reuse scenario changes them
    mid-lifecycle.

    Callers MUST NOT call this more than once per isolate lifetime.
    """
    global _env_applied
    if _env_applied:
        return
    _env_applied = True

    from app.pilot.config import pilot_settings

    _B14_MAP = {
        "B14_PROVIDER_MODE": "provider_mode",
    }

    from app.pilot.b14_runtime_config import runtime_config
    for env_key, attr in _B14_MAP.items():
        value = overrides.get(env_key)
        if value is not None:
            setattr(runtime_config, attr, value)

    _MAP = {
        "BUSINESS14_PROVIDER_REGISTRY_JSON": "provider_registry_json",
        "BUSINESS14_PILOT_BASE_URL": "pilot_base_url",
        "BUSINESS14_PILOT_MODEL_ID": "pilot_model_id",
        "BUSINESS14_PILOT_PROVIDER_ID": "pilot_provider_id",
        "BUSINESS14_PILOT_UPSTREAM_MODEL": "pilot_upstream_model",
        "BUSINESS14_PILOT_TIMEOUT_SECONDS": "pilot_timeout_seconds",
    }

    for env_key, attr in _MAP.items():
        value = overrides.get(env_key)
        if value is not None:
            setattr(pilot_settings, attr, value)

    from app.pilot.registry import reset_registry
    reset_registry()

    # Only non-secret deployment configuration may enter process globals.
    # Never copy platform-owned API keys into os.environ: dynamic Secrets
    # Store values belong exclusively to the request ContextVar above.
    import os as _os

    _NON_SECRET_ENV_KEYS = {
        "B14_PROVIDER_MODE",
        "BUSINESS14_PROVIDER_REGISTRY_JSON",
        "BUSINESS14_PILOT_BASE_URL",
        "BUSINESS14_PILOT_MODEL_ID",
        "BUSINESS14_PILOT_PROVIDER_ID",
        "BUSINESS14_PILOT_UPSTREAM_MODEL",
        "BUSINESS14_PILOT_TIMEOUT_SECONDS",
        "BUSINESS14_FIRST_BYTE_TIMEOUT_SECONDS",
        "BUSINESS14_ATTEMPT_TIMEOUT_SECONDS",
        "BUSINESS14_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS",
        "BUSINESS14_STREAM_IDLE_TIMEOUT_SECONDS",
        "BUSINESS14_CHAIN_BUDGET_SECONDS",
        "PADIEM_LOVETREE_ASSISTANT_DAILY_LIMIT",
        "PADIEM_LOVETREE_SCOUT_REUSE_ENABLED",
    }
    for _env_key, _value in overrides.items():
        if _env_key in _NON_SECRET_ENV_KEYS:
            _os.environ[_env_key] = str(_value)
