"""#9758: the phone (Android) server-side disconnect from the app session.

``POST /api/claw/connector/android-enrollment/disconnect`` is the app's own
signed owner session (the same-origin guarded cookie + exact Origin). It
revokes THIS device's canonical Broker binding (the credential) and withdraws
the enrollment consent, so the phone cannot open a work session afterwards and
can be enrolled again with a fresh consent and challenge. Another owner's
device can never be reached.

Runs the real route handlers and the real canonical Identity consent RPC +
Broker pairing/directory runtime on in-memory SQLite.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from typing import Any

import pytest

from _phone_enrollment_harness import (
    ANDROID_CONSENT_VERSION,
    DEVICE,
    OWNER_A,
    OWNER_B,
    PhoneHarness,
    app_for,
    encode,
    install_owner_session,
    json_body,
    request_for,
)

ORIGIN = "https://chat.padiem.net"
CHALLENGE_PATH = "/api/claw/connector/android-enrollment/challenge"
REDEEM_PATH = "/api/claw/connector/enrollments/redeem"
DISCONNECT_PATH = "/api/claw/connector/android-enrollment/disconnect"


def _disconnect_route():
    import app.android_device_phone_enrollment_routes as routes

    return routes


def _state_with_settings(harness: PhoneHarness) -> Any:
    state = harness.app_state()
    state.settings = type("_Settings", (), {"public_base_url": ORIGIN, "public_base_urls": ()})()
    return state


def _disconnect(
    harness: PhoneHarness, body: dict[str, Any], *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    request = request_for(
        DISCONNECT_PATH, encode(body), app=app_for(_state_with_settings(harness)),
        headers={"Origin": ORIGIN, **(headers or {})},
    )
    response = asyncio.run(_disconnect_route().android_enrollment_disconnect(request))
    return response.status_code, json_body(response)


def _enroll(harness: PhoneHarness, monkeypatch: Any, *, owner: dict[str, str] = OWNER_A) -> dict[str, Any]:
    """Run the real challenge then redeem routes; return receipt + credential."""
    import app.android_device_enrollment_routes as challenge_routes

    install_owner_session(monkeypatch, harness, owner)
    issued_response = asyncio.run(challenge_routes.android_enrollment_challenge(request_for(
        CHALLENGE_PATH,
        encode({
            "device_id": DEVICE, "confirmed": True,
            "confirmation_version": ANDROID_CONSENT_VERSION,
        }),
        app=app_for(harness.app_state()),
    )))
    assert issued_response.status_code == 200, issued_response.body
    issued = json_body(issued_response)
    from padiem_control_plane.local_agent_broker_pairing import pairing_proof_ref

    proof = pairing_proof_ref(
        challenge_id=issued["challenge_id"], device_id=DEVICE,
        pairing_code=issued["pairing_code"],
    )
    redeemed = asyncio.run(_disconnect_route().android_enrollment_redeem(request_for(
        REDEEM_PATH,
        encode({"challenge_id": issued["challenge_id"], "device_id": DEVICE, "proof_ref": proof}),
        app=app_for(harness.app_state()),
    )))
    assert redeemed.status_code == 200, redeemed.body
    body = json_body(redeemed)
    return {
        "binding_ref": body["enrollment"]["binding_ref"],
        "consent_id": body["enrollment"]["consent_id"],
        "credential": base64.b64decode(body["device_credential_b64"], validate=True),
    }


def _work_session(harness: PhoneHarness, binding_ref: str, credential: bytes) -> dict[str, Any]:
    return asyncio.run(harness.broker_rpc.open_session({
        "session_id": "session.device.work.1",
        "binding_ref": binding_ref,
        "credential_b64": base64.b64encode(credential).decode("ascii"),
        "account_ref": OWNER_A["account"],
        "workspace_ref": OWNER_A["workspace"],
        "now": datetime.now(timezone.utc).isoformat(),
    }))


def test_disconnect_revokes_the_credential_and_withdraws_consent(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    enrolled = _enroll(harness, monkeypatch)
    assert _work_session(harness, enrolled["binding_ref"], enrolled["credential"]).get("ok") is True
    install_owner_session(monkeypatch, harness, OWNER_A)

    status, body = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})

    assert status == 200
    assert body == {
        "ok": True,
        "disconnected": {
            "device_id": DEVICE, "binding_revoked": True, "consent_withdrawn": True,
        },
    }
    # The credential no longer opens work: the canonical Broker refuses it.
    refused = _work_session(harness, enrolled["binding_ref"], enrolled["credential"])
    assert refused.get("ok") is False
    assert refused["error"]["code"] == "device_binding_revoked"
    # Consent is withdrawn in the canonical Identity DO.
    stored = harness.records.current_consent(
        consent_id=enrolled["consent_id"], now=datetime.now(timezone.utc),
    )
    assert stored is not None and stored.withdrawn_at is not None
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == []


def test_another_owner_cannot_disconnect_this_device(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    enrolled = _enroll(harness, monkeypatch)
    install_owner_session(monkeypatch, harness, OWNER_B)

    status, body = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})

    assert status == 403
    assert body["error"]["code"] == "enrollment_consent_required"
    # Owner A's device is untouched: binding active and credential still works.
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == [enrolled["binding_ref"]]
    assert _work_session(harness, enrolled["binding_ref"], enrolled["credential"]).get("ok") is True


@pytest.mark.parametrize("origin", [None, "https://evil.example", "http://chat.padiem.net"])
def test_a_missing_or_foreign_origin_is_refused(monkeypatch: Any, origin: str | None) -> None:
    harness = PhoneHarness()
    _enroll(harness, monkeypatch)
    install_owner_session(monkeypatch, harness, OWNER_A)
    request = request_for(
        DISCONNECT_PATH, encode({"device_id": DEVICE, "confirmed": True}),
        app=app_for(_state_with_settings(harness)),
        headers={} if origin is None else {"Origin": origin},
    )

    response = asyncio.run(_disconnect_route().android_enrollment_disconnect(request))

    assert response.status_code == 403
    assert json_body(response)["error"]["code"] == "origin_rejected"
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) != []


def test_disconnect_requires_the_owner_session_and_explicit_confirmation(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    _enroll(harness, monkeypatch)

    # No session at all: fail closed before any authority call.
    import app.auth_routes as auth_routes

    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: False)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: None)
    status, body = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})
    assert status == 401
    assert body["error"]["code"] == "canonical_session_required"

    install_owner_session(monkeypatch, harness, OWNER_A)
    for bad in (
        {"device_id": DEVICE},
        {"device_id": DEVICE, "confirmed": False},
        {"device_id": DEVICE, "confirmed": "true"},
        {"device_id": DEVICE, "confirmed": True, "consent_id": "consent.attack"},
    ):
        status, body = _disconnect(harness, bad)
        assert status == 400
        assert body["error"]["code"] == "connector_enrollment_invalid_request"
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) != []


def test_a_device_can_enroll_again_after_disconnect(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    first = _enroll(harness, monkeypatch)
    install_owner_session(monkeypatch, harness, OWNER_A)
    status, _ = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})
    assert status == 200

    second = _enroll(harness, monkeypatch)

    assert second["binding_ref"] != first["binding_ref"]
    assert second["consent_id"] != first["consent_id"]
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == [second["binding_ref"]]
    # The new credential opens a work session; the old one stays revoked.
    assert _work_session(harness, second["binding_ref"], second["credential"]).get("ok") is True
    old = _work_session(harness, first["binding_ref"], first["credential"])
    assert old.get("ok") is False and old["error"]["code"] == "device_binding_revoked"


def test_another_account_consent_for_the_same_device_id_cannot_reach_this_binding(
    monkeypatch: Any,
) -> None:
    """Device ids are app-chosen strings; another account's same id reaches only its own rows."""
    from app.connector_account_shadow import mode_grant_consent

    harness = PhoneHarness()
    enrolled = _enroll(harness, monkeypatch, owner=OWNER_A)
    asyncio.run(mode_grant_consent(
        harness.identity, session_id=OWNER_B["session"], device_id=DEVICE,
        confirmed=True, confirmation_version=ANDROID_CONSENT_VERSION,
    ))
    install_owner_session(monkeypatch, harness, OWNER_B)

    status, body = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})

    assert status == 200
    assert body["disconnected"] == {
        "device_id": DEVICE, "binding_revoked": False, "consent_withdrawn": True,
    }
    # Owner A's binding and credential are untouched.
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == [enrolled["binding_ref"]]
    assert _work_session(harness, enrolled["binding_ref"], enrolled["credential"]).get("ok") is True


def test_disconnect_without_a_bound_device_still_withdraws_consent(monkeypatch: Any) -> None:
    """Consent granted and challenge issued, but never redeemed: consent clears."""
    harness = PhoneHarness()
    install_owner_session(monkeypatch, harness, OWNER_A)
    import app.android_device_enrollment_routes as challenge_routes

    issued = asyncio.run(challenge_routes.android_enrollment_challenge(request_for(
        CHALLENGE_PATH,
        encode({
            "device_id": DEVICE, "confirmed": True,
            "confirmation_version": ANDROID_CONSENT_VERSION,
        }),
        app=app_for(harness.app_state()),
    )))
    assert issued.status_code == 200

    status, body = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})

    assert status == 200
    assert body["disconnected"]["binding_revoked"] is False
    assert body["disconnected"]["consent_withdrawn"] is True
    # A repeat disconnect has no current consent left to act on and is refused.
    again_status, again = _disconnect(harness, {"device_id": DEVICE, "confirmed": True})
    assert again_status == 403
    assert again["error"]["code"] == "enrollment_consent_required"
    # The owner can enroll again with a fresh consent.
    enrolled = _enroll(harness, monkeypatch)
    assert _work_session(harness, enrolled["binding_ref"], enrolled["credential"]).get("ok") is True
