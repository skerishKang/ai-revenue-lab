"""Worker-native composition of the Claw P01/Engine client (#2229).

Builds the existing B54 P01 adapter/client from trusted B62 Worker bindings and
a Pyodide-compatible Service Binding transport. This module never reads
``os.environ``: the deployed Python Worker has no process environment carrying
``P01_ENGINE_*`` values, so the previous ``p01_adapter_from_environment`` path
was production-dead. A missing or malformed binding fails closed to ``None``
before any network transport is constructed.

The Engine target is the fixed ``P01_ENGINE_SERVICE`` Service Binding reused
through ``CloudflareEngineServiceTransport`` (the same bounded, Worker-compatible
transport already proven for the orchestration bridge), not a browser-supplied
base URL and not a stdlib ``urllib`` socket that cannot run in Pyodide.
"""

from __future__ import annotations

import logging
from typing import Any

from kagent.p01_adapter import P01_APP_ID, P01CoreOrchestrationAdapter
from kagent.p01_orchestration_client import P01EngineOrchestrationClient
from kagent.p01_approval_continuation import P01EngineApprovalContinuationClient
from padiem_ai_engine_client import PadiemAiEngineClient

from .worker_config import (
    IDENTITY_AUTHORITY_SERVICE_BINDING_NAME,
    P01_DIAG_CLIENT_CONSTRUCTOR_ERROR,
    P01_DIAG_COMPOSITION_UNAVAILABLE,
    binding_value,
    p01_engine_binding_diagnostic,
    p01_engine_config_from_worker_bindings,
)
from .swallowed_failure_log import log_swallowed_failure
from .worker_orchestration import CloudflareEngineServiceTransport

_LOG = logging.getLogger(__name__)


def _claw_engine_client(
    env: Any,
    *,
    request_factory: Any,
) -> tuple[PadiemAiEngineClient | None, str | None]:
    """One fail-closed Engine client for every B54 P01 lane (#2229, #2961).

    Resume and orchestrate must travel the same Service Binding transport, the
    same caller identity, and the same app identity, so the continuation lane
    never becomes a second Engine protocol.
    """
    try:
        config = p01_engine_config_from_worker_bindings(env)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_p01_composition",
            stage="engine_config", exc=exc)
        return None, P01_DIAG_COMPOSITION_UNAVAILABLE
    if config is None:
        try:
            binding_diagnostic = p01_engine_binding_diagnostic(env)
        except Exception:
            binding_diagnostic = None
        return None, binding_diagnostic or P01_DIAG_COMPOSITION_UNAVAILABLE
    try:
        transport = CloudflareEngineServiceTransport(
            config.service_binding,
            request_factory=request_factory,
        )
        return (
            PadiemAiEngineClient(
                transport=transport,
                app_id=P01_APP_ID,
                caller_id=config.caller_id,
                credential=config.credential,
            ),
            None,
        )
    except (TypeError, ValueError):
        return None, P01_DIAG_CLIENT_CONSTRUCTOR_ERROR
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_p01_composition",
            stage="engine_client_build", exc=exc)
        return None, P01_DIAG_COMPOSITION_UNAVAILABLE


def compose_p01_lanes(
    client: PadiemAiEngineClient,
    *,
    allow_subject_identity: bool,
) -> tuple[P01CoreOrchestrationAdapter, P01EngineApprovalContinuationClient]:
    """Both B54 P01 lanes over one Engine client (#2229, #2961).

    Factored out of ``build_claw_p01_lanes_with_diagnostic`` so the CPython host
    composes the same two lanes over its own transport instead of restating the
    lane wiring. A single client still backs both lanes, so the decision lane
    can never become a second Engine protocol on either host.
    """
    return (
        P01CoreOrchestrationAdapter(
            P01EngineOrchestrationClient(
                client, allow_subject_identity=allow_subject_identity
            ),
            allow_subject_identity=allow_subject_identity,
        ),
        P01EngineApprovalContinuationClient(client),
    )


def build_claw_engine_client_with_diagnostic(
    env: Any,
    *,
    request_factory: Any,
) -> tuple[PadiemAiEngineClient | None, str | None]:
    """Public accessor of the one fail-closed Engine client of every B54 lane (#3210).

    The A6 image-attachment canary seam composes this same client (same Worker
    bindings, Service Binding transport, caller identity, and app identity), so
    an attachment lane can never become a second Engine protocol.
    """
    return _claw_engine_client(env, request_factory=request_factory)


def build_claw_p01_adapter(
    env: Any,
    *,
    request_factory: Any,
) -> P01CoreOrchestrationAdapter | None:
    """Compose the Claw P01 adapter from Worker bindings, or fail closed to None.

    ``request_factory`` is the Worker ``Request`` constructor used by the Service
    Binding transport; it is supplied by the caller (``worker.py``) so this module
    stays free of any runtime import of the ``workers`` package.
    """
    adapter, _ = build_claw_p01_adapter_with_diagnostic(env, request_factory=request_factory)
    return adapter


def build_claw_p01_lanes_with_diagnostic(
    env: Any,
    *,
    request_factory: Any,
) -> tuple[
    P01CoreOrchestrationAdapter | None,
    P01EngineApprovalContinuationClient | None,
    str | None,
]:
    """Compose both B54 P01 lanes from one Engine client (#2229, #2961).

    The orchestrate lane and the owner-decision continuation lane must travel the
    same transport, caller identity, and app identity, so a single client backs
    both and the decision lane can never become a second Engine protocol.
    """
    client, diagnostic = _claw_engine_client(env, request_factory=request_factory)
    if client is None:
        return None, None, diagnostic
    try:
        # #3382: the canonical USER lane is enabled exactly when the trusted
        # Control Plane identity authority is bound. With the lane on, the
        # signed-in B62 session resolves its canonical subject server-side
        # (current_user_id -> B54 canonical session -> sub_*) and the P01 wire
        # carries it for A7 admission; without the binding the lane stays off
        # and the historical subjectless contract is preserved.
        identity_authority_bound = (
            binding_value(env, IDENTITY_AUTHORITY_SERVICE_BINDING_NAME) is not None
        )
        adapter, continuation = compose_p01_lanes(
            client, allow_subject_identity=identity_authority_bound
        )
        return adapter, continuation, None
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="claw_p01_composition",
            stage="p01_lanes_compose", exc=exc)
        return None, None, P01_DIAG_COMPOSITION_UNAVAILABLE


def build_claw_p01_adapter_with_diagnostic(
    env: Any,
    *,
    request_factory: Any,
) -> tuple[P01CoreOrchestrationAdapter | None, str | None]:
    """Same fail-closed composition as ``build_claw_p01_adapter``, plus one
    bounded public-safe diagnostic (#2413).

    On success returns ``(adapter, None)`` exactly as before. On failure returns
    ``(None, diagnostic)`` where the diagnostic is one fixed constant from
    ``worker_config`` describing *which* composition step failed. Exception
    messages, types, and any binding values are never propagated: the
    diagnostic vocabulary is closed and non-secret.
    """
    adapter, _, diagnostic = build_claw_p01_lanes_with_diagnostic(
        env, request_factory=request_factory
    )
    return adapter, diagnostic


def build_claw_p01_continuation_client_with_diagnostic(
    env: Any,
    *,
    request_factory: Any,
) -> tuple[P01EngineApprovalContinuationClient | None, str | None]:
    """The #2961 decision lane, composed over the same single Engine client."""
    _, continuation, diagnostic = build_claw_p01_lanes_with_diagnostic(
        env, request_factory=request_factory
    )
    return continuation, diagnostic


__all__ = [
    "build_claw_engine_client_with_diagnostic",
    "compose_p01_lanes",
    "build_claw_p01_adapter",
    "build_claw_p01_adapter_with_diagnostic",
    "build_claw_p01_continuation_client_with_diagnostic",
    "build_claw_p01_lanes_with_diagnostic",
]
