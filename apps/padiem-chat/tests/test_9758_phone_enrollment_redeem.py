"""#9758: the phone (Android) connector enrollment HTTP redeem.

The phone redeems on the Chat HTTPS origin over the SAME canonical enrollment
host the PC path uses. These tests run the real route handlers against the real
canonical Identity consent RPC + Broker pairing/directory runtime on in-memory
SQLite (see ``_phone_enrollment_harness``): one-time challenge, same
owner/account/workspace/device, expiry, and the one-time device credential.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
from datetime import datetime, timezone
from typing import Any

import pytest

from _phone_enrollment_harness import (
    ANDROID_CONSENT_VERSION,
    DEVICE,
    OTHER_DEVICE,
    OWNER_A,
    OWNER_B,
    PhoneHarness,
    app_for,
    encode,
    install_owner_session,
    json_body,
    request_for,
)

CHALLENGE_PATH = "/api/claw/connector/android-enrollment/challenge"
REDEEM_PATH = "/api/claw/connector/enrollments/redeem"


def _challenge_route():
    import app.android_device_enrollment_routes as routes

    return routes


def _redeem_route():
    import app.android_device_phone_enrollment_routes as routes

    return routes


def _issue_challenge(
    harness: PhoneHarness, monkeypatch: Any, *, owner: dict[str, str] = OWNER_A,
    device_id: str = DEVICE,
) -> dict[str, Any]:
    install_owner_session(monkeypatch, harness, owner)
    app = app_for(harness.app_state())
    response = asyncio.run(_challenge_route().android_enrollment_challenge(request_for(
        CHALLENGE_PATH,
        encode({
            "device_id": device_id,
            "confirmed": True,
            "confirmation_version": ANDROID_CONSENT_VERSION,
        }),
        app=app,
    )))
    assert response.status_code == 200, response.body
    return json_body(response)


def _redeem(
    harness: PhoneHarness, body: dict[str, Any], *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    request = request_for(REDEEM_PATH, encode(body), app=app_for(harness.app_state()), headers=headers)
    response = asyncio.run(_redeem_route().android_enrollment_redeem(request))
    return (
        response.status_code,
        json_body(response),
        {key.lower(): value for key, value in response.headers.items()},
    )


def _proof(issued: dict[str, Any], *, device_id: str = DEVICE) -> str:
    from padiem_control_plane.local_agent_broker_pairing import pairing_proof_ref

    return pairing_proof_ref(
        challenge_id=issued["challenge_id"], device_id=device_id,
        pairing_code=issued["pairing_code"],
    )


def _open_work_session(harness: PhoneHarness, binding_ref: str, credential: bytes) -> dict[str, Any]:
    return asyncio.run(harness.broker_rpc.open_session({
        "session_id": "session.device.work.1",
        "binding_ref": binding_ref,
        "credential_b64": base64.b64encode(credential).decode("ascii"),
        "account_ref": OWNER_A["account"],
        "workspace_ref": OWNER_A["workspace"],
        "now": datetime.now(timezone.utc).isoformat(),
    }))


def test_the_phone_redeems_without_a_session_and_receives_its_credential_once(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    status, body, headers = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": _proof(issued),
    })

    assert status == 200
    assert headers["cache-control"] == "no-store, max-age=0"
    assert body["ok"] is True
    enrollment = body["enrollment"]
    assert set(enrollment) == {
        "binding_ref", "device_id", "account_ref", "workspace_ref", "consent_id",
        "credential_generation", "credential_expires_at",
        "credential_installed_by_canonical_handoff", "raw_device_credential",
        "lifecycle", "dispatch_authorized", "grants_read", "grants_write",
    }
    assert enrollment["device_id"] == DEVICE
    assert enrollment["account_ref"] == OWNER_A["account"]
    assert enrollment["workspace_ref"] == OWNER_A["workspace"]
    assert enrollment["credential_installed_by_canonical_handoff"] is True
    assert enrollment["raw_device_credential"] is False
    assert enrollment["lifecycle"] == "paired_offline"
    assert enrollment["dispatch_authorized"] is False
    assert enrollment["grants_read"] is False and enrollment["grants_write"] is False
    credential = base64.b64decode(body["device_credential_b64"], validate=True)
    assert len(credential) >= 16
    assert body["device_credential_b64"] not in json.dumps(enrollment)

    # The canonical Broker accepts THIS device credential for a work session.
    opened = _open_work_session(harness, enrollment["binding_ref"], credential)
    assert opened.get("ok") is True, opened
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == [enrollment["binding_ref"]]


def test_a_reused_challenge_cannot_redeem_a_second_credential(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    body = {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": _proof(issued),
    }
    first_status, first, _ = _redeem(harness, body)
    assert first_status == 200

    second_status, second, _ = _redeem(harness, body)

    assert second_status == 409
    assert second["ok"] is False
    assert second["error"]["code"] in {
        "pairing_challenge_already_redeemed", "enrollment_duplicate_redeem_denied",
    }
    assert "device_credential_b64" not in second
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == [first["enrollment"]["binding_ref"]]


def test_a_challenge_cannot_redeem_for_another_device(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    status, body, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": OTHER_DEVICE,
        "proof_ref": _proof(issued, device_id=OTHER_DEVICE),
    })

    assert status == 403
    assert body["error"]["code"] == "enrollment_device_swap_denied"
    assert "device_credential_b64" not in body
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == []


def test_another_account_cannot_take_over_the_challenge_consent(monkeypatch: Any) -> None:
    """Owner B's consent for the same device id never authorizes owner A's challenge."""
    from app.connector_account_shadow import mode_grant_consent, mode_revoke_consent

    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    proof = _proof(issued)

    # Owner A withdraws; another owner (other account/workspace) consents for
    # the same device id. The challenge is bound to owner A's withdrawn consent.
    asyncio.run(mode_revoke_consent(
        harness.identity, session_id=OWNER_A["session"],
        consent_id=_current_consent_id(harness, OWNER_A),
        confirmed=True, confirmation_version=ANDROID_CONSENT_VERSION,
    ))
    asyncio.run(mode_grant_consent(
        harness.identity, session_id=OWNER_B["session"], device_id=DEVICE,
        confirmed=True, confirmation_version=ANDROID_CONSENT_VERSION,
    ))
    status, body, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": proof,
    })

    assert status in (403, 503)
    assert body["error"]["code"] in {
        "enrollment_consent_withdrawn", "enrollment_consent_required",
    }
    assert "device_credential_b64" not in body
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == []
    assert harness.active_binding_refs(
        account=OWNER_B["account"], workspace=OWNER_B["workspace"],
    ) == []


def _current_consent_id(harness: PhoneHarness, owner: dict[str, str]) -> str:
    consent = asyncio.run(harness.identity.resolve_connector_enrollment_consent_for_device(
        session_id=owner["session"], device_id=DEVICE,
    ))
    return consent["consent_id"]


def test_an_expired_challenge_is_refused(monkeypatch: Any) -> None:
    import canonical_broker_pairing_rpc as pairing_rpc

    class _Clock:
        instant = datetime.now(timezone.utc)

        @classmethod
        def now(cls, tz: Any = None) -> datetime:
            return cls.instant if tz is not None else cls.instant.replace(tzinfo=None)

        @classmethod
        def advance(cls, seconds: int) -> None:
            from datetime import timedelta

            cls.instant = cls.instant + timedelta(seconds=seconds)

    monkeypatch.setattr(pairing_rpc, "datetime", _Clock)
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    proof = _proof(issued)

    _Clock.advance(301)
    status, body, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": proof,
    })

    assert status == 409
    assert body["error"]["code"] == "pairing_challenge_expired"
    assert body["reason"] == "enrollment_challenge_expired"
    assert body["retryable"] is False
    assert "device_credential_b64" not in body
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == []


def test_an_unknown_challenge_reports_code_not_found_not_dependency_refused() -> None:
    harness = PhoneHarness()
    status, body, _ = _redeem(harness, {
        "challenge_id": "pairing." + "b" * 32,
        "device_id": DEVICE,
        "proof_ref": "pairing-proof:" + "a" * 64,
    })

    assert status == 409
    assert body["error"]["code"] == "pairing_challenge_not_found"
    assert body["reason"] == "enrollment_challenge_not_found"
    assert body["retryable"] is False
    assert "device_credential_b64" not in body


def test_a_wrong_pairing_proof_is_refused_before_any_binding(monkeypatch: Any) -> None:
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    status, body, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": "pairing-proof:" + "f" * 64,
    })

    assert status == 409
    assert body["error"]["code"] == "invalid_pairing_proof"
    assert "device_credential_b64" not in body
    assert harness.active_binding_refs(
        account=OWNER_A["account"], workspace=OWNER_A["workspace"],
    ) == []


@pytest.mark.parametrize("body", [
    {"challenge_id": "pairing." + "a" * 32, "device_id": DEVICE},
    {"challenge_id": "pairing." + "a" * 32, "device_id": DEVICE,
     "proof_ref": "pairing-proof:" + "a" * 64, "account_ref": "account.attack"},
    {"challenge_id": "pairing." + "a" * 32, "device_id": DEVICE,
     "proof_ref": "pairing-proof:not-hex"},
    {"challenge_id": "../escape", "device_id": DEVICE,
     "proof_ref": "pairing-proof:" + "a" * 64},
])
def test_an_out_of_contract_redeem_body_is_refused(body: dict[str, Any]) -> None:
    harness = PhoneHarness()
    status, refusal, _ = _redeem(harness, body)

    assert status == 400
    assert refusal["error"]["code"] == "connector_enrollment_invalid_request"
    assert refusal["reason"] == "enrollment_invalid_request"
    assert refusal["retryable"] is False
    assert "device_credential_b64" not in refusal


def test_the_redeem_route_fails_closed_without_the_phone_switch_port() -> None:
    route = _redeem_route()
    request = request_for(REDEEM_PATH, encode({
        "challenge_id": "pairing." + "a" * 32,
        "device_id": DEVICE,
        "proof_ref": "pairing-proof:" + "a" * 64,
    }), app=app_for(type("_State", (), {})()))
    response = asyncio.run(route.android_enrollment_redeem(request))

    assert response.status_code == 503
    assert json_body(response)["error"]["code"] == "enrollment_server_dependency_unavailable"


def test_the_one_time_credential_never_appears_in_logs_or_refusals(
    monkeypatch: Any, caplog: Any,
) -> None:
    harness = PhoneHarness()
    issued = _issue_challenge(harness, monkeypatch)
    caplog.set_level(logging.DEBUG)
    # Capture sentinel: proves this capture would have seen a log line here.
    logging.getLogger("app.phone_enrollment_test_sentinel").debug("capture-live")
    status, body, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": _proof(issued),
    })
    assert status == 200
    encoded = body["device_credential_b64"]
    raw = base64.b64decode(encoded)
    rendered_logs = "\n".join(
        f"{record.getMessage()} {record.args!r}" for record in caplog.records
    )
    assert "capture-live" in rendered_logs
    assert encoded not in rendered_logs
    assert raw.hex() not in rendered_logs
    assert raw.decode("latin-1") not in rendered_logs
    assert "device_credential_b64" not in rendered_logs

    # A refusal on the same challenge carries no credential either.
    replay_status, replay, _ = _redeem(harness, {
        "challenge_id": issued["challenge_id"],
        "device_id": DEVICE,
        "proof_ref": _proof(issued),
    })
    assert replay_status == 409
    replay_text = json.dumps(replay)
    assert encoded not in replay_text and raw.hex() not in replay_text
