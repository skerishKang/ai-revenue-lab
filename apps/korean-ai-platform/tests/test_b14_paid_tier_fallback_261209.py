"""Paid grades walk their own roster when their primary is selected.

The B14 router used to attach the owner-pinned recovery roster only to the
exact Free pair (free tier + free primary). The paid grades already declare
a primary and an ordered tail in the same tier tables, so the gate now
opens for every grade whose roster exists, under the same exact-pair rule:

* the requested model is that grade's own primary -> the roster tail (the
  primary at the head of a paid roster is the selected candidate already,
  never a repeat of itself) becomes the eligible fallback, in order;
* the requested model is anything else -> a manual selection, tried alone;
* no roster -> no fallback, exactly as before.

Every walk drives a candidate list the router resolves up front, so each
case terminates at the end of that list. No provider is contacted: the
platform adapter is patched directly, and every identity, binding name and
roster below is read from the effective tier tables (the shipped example
registry in this suite) instead of being written here.
"""
from __future__ import annotations

import pytest

from app.pilot import router_core
from app.pilot.errors import UpstreamTimeout
from app.pilot.tier_fallback import effective_tier_fallback, effective_tier_primaries
from app.pilot.upstream_answer_contract import UpstreamEmptyAnswer

from _pilot_lane_paths import chat_surface
from _registry_values import provider_of

#: The gateway's own chat surface, selected from the mounted router.
CHAT_PATH = chat_surface()

PAID_GRADES = ("plus", "pro", "max")
GRADE_PRIMARIES = effective_tier_primaries()
ROSTERS = effective_tier_fallback()
#: One paid grade drives the gateway cases; the router cases cover all three.
WALK_GRADE = "plus"
WALK_PRIMARY = GRADE_PRIMARIES[WALK_GRADE]
WALK_ROSTER = tuple(ROSTERS[WALK_GRADE])
WALK_FIRST_FALLBACK = next(m for m in WALK_ROSTER if m != WALK_PRIMARY)


def _ready(monkeypatch):
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "present", "platform_secret", cm.platform_provider_id),
    )
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)


def _present_credentials(monkeypatch, model_ids) -> None:
    """Make a synthetic platform credential present for each Provider."""
    from app.pilot import platform_secrets as ps

    for provider_id in {provider_of(m) for m in model_ids}:
        spec = ps.get_platform_provider(provider_id)
        binding = getattr(spec, "credential_binding_name", "")
        if binding:
            monkeypatch.setenv(binding, "synthetic-credential-not-a-secret")


def _ok_payload(upstream_model):
    return {
        "id": "cmpl-paid-tier-fallback",
        "object": "chat.completion",
        "model": upstream_model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": "OK"},
            "finish_reason": "stop",
        }],
        "usage": {"prompt_tokens": 5, "completion_tokens": 10, "total_tokens": 15},
        "_live": True,
        "_requested_upstream_model": upstream_model,
        "_actual_response_model": upstream_model,
    }


@pytest.mark.parametrize("grade", PAID_GRADES)
def test_paid_primary_carries_its_roster_tail(monkeypatch, grade):
    """Exact pair: the grade's own primary is selected, so its tail follows."""
    _ready(monkeypatch)
    primary = GRADE_PRIMARIES[grade]
    decision = router_core.resolve_route(primary, {"product_tier": grade})
    assert decision.selected_model == primary
    assert decision.fallback_allowed is True
    assert [item["model_id"] for item in decision.eligible_fallback] == [
        m for m in ROSTERS[grade] if m != primary
    ]
    assert primary not in [item["model_id"] for item in decision.eligible_fallback]
    assert f"owner_selected_tier_fallback:{grade}" in decision.reason_codes


def test_paid_manual_non_primary_has_no_fallback(monkeypatch):
    """A paid customer who picks another model gets that model alone."""
    _ready(monkeypatch)
    decision = router_core.resolve_route(
        WALK_FIRST_FALLBACK, {"product_tier": WALK_GRADE},
    )
    assert decision.selected_model == WALK_FIRST_FALLBACK
    assert decision.fallback_allowed is False
    assert decision.eligible_fallback == []


def test_paid_primary_with_no_roster_at_all_has_no_fallback(monkeypatch):
    """An empty tier table answers no candidates, never a repository value."""
    from app.pilot import tier_fallback

    monkeypatch.setattr(tier_fallback, "effective_tier_primaries", lambda: {})
    monkeypatch.setattr(tier_fallback, "effective_tier_fallback", lambda: {})
    _ready(monkeypatch)
    decision = router_core.resolve_route(WALK_PRIMARY, {"product_tier": WALK_GRADE})
    assert decision.fallback_allowed is False
    assert decision.eligible_fallback == []


def test_paid_primary_with_a_tail_less_roster_has_no_fallback(monkeypatch):
    """A roster holding only the primary itself leaves nothing to advance to."""
    from app.pilot import tier_fallback

    monkeypatch.setattr(
        tier_fallback, "effective_tier_primaries",
        lambda: {WALK_GRADE: WALK_PRIMARY},
    )
    monkeypatch.setattr(
        tier_fallback, "effective_tier_fallback",
        lambda: {WALK_GRADE: (WALK_PRIMARY,)},
    )
    _ready(monkeypatch)
    decision = router_core.resolve_route(WALK_PRIMARY, {"product_tier": WALK_GRADE})
    assert decision.fallback_allowed is False
    assert decision.eligible_fallback == []


@pytest.mark.parametrize(
    "mode,error_code",
    [("timeout", "upstream_timeout"), ("empty", "upstream_empty_answer")],
)
def test_paid_primary_failure_advances_and_the_ledger_records_it(
    monkeypatch, tmp_path, mode, error_code,
):
    """Primary fails recoverably; the next roster candidate answers.

    The finished call lands in a real ledger file bound to this app, so the
    attempt count and fallback flag are read back from storage, not only
    from the response envelope.
    """
    import sqlite3

    from starlette.testclient import TestClient

    from app.local_runtime import create_local_app
    from app.pilot import platform as plat
    from app.pilot.b14_runtime_config import runtime_config

    ledger_path = tmp_path / "b14-call-ledger.db"
    monkeypatch.setenv("B14_CALL_LEDGER_PATH", str(ledger_path))
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    _present_credentials(monkeypatch, (WALK_PRIMARY, *WALK_ROSTER))
    _ready(monkeypatch)

    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id,
                   messages, temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            if mode == "timeout":
                raise UpstreamTimeout()
            raise UpstreamEmptyAnswer("stop")
        return _ok_payload(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    with TestClient(create_local_app()) as client:
        response = client.post(
            CHAT_PATH,
            json={
                "model": WALK_PRIMARY,
                "messages": [{"role": "user", "content": "hi"}],
                "business14": {"product_tier": WALK_GRADE},
            },
        )

    assert response.status_code == 200, response.text
    assert calls == [WALK_PRIMARY, WALK_FIRST_FALLBACK]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2
    assert business["selected_model"] == WALK_FIRST_FALLBACK
    assert business["attempt_evidence"][0]["error_code"] == error_code
    assert business["attempt_evidence"][1]["outcome"] == "success"

    connection = sqlite3.connect(str(ledger_path))
    try:
        rows = connection.execute(
            "SELECT membership_tier, attempt_count, fallback_used, outcome"
            " FROM b14_model_call"
        ).fetchall()
        attempts = [
            row[0] for row in connection.execute(
                "SELECT model_id FROM b14_model_call_attempt"
                " ORDER BY attempt_index"
            )
        ]
    finally:
        connection.close()
    assert rows == [(WALK_GRADE, 2, 1, "success")]
    assert attempts == [WALK_PRIMARY, WALK_FIRST_FALLBACK]


def test_paid_primary_advances_under_worker_scoped_secrets(
    monkeypatch, tmp_path,
):
    """Worker-scope secrets: only route-loaded bindings count as present.

    Outside a Worker request the credential check falls back to the process
    environment, which masks a loading gap. Inside one, an unresolved
    binding handle reads empty until ensure_route_secrets loads it — so a
    paid roster whose bindings were never loaded must not silently shrink
    to the primary alone.
    """
    from starlette.testclient import TestClient

    from app.local_runtime import LocalEnv, create_local_app
    from app.pilot import platform as plat
    from app.pilot import platform_secrets as ps
    from app.pilot.b14_runtime_config import runtime_config
    from app.pilot.worker_env import (
        bind_request_env, collect_request_bindings, reset_request_env,
    )

    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    # Only the selected model's credential status is stubbed; the roster
    # secret-presence filter stays real, as it runs in production.
    monkeypatch.setattr(
        router_core, "_credential_status_for",
        lambda cm: (True, "present", "platform_secret", cm.platform_provider_id),
    )
    bindings = sorted({
        spec.credential_binding_name
        for spec in (
            ps.get_platform_provider(provider_of(m))
            for m in (WALK_PRIMARY, *WALK_ROSTER)
        )
        if spec is not None and spec.credential_binding_name
    })
    assert bindings
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    for binding in bindings:
        path = secret_dir / binding
        path.write_text("synthetic-credential-not-a-secret", encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
        monkeypatch.delenv(binding, raising=False)
    monkeypatch.setenv("B14_SECRET_DIR", str(secret_dir))

    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id,
                   messages, temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        if len(calls) == 1:
            raise UpstreamEmptyAnswer("stop")
        return _ok_payload(upstream_model)

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    handles = collect_request_bindings(LocalEnv(tuple(bindings), None), tuple(bindings))
    token = bind_request_env(handles, host_files=True)
    try:
        with TestClient(create_local_app()) as client:
            response = client.post(
                CHAT_PATH,
                json={
                    "model": WALK_PRIMARY,
                    "messages": [{"role": "user", "content": "hi"}],
                    "business14": {"product_tier": WALK_GRADE},
                },
            )
    finally:
        reset_request_env(token)

    assert response.status_code == 200, response.text
    assert calls == [WALK_PRIMARY, WALK_FIRST_FALLBACK]
    business = response.json()["business14"]
    assert business["fallback_used"] is True
    assert business["attempt_count"] == 2


def test_paid_manual_non_primary_stays_a_single_attempt(client, monkeypatch):
    """The same recoverable failure on a manual model advances nowhere."""
    from app.pilot import platform as plat
    from app.pilot.b14_runtime_config import runtime_config

    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    _present_credentials(monkeypatch, (WALK_FIRST_FALLBACK,))
    _ready(monkeypatch)

    calls: list[str] = []

    async def fake(*, model_id, upstream_model, provider, platform_provider_id,
                   messages, temperature=0.2, max_tokens=300, transport=None):
        calls.append(model_id)
        raise UpstreamEmptyAnswer("stop")

    monkeypatch.setattr(plat, "call_platform_chat_completions", fake)
    response = client.post(
        CHAT_PATH,
        json={
            "model": WALK_FIRST_FALLBACK,
            "messages": [{"role": "user", "content": "hi"}],
            "business14": {"product_tier": WALK_GRADE},
        },
    )

    assert response.status_code == 502
    assert calls == [WALK_FIRST_FALLBACK]
    error = response.json()["error"]
    assert error["code"] == "upstream_empty_answer"
    assert error["attempt_count"] == 1
    assert error["fallback_used"] is False
