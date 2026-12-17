"""The verified administrator grade reaches B14 as ``admin`` and uses the admin roster.

The administrator grade is a server-verified Chat grade, never a browser
value. B14 accepts ``business14.product_tier="admin"`` only from a caller that
carries the existing service proof, routes it on the registry's ``admin`` tier
(the same document every product grade reads) and keeps the administrator
outside the member grade limits. Every other caller and grade is unchanged.
"""
from __future__ import annotations

import pytest

from app.pilot import platform as plat
from app.pilot import router_core
from app.pilot.call_ledger import declared_membership_tier
from app.pilot.conversation_policy import input_char_ceiling
from app.pilot.errors import UpstreamRateLimited
from app.pilot.tier_fallback import (
    effective_tier_default,
    effective_tier_fallback,
    effective_tier_primaries,
    tier_primary_for_grade,
)

from app.pilot.b14_runtime_config import runtime_config

from _pilot_lane_paths import chat_surface
from _registry_values import model_ids, provider_of, provider_row

from padiem_ai_core.conversation_bounds import input_length
from padiem_ai_core.tier_limits import MEMBER_LIMITS

CHAT_PATH = chat_surface()

ADMIN_PRIMARY = tier_primary_for_grade("admin")
ADMIN_ROSTER = tuple(effective_tier_fallback()["admin"])[1:]
FREE_PRIMARY = effective_tier_default()
FREE_ROSTER = tuple(effective_tier_fallback()["free"])
OTHER_MODEL = next(
    model for model in sorted(model_ids())
    if model != ADMIN_PRIMARY and model != FREE_PRIMARY
)


def _ready(monkeypatch) -> None:
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    binding = provider_row(provider_of(ADMIN_PRIMARY))["credential_binding_name"]
    monkeypatch.setenv(binding, "synthetic-admin-tier-not-a-secret-0000")
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "present", "platform_secret", cm.platform_provider_id),
    )
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)


def _ok(upstream_model: str) -> dict:
    return {
        "id": "cmpl-admin-tier",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "OK"},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


def _payload(model: str, tier: str) -> dict:
    return {
        "model": model,
        "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": tier},
    }


def _record_platform(monkeypatch, *, fail_first: bool):
    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id, messages,
                   temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if fail_first and len(calls) == 1:
            raise UpstreamRateLimited()
        return _ok(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    return calls


def test_the_admin_grade_primary_and_roster_come_from_the_registry():
    """(가) The admin tier is read from the same document the product grades use."""
    assert ADMIN_PRIMARY and ADMIN_ROSTER
    assert tier_primary_for_grade("admin") == tuple(effective_tier_fallback()["admin"])[0]
    # The public projection keeps naming only the four product grades.
    assert set(effective_tier_primaries()) == {"free", "plus", "pro", "max"}


def test_verified_admin_tier_advances_on_the_admin_roster(client, monkeypatch):
    """(가) A proven caller naming the admin grade walks the admin roster in order."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=True)
    response = client.post(CHAT_PATH, json=_payload(ADMIN_PRIMARY, "admin"))
    assert response.status_code == 200, response.text
    assert calls == [ADMIN_PRIMARY, ADMIN_ROSTER[0]]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2
    assert business["selected_model"] == ADMIN_ROSTER[0]
    assert business["attempt_evidence"][0]["model_id"] == ADMIN_PRIMARY
    assert business["attempt_evidence"][0]["outcome"] == "error"
    assert business["attempt_evidence"][1]["outcome"] == "success"


def test_admin_tier_accepts_omitted_model_and_uses_admin_roster(client, monkeypatch):
    """An omitted model resolves the admin primary and walks the admin roster."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=True)
    response = client.post(CHAT_PATH, json={
        "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": "admin"},
    })
    assert response.status_code == 200, response.text
    assert calls == [ADMIN_PRIMARY, ADMIN_ROSTER[0]]
    assert response.json()["business14"]["selected_model"] == ADMIN_ROSTER[0]


@pytest.mark.no_b14_service_proof
def test_omitted_admin_tier_without_service_proof_is_refused(client, monkeypatch):
    """An unproven omitted-model admin request never reaches a provider."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=False)
    response = client.post(CHAT_PATH, json={
        "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": "admin"},
    })
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "b14_service_proof_required"
    assert calls == []


def test_admin_grade_does_not_lend_its_roster_to_another_model(client, monkeypatch):
    """(나) Naming the admin grade does not widen a different model's route."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=True)
    response = client.post(CHAT_PATH, json=_payload(OTHER_MODEL, "admin"))
    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert error["code"] == "upstream_rate_limited"
    assert error["attempt_count"] == 1
    assert error["reason_codes"] == ["manual_selection"]
    assert calls == [OTHER_MODEL]


@pytest.mark.no_b14_service_proof
def test_admin_tier_without_service_proof_is_refused(client, monkeypatch):
    """(다) An unproven caller naming the admin grade never reaches a provider."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=False)
    response = client.post(CHAT_PATH, json=_payload(ADMIN_PRIMARY, "admin"))
    assert response.status_code == 401, response.text
    assert response.json()["error"]["code"] == "b14_service_proof_required"
    assert calls == []


def test_product_grades_keep_their_existing_rosters(client, monkeypatch):
    """(라) The free grade and an unknown tier behave as before."""
    _ready(monkeypatch)
    calls = _record_platform(monkeypatch, fail_first=True)
    response = client.post(CHAT_PATH, json=_payload(FREE_PRIMARY, "free"))
    assert response.status_code == 200, response.text
    assert calls == [FREE_PRIMARY, FREE_ROSTER[0]]

    rejected = client.post(CHAT_PATH, json=_payload(ADMIN_PRIMARY, "gold"))
    assert rejected.status_code == 422
    assert rejected.json()["error"]["code"] == "invalid_body"


def test_admin_grade_is_recorded_and_has_no_member_input_ceiling():
    """(마) The admin grade is recorded as admin and skips the member limits."""
    assert declared_membership_tier({}, {"product_tier": "admin"}) == "admin"
    assert declared_membership_tier({}, {"product_tier": "gold"}) is None
    assert input_char_ceiling(100_000, "admin") is None
    assert input_char_ceiling(100_000, "free") == min(
        MEMBER_LIMITS.ui_chat_message_chars, 100_000
    )
    assert input_length({}, 10_000_000, administrator=True) is None


def test_admin_primary_fails_closed_without_a_usable_registry(monkeypatch):
    """A missing administrator tier answers no addressable primary."""
    from app.pilot import tier_fallback

    monkeypatch.setattr(tier_fallback, "_private_registry", lambda: None)
    assert tier_primary_for_grade("admin") == ""
    assert provider_row(provider_of(ADMIN_ROSTER[0])) is not None
