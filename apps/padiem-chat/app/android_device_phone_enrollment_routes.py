"""#9758 phone (Android) connector enrollment HTTP routes — default OFF.

Mounted only when the server-owned switch
``PADIEM_CONNECTOR_PHONE_ENROLLMENT_ENABLED`` composes the phone port
(``connector_owner_runtime_mount.compose_owner_enrollment_from_worker``).
With the switch off neither route exists, so the app is byte-for-byte the
previous behaviour (the redeem path answers exactly as today).

``POST /api/claw/connector/enrollments/redeem``
    The phone's canonical enrollment redeem, on the path the Android app
    already calls. Session-less: the one-time pairing-code possession proof is
    the authentication, and every canonical rule (one-time challenge, 300 s
    expiry, same owner/account/workspace/device, Identity consent and original
    session re-checks, compensating revoke) is enforced by the SAME
    ``CanonicalConnectorEnrollmentAsyncHost.redeem`` the PC path uses. The
    response carries the closed secret-free receipt plus, once, the phone's
    device credential in ``device_credential_b64``. Nothing is logged and the
    response is ``no-store``.

``POST /api/claw/connector/android-enrollment/disconnect``
    The app's own signed owner session (the same-origin guarded
    ``padiem_session`` cookie, exact Origin) disconnects THAT device: the
    canonical Broker binding/credential is revoked and the enrollment consent
    is withdrawn, so the device cannot open a work session and can enroll
    again. The device must belong to the session owner's canonical consent;
    another owner's device is refused before any Broker call.
"""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import logging

from starlette.requests import Request
from starlette.responses import JSONResponse

from padiem_control_plane.contracts import ControlPlaneContractError

from .android_device_enrollment_routes import (
    _consent_payload,
    _error,
    _json,
)
from .claw_connector_enrollment_routes import (
    CONNECTOR_ENROLLMENT_REDEEM_PATH,
    _NO_STORE,
    _SAFE_PROOF,
    _SAFE_VALUE,
    _payload,
    _redeem_error,
    public_redeem_receipt,
)
from .connector_phone_enrollment import CanonicalPhoneEnrollmentCompletion
from .control_plane_identity import AuthSessionSnapshot, IdentityBridgeError
from .same_origin_guard import expected_browser_origins
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

ANDROID_ENROLLMENT_REDEEM_PATH = CONNECTOR_ENROLLMENT_REDEEM_PATH
ANDROID_ENROLLMENT_DISCONNECT_PATH = "/api/claw/connector/android-enrollment/disconnect"
_PHONE_REDEEM_FIELDS = frozenset({"challenge_id", "device_id", "proof_ref"})
_PHONE_DISCONNECT_FIELDS = frozenset({"device_id", "confirmed"})
_DISCONNECT_FORBIDDEN_CODES = frozenset({
    "enrollment_consent_required",
    "enrollment_consent_withdrawn",
    "connector_enrollment_explicit_consent_required",
})
_DEPENDENCY_UNAVAILABLE = "enrollment_server_dependency_unavailable"


def _phone_completion(request: Request) -> CanonicalPhoneEnrollmentCompletion | None:
    state = getattr(request.scope.get("app"), "state", None)
    port = getattr(state, "connector_phone_enrollment", None)
    return port if type(port) is CanonicalPhoneEnrollmentCompletion else None


def _safe_code(exc: BaseException, fallback: str) -> str:
    code = getattr(exc, "code", "")
    if isinstance(code, str) and _SAFE_VALUE.fullmatch(code) is not None:
        return code
    return fallback


async def android_enrollment_redeem(request: Request) -> JSONResponse:
    """Device: the phone's one-time possession proof over the Chat origin.

    No session cookie and no owner/account/workspace/binding field is read or
    trusted; the canonical host resolves all of it from the Broker challenge
    binding and the Identity consent the challenge was issued under.
    """
    port = _phone_completion(request)
    if port is None:
        return _redeem_error(503, _DEPENDENCY_UNAVAILABLE)
    fields = await _payload(request, _PHONE_REDEEM_FIELDS)
    if fields is None or _SAFE_PROOF.fullmatch(fields["proof_ref"]) is None:
        return _redeem_error(400, "connector_enrollment_invalid_request")
    try:
        receipt, credential = await port.redeem(
            challenge_id=fields["challenge_id"],
            device_id=fields["device_id"],
            proof_ref=fields["proof_ref"],
        )
    except ControlPlaneContractError as exc:
        status = 503 if exc.code in {
            _DEPENDENCY_UNAVAILABLE, "enrollment_credential_handoff_failed",
        } else 403
        return _redeem_error(status, _safe_code(exc, _DEPENDENCY_UNAVAILABLE))
    except IdentityBridgeError as exc:
        status = exc.status_code if exc.status_code in (400, 401, 403, 404, 409, 429, 503) else 503
        return _redeem_error(status, _safe_code(exc, _DEPENDENCY_UNAVAILABLE))
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="android_device_phone_enrollment_routes",
            stage="android_enrollment_redeem", exc=exc)
        return _redeem_error(503, _DEPENDENCY_UNAVAILABLE)
    public = public_redeem_receipt(receipt, expected_device_id=fields["device_id"])
    if public is None:
        return _redeem_error(503, _DEPENDENCY_UNAVAILABLE)
    # The credential rides this one no-store response only; the receipt above
    # stays secret-free and no log line ever carries either value.
    return JSONResponse(
        {
            "ok": True,
            "enrollment": public,
            "device_credential_b64": base64.b64encode(credential).decode("ascii"),
        },
        status_code=200,
        headers=_NO_STORE,
    )


async def android_enrollment_disconnect(request: Request) -> JSONResponse:
    """Owner app session: disconnect THIS phone's binding, credential and consent."""
    from .auth_routes import auth_ready, current_user_id
    from .b54_canonical_session import resolve_current_b54_canonical_session
    from .auth_validation_cache import drop_cached_owner_scope_of
    from .pc_scope_cache import invalidate_owner_scope

    if not auth_ready(request) or not current_user_id(request):
        return _error(401, "canonical_session_required")
    port = _phone_completion(request)
    if port is None:
        return _error(503, _DEPENDENCY_UNAVAILABLE)
    # The central same-origin guard already binds cookie-authenticated POSTs to
    # the reviewed origin; this route repeats the exact check so it fails
    # closed in any composition without that middleware.
    state = getattr(request.scope.get("app"), "state", None)
    origins = expected_browser_origins(getattr(state, "settings", None))
    origin = request.headers.get("origin")
    if not origins or origin is None or origin.strip() not in origins:
        return _error(403, "origin_rejected")
    try:
        bridged = await resolve_current_b54_canonical_session(request)
        moment = datetime.now(timezone.utc)
        uid = current_user_id(request)
        session = getattr(bridged, "auth_session", None)
        if (
            bridged is None
            or getattr(bridged, "product_user_id", None) != uid
            or not isinstance(session, AuthSessionSnapshot)
            or session.product_id != "b54-padiem-claw"
            or not session.is_active(now=moment)
            or not session.tenant_id
        ):
            return _error(401, "canonical_session_required")
        wire = await _consent_payload(request, _PHONE_DISCONNECT_FIELDS)
        if wire is None:
            return _error(400, "connector_enrollment_invalid_request")
        result = await port.disconnect(
            session_id=session.session_id, device_id=wire["device_id"],
        )
    except (ControlPlaneContractError, IdentityBridgeError) as exc:
        code = _safe_code(exc, _DEPENDENCY_UNAVAILABLE)
        status = 403 if code in _DISCONNECT_FORBIDDEN_CODES else 503
        return _error(status, code)
    except Exception as exc:
        log_swallowed_failure(
            _LOG, event="android_device_phone_enrollment_routes", stage="enrollment_disconnect", exc=exc)
        return _error(503, _DEPENDENCY_UNAVAILABLE)
    # The consent withdrawal is the same kind of connector change as the
    # existing revoke route: this account's cached connector scope is dropped.
    invalidate_owner_scope(current_user_id(request))
    drop_cached_owner_scope_of(request, current_user_id(request))
    return _json({"ok": True, "disconnected": {
        "device_id": result["device_id"],
        "binding_revoked": result["binding_revoked"] is True,
        "consent_withdrawn": True,
    }}, 200)
