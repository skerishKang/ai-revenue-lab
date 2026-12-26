"""#10261 grade model order: stored beside the overlay, validated, versioned.

Every model, provider and value here is synthetic. No provider is called, no
production registry, env or database is touched.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
import time

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import model_registry_file, router_core, tier_fallback
from app.pilot import tier_order_store as store
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from _registry_values import credential_binding_slot, process_catalog_restored

PREFIX = "/api/pilot"
ORDER = PREFIX + "/v1/admin/model-order"
EFFECTIVE = PREFIX + "/v1/admin/model-order/effective"
REVERT = PREFIX + "/v1/admin/model-order/revert"
PROOF_SECRET = "synthetic-proof-secret-for-10261-000000000000"

ALPHA = "example-a/alpha"
BETA = "example-a/beta"
GAMMA = "example-b/gamma"
DELTA = "example-b/delta"
OFF = "example-b/off"
GRADES = ("free", "plus", "pro", "max", "admin")


def _row(provider_id: str, upstream: str, capabilities: list[str]) -> dict:
    return {
        "id": f"{provider_id}/{upstream}",
        "provider_id": provider_id,
        "upstream_model": upstream,
        "display_name": upstream.upper(),
        "provider_name": provider_id.upper(),
        "capabilities": capabilities,
        "context_window": 8192,
        "input_price_usd_per_1m": 0.0,
        "output_price_usd_per_1m": 0.0,
        "source": "synthetic",
        "source_checked_at": "2026-12-01",
        "enabled": True,
    }


def _document() -> dict:
    first, second = credential_binding_slot(1), credential_binding_slot(2)
    return {
        "version": "padiem.models.private.v1",
        "comment": "Synthetic catalog for the #10261 order suite.",
        "providers": {
            "example-a": {
                "base_origin": "https://example-a.example.invalid/v1",
                "allowed_hosts": ["example-a.example.invalid"],
                "credential_binding": first,
            },
            "example-b": {
                "base_origin": "https://example-b.example.invalid/v1",
                "allowed_hosts": ["example-b.example.invalid"],
                "credential_binding": second,
            },
        },
        "models": [
            _row("example-a", "alpha", ["chat"]),
            _row("example-a", "beta", ["chat"]),
            _row("example-b", "gamma", ["chat", "image"]),
            _row("example-b", "delta", ["chat"]),
            {**_row("example-b", "off", ["chat", "image"]), "enabled": False},
        ],
        "tiers": {
            "free": {"primary": ALPHA, "fallback": [BETA], "image_order": [GAMMA]},
            "plus": {"primary": ALPHA, "fallback": [BETA, GAMMA]},
            "pro": {"primary": BETA, "fallback": [ALPHA]},
            "max": {"primary": GAMMA, "fallback": [ALPHA]},
            "admin": {"primary": DELTA, "fallback": [ALPHA]},
        },
    }


def _grade(order, disabled=(), image_order=()) -> dict:
    return {"order": list(order), "disabled": list(disabled),
            "image_order": list(image_order)}


@pytest.fixture
def registry(tmp_path, monkeypatch):
    base = tmp_path / "b14_models.json"
    base.write_text(json.dumps(_document()), encoding="utf-8")
    base.chmod(0o600)
    overlay = tmp_path / "b14_models.overrides.json"
    with process_catalog_restored():
        with monkeypatch.context() as switched:
            switched.setenv("PADIEM_MODELS_REGISTRY", str(base))
            switched.delenv("PADIEM_MODELS_REGISTRY_OVERRIDE", raising=False)
            switched.setenv("B14_REGISTRY_PATH", str(base))
            switched.setenv("B14_REGISTRY_OVERLAY_PATH", str(overlay))
            model_registry_file._PRIVATE_SNAPSHOT = None
            model_registry_file.install_models()
            store._clear_log_once()
            yield {"base": base, "overlay": overlay, "dir": tmp_path}
        model_registry_file._PRIVATE_SNAPSHOT = None
        model_registry_file.install_models()


@pytest.fixture
def client(registry, monkeypatch):
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    monkeypatch.setattr(router_core, "_credential_status_for",
                        lambda cm: (True, "key_available", "platform_secret", cm.platform_provider_id))
    monkeypatch.setattr(router_core, "_platform_secret_present", lambda cm: True)
    monkeypatch.setattr(router_core, "excluded_from_owner_customer_selection", lambda model_id: False)
    monkeypatch.setattr(router_core, "free_candidate_excluded_from_execution", lambda model_id: False)
    with TestClient(create_app()) as test_client:
        yield test_client


def _proof(raw: bytes) -> dict:
    timestamp = str(int(time.time()))
    return {
        PROOF_HEADER: compute_service_proof(PROOF_SECRET, timestamp, raw),
        PROOF_TIME_HEADER: timestamp,
    }


def get(client, path: str):
    return client.get(path, headers=_proof(b""))


def post(client, path: str, payload: dict):
    raw = json.dumps(payload).encode("utf-8")
    headers = {"content-type": "application/json", **_proof(raw)}
    return client.post(path, content=raw, headers=headers)


def _roster(grade: str) -> list[str]:
    roster = tier_fallback.effective_tier_fallback().get(grade, ())
    primary = tier_fallback.tier_primary_for_grade(grade)
    return [m for m in roster if m != primary]


def _expected_from_registry(grade: str) -> list[str]:
    tier = _document()["tiers"][grade]
    return [m for m in [tier["primary"], *tier["fallback"]] if m != tier["primary"]]


# --- 1. no stored order: identical to the registry ---------------------------

def test_without_a_stored_file_every_grade_matches_the_registry_order(client, registry):
    for grade in GRADES:
        tier = _document()["tiers"][grade]
        assert tier_fallback.tier_primary_for_grade(grade) == tier["primary"]
        assert _roster(grade) == _expected_from_registry(grade)
        decision = router_core.resolve_manual_route(tier["primary"], product_tier=grade)
        assert [row["model_id"] for row in decision.eligible_fallback] == _expected_from_registry(grade)
    assert tier_fallback.tier_image_order("free") == (GAMMA,)
    view = get(client, ORDER).json()
    assert view["status"] == "registry" and view["version"] == 0
    assert view["effective"] == view["defaults"]
    assert not store.order_path().exists()


def test_without_a_stored_file_member_selection_rosters_match_the_registry(client):
    assert tier_fallback.selectable_tier_fallback() == {
        "free": (BETA,),
        "plus": (ALPHA, BETA, GAMMA),
        "pro": (BETA, ALPHA),
        "max": (GAMMA, ALPHA),
        "admin": (DELTA, ALPHA),
    }


# --- 2-3. save, validate, all grades at once ---------------------------------

def test_save_all_grades_at_once_and_next_request_uses_it(client, registry):
    grades = {
        "free": _grade([BETA, ALPHA], image_order=[GAMMA]),
        "plus": _grade([GAMMA, ALPHA, BETA], [BETA]),
        "pro": _grade([ALPHA, BETA]),
        "max": _grade([DELTA, GAMMA], image_order=[GAMMA]),
        "admin": _grade([ALPHA, DELTA], [DELTA]),
    }
    response = post(client, ORDER, {"expected_version": 0, "grades": grades, "actor_id": "ignored"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["version"] == 1 and body["status"] == "ok"
    assert store.order_path().parent == registry["dir"]
    assert store.order_path().name == "b14_models.tier-order.json"

    # Next request on the same process sees the new order, no restart.
    assert tier_fallback.tier_primary_for_grade("free") == BETA
    decision = router_core.resolve_manual_route(BETA, product_tier="free")
    assert [row["model_id"] for row in decision.eligible_fallback] == [ALPHA]
    # A disabled candidate is left out of the enabled roster.
    assert _roster("plus") == [ALPHA]
    assert [row["model_id"] for row in router_core.resolve_manual_route(
        GAMMA, product_tier="plus").eligible_fallback] == [ALPHA]
    assert tier_fallback.effective_tier_fallback()["plus"] == (GAMMA, ALPHA)
    # The administrator grade is stored and applied like any other grade.
    assert tier_fallback.tier_primary_for_grade("admin") == ALPHA
    assert [row["model_id"] for row in router_core.resolve_manual_route(
        ALPHA, product_tier="admin").eligible_fallback] == []
    # Image order follows the stored one.
    assert tier_fallback.tier_image_order("max") == (GAMMA,)
    assert body["effective"]["plus"] == {"order": [GAMMA, ALPHA], "image_order": []}
    assert body["defaults"]["free"]["order"] == [ALPHA, BETA]


def test_partial_save_keeps_other_stored_grades_and_null_returns_to_registry(client):
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    response = post(client, ORDER, {"expected_version": 1, "grades": {"pro": _grade([ALPHA, BETA])}})
    assert response.status_code == 200
    assert tier_fallback.tier_primary_for_grade("free") == BETA
    assert tier_fallback.tier_primary_for_grade("pro") == ALPHA
    reset = post(client, ORDER, {"expected_version": 2, "grades": {"free": None}})
    assert reset.status_code == 200
    assert tier_fallback.tier_primary_for_grade("free") == ALPHA


@pytest.mark.parametrize(("bad_grade", "reason"), [
    (_grade(["example-a/unknown"]), "model_order_unknown_model"),
    (_grade([ALPHA, ALPHA]), "model_order_duplicate_model"),
    (_grade([ALPHA, BETA], [ALPHA, BETA]), "model_order_empty_grade"),
    (_grade([ALPHA], [ALPHA]), "model_order_empty_grade"),
    (_grade([ALPHA], image_order=[BETA]), "model_order_image_capability"),
    (_grade([ALPHA], [GAMMA]), "model_order_disabled_not_in_order"),
    ({"order": [ALPHA], "disabled": []}, "model_order_invalid_shape"),
])
def test_invalid_order_changes_nothing_and_says_why(client, registry, bad_grade, reason):
    before = None
    if store.order_path().exists():
        before = store.order_path().read_bytes()
    response = post(client, ORDER, {"expected_version": 0, "grades": {"free": bad_grade}})
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == reason and error["message"]
    assert not store.order_path().exists() or store.order_path().read_bytes() == before
    assert tier_fallback.tier_primary_for_grade("free") == ALPHA


# --- 4. atomic replace, corrupt file falls back to the registry --------------

def test_failed_replace_keeps_the_previous_file_and_no_half_file(client, registry, monkeypatch):
    first = post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    assert first.status_code == 200
    saved = store.order_path().read_bytes()

    def refuse(src, dst):
        raise OSError("simulated crash")

    monkeypatch.setattr(store.os, "replace", refuse)
    failed = post(client, ORDER, {"expected_version": 1, "grades": {"free": _grade([ALPHA, BETA])}})
    assert failed.status_code == 503
    assert store.order_path().read_bytes() == saved
    assert sorted(p.name for p in registry["dir"].iterdir()) == [
        "b14_models.json", "b14_models.overrides.json", "b14_models.tier-order.json",
    ] or sorted(p.name for p in registry["dir"].iterdir()) == [
        "b14_models.json", "b14_models.tier-order.json",
    ]


def test_corrupt_or_unknown_model_file_falls_back_to_registry_and_logs(client, registry, caplog):
    store.order_path().write_text("{not json", encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="app.pilot.tier_order_store"):
        assert tier_fallback.tier_primary_for_grade("free") == ALPHA
        # The same failure is recorded once, not on every request.
        assert tier_fallback.tier_primary_for_grade("free") == ALPHA
    warnings = [r for r in caplog.records if "model_order_unavailable" in r.getMessage()]
    assert len(warnings) == 1 and "model_order_unreadable" in warnings[0].getMessage()
    view = get(client, ORDER).json()
    assert view["status"] == "unreadable" and view["reason"] == "model_order_unreadable"
    assert view["effective"] == view["defaults"]

    store.clear_log_state()
    caplog.clear()
    store.order_path().write_text(json.dumps({
        "schema_version": 1, "version": 4, "updated_at": "2026-12-22T00:00:00+00:00",
        "grades": {
            "free": _grade([ALPHA, "example-a/gone"]),
            "plus": _grade([BETA, ALPHA]),
        },
        "history": [],
    }), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="app.pilot.tier_order_store"):
        assert tier_fallback.tier_primary_for_grade("free") == ALPHA
        # The other grade is unaffected and the skipped model is recorded.
        assert tier_fallback.tier_primary_for_grade("plus") == BETA
        assert any(
            "model_order_model_skipped" in r.getMessage() and "example-a/gone" in r.getMessage()
            for r in caplog.records
        )
    view = get(client, ORDER).json()
    assert view["status"] == "ok" and view["version"] == 4
    assert view["skipped"] == [
        {"grade": "free", "model_id": "example-a/gone", "reason": "model_not_registered"},
    ]
    assert view["effective"]["plus"]["order"] == [BETA, ALPHA]
    # A new save still works in that state and drops the skipped model.
    saved = post(client, ORDER, {"expected_version": 4, "grades": {"pro": _grade([ALPHA, BETA])}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["skipped"] == []
    assert "example-a/gone" not in store.order_path().read_text(encoding="utf-8")


def test_grade_with_only_retired_models_falls_back_to_registry_alone(client, registry):
    store.order_path().write_text(json.dumps({
        "schema_version": 1, "version": 2, "updated_at": "2026-12-22T00:00:00+00:00",
        "grades": {
            "free": _grade(["example-a/gone", "example-b/gone"]),
            "pro": _grade([BETA]),
        },
        "history": [],
    }), encoding="utf-8")
    assert tier_fallback.effective_tier_fallback()["free"] == (BETA,)
    assert tier_fallback.tier_primary_for_grade("free") == ALPHA
    assert tier_fallback.tier_primary_for_grade("pro") == BETA
    view = get(client, ORDER).json()
    reasons = {(item["grade"], item["reason"]) for item in view["skipped"]}
    assert ("free", "grade_has_no_registered_candidate") in reasons


def test_corrupt_file_is_recovered_only_with_the_recover_flag_and_kept_beside(client, registry):
    store.order_path().write_text("{broken", encoding="utf-8")
    refused = post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    assert refused.status_code == 503
    assert refused.json()["error"]["code"] == "model_order_unreadable"
    assert store.order_path().read_text(encoding="utf-8") == "{broken"
    recovered = post(client, ORDER, {
        "expected_version": 0, "recover": True, "grades": {"free": _grade([BETA, ALPHA])},
    })
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["version"] == 1 and recovered.json()["status"] == "ok"
    assert tier_fallback.tier_primary_for_grade("free") == BETA
    backups = sorted(p.name for p in registry["dir"].iterdir() if ".corrupt-" in p.name)
    assert len(backups) == 1 and backups[0].startswith("b14_models.tier-order.json.corrupt-")
    assert (registry["dir"] / backups[0]).read_text(encoding="utf-8") == "{broken"


def test_effective_read_has_only_the_grade_orders(client, registry):
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    response = get(client, EFFECTIVE)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True and set(body) == {"ok", "effective"}
    assert body["effective"]["free"] == {"order": [BETA, ALPHA], "image_order": []}
    assert "history" not in body and "defaults" not in body and "version" not in body


def test_one_request_reads_the_stored_order_once(client, registry, monkeypatch):
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    calls = []
    original = store.stored_table

    def counting(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "stored_table", counting)
    calls.clear()

    from app.pilot import platform
    from app.pilot.b14_runtime_config import runtime_config
    from _pilot_lane_paths import chat_surface

    monkeypatch.setattr(runtime_config, "provider_mode", "live")

    async def fake_provider(*, model_id, upstream_model, **kwargs):
        return {"id": "synthetic", "object": "chat.completion", "model": upstream_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                "_live": True, "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model}

    monkeypatch.setattr(platform, "call_platform_chat_completions", fake_provider)
    raw = json.dumps({
        "model": BETA, "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": "free"},
    }).encode("utf-8")
    response = client.post(chat_surface(), content=raw,
                           headers={"content-type": "application/json", **_proof(raw)})
    assert response.status_code == 200, response.text
    assert len(calls) == 1


def test_a_primary_resolved_before_a_change_still_gets_the_remaining_order(client, registry, monkeypatch):
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([ALPHA, BETA])}})
    assert tier_fallback.tier_primary_for_grade("free") == ALPHA
    # The order changes right after Chat read ALPHA as the grade primary.
    post(client, ORDER, {"expected_version": 1, "grades": {"free": _grade([BETA, ALPHA])}})
    decision = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert [row["model_id"] for row in decision.eligible_fallback] == [BETA]
    assert "grade_roster_continuation:free" in decision.reason_codes
    from app.pilot import platform_secrets
    import asyncio

    loaded = []

    async def record(candidates):
        loaded.extend(candidates)

    monkeypatch.setattr(platform_secrets, "_load_candidate_secrets", record)
    asyncio.run(platform_secrets.ensure_route_secrets(ALPHA, product_tier="free"))
    assert loaded == [ALPHA, BETA]


# --- 5. history and revert ---------------------------------------------------

def test_history_keeps_time_and_order_only_and_revert_saves_a_new_change(client, registry):
    post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([BETA, ALPHA]),
        "plus": _grade([BETA, ALPHA, GAMMA]),
    }, "actor_id": "account-should-not-be-stored"})
    second = post(client, ORDER, {"expected_version": 1, "grades": {
        "free": _grade([ALPHA, BETA], [ALPHA]),
    }})
    assert second.status_code == 200
    body = second.json()
    assert body["version"] == 2
    entry = body["history"][0]
    assert set(entry) == {"at", "version", "grades"}
    assert entry["version"] == 1 and entry["at"]
    assert entry["grades"]["free"] == _grade([BETA, ALPHA])
    assert entry["grades"]["plus"] == _grade([BETA, ALPHA, GAMMA])
    raw = store.order_path().read_text(encoding="utf-8")
    assert "account-should-not-be-stored" not in raw

    reverted = post(client, REVERT, {"expected_version": 2, "history_version": 1})
    assert reverted.status_code == 200, reverted.text
    after = reverted.json()
    assert after["version"] == 3
    assert tier_fallback.tier_primary_for_grade("free") == BETA
    # The revert itself is a change: the order it replaced is now history too.
    assert after["history"][-1]["version"] == 2
    assert after["history"][-1]["grades"]["free"] == _grade([ALPHA, BETA], [ALPHA])


def test_revert_to_a_history_entry_with_a_retired_model_is_refused(client, registry):
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    post(client, ORDER, {"expected_version": 1, "grades": {"free": _grade([ALPHA, BETA])}})
    path = store.order_path()
    document = json.loads(path.read_text(encoding="utf-8"))
    document["grades"]["free"] = _grade([ALPHA, BETA])
    document["history"][0]["grades"]["free"] = _grade(["example-a/retired"])
    path.write_text(json.dumps(document), encoding="utf-8")
    before = path.read_bytes()
    response = post(client, REVERT, {"expected_version": 2, "history_version": 1})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "model_order_history_unusable"
    assert path.read_bytes() == before
    assert post(client, REVERT, {"expected_version": 2, "history_version": 99}).status_code == 404


# --- 6. two writers: the later one is refused by version ---------------------

def test_stale_version_is_refused_without_changing_the_file(client, registry):
    first = post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    assert first.status_code == 200
    before = store.order_path().read_bytes()
    late = post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([ALPHA, BETA])}})
    assert late.status_code == 409
    assert late.json()["error"]["code"] == "model_order_version_conflict"
    assert store.order_path().read_bytes() == before
    assert tier_fallback.tier_primary_for_grade("free") == BETA


# --- 7. a started request finishes on the order it started with -------------

def test_a_started_request_keeps_its_resolved_order_after_a_change(client, registry):
    decision = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert [row["model_id"] for row in decision.eligible_fallback] == [BETA]
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    assert [row["model_id"] for row in decision.eligible_fallback] == [BETA]
    fresh = router_core.resolve_manual_route(BETA, product_tier="free")
    assert [row["model_id"] for row in fresh.eligible_fallback] == [ALPHA]


def test_a_started_request_finishes_on_the_order_it_started_with(client, registry, monkeypatch):
    """A change made mid-walk does not redirect the request already running."""
    from app.pilot import platform
    from app.pilot.b14_runtime_config import runtime_config
    from app.pilot.errors import UpstreamClientError
    from _pilot_lane_paths import chat_surface

    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    registered = {row["id"]: frozenset(row["capabilities"]) for row in _document()["models"]}
    calls = []

    async def fake_provider(*, model_id, upstream_model, **kwargs):
        calls.append(model_id)
        if len(calls) == 1:
            store.save_grades(
                {"free": _grade([BETA, ALPHA])},
                expected_version=0, registered=registered,
            )
            raise UpstreamClientError(404)
        return {"id": "synthetic", "object": "chat.completion", "model": upstream_model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "OK"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                "_live": True, "_requested_upstream_model": upstream_model,
                "_actual_response_model": upstream_model}

    monkeypatch.setattr(platform, "call_platform_chat_completions", fake_provider)
    raw = json.dumps({
        "model": ALPHA, "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": "free"},
    }).encode("utf-8")
    response = client.post(chat_surface(), content=raw,
                           headers={"content-type": "application/json", **_proof(raw)})
    assert response.status_code == 200, response.text
    assert calls == [ALPHA, BETA]
    assert response.json()["business14"]["selected_model"] == BETA
    # The request after the change starts from the new order.
    fresh = router_core.resolve_manual_route(BETA, product_tier="free")
    assert [row["model_id"] for row in fresh.eligible_fallback] == [ALPHA]


def _prepared_and_called(monkeypatch, model_id, grade):
    import asyncio

    from app.pilot import platform_secrets

    prepared = []

    async def record(candidates):
        prepared.extend(candidates)

    monkeypatch.setattr(platform_secrets, "_load_candidate_secrets", record)
    asyncio.run(platform_secrets.ensure_route_secrets(model_id, product_tier=grade))
    decision = router_core.resolve_manual_route(model_id, product_tier=grade)
    called = [decision.selected_model, *[row["model_id"] for row in decision.eligible_fallback]]
    return prepared, called, decision


def test_no_stored_order_second_model_direct_choice_has_no_fallback(client, registry, monkeypatch):
    """a. Without a stored order a directly chosen 2nd model stays pinned (main)."""
    decision = router_core.resolve_manual_route(BETA, product_tier="free")
    assert decision.eligible_fallback == []
    assert decision.reason_codes == ["manual_selection"]
    prepared, called, _decision = _prepared_and_called(monkeypatch, BETA, "free")
    assert prepared == called == [BETA]


def test_with_a_stored_order_a_manually_chosen_other_model_has_no_fallback(client, registry, monkeypatch):
    """b. Even with a stored order, a manually chosen other model stays pinned."""
    post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([ALPHA, BETA, GAMMA]),
    }})
    decision = router_core.resolve_manual_route(BETA, product_tier="free")
    assert decision.eligible_fallback == []
    assert decision.reason_codes == ["manual_selection"]
    prepared, called, _decision = _prepared_and_called(monkeypatch, BETA, "free")
    assert prepared == called == [BETA]
    # After a change the previous primary is ALPHA; the third model still has none.
    post(client, ORDER, {"expected_version": 1, "grades": {
        "free": _grade([BETA, ALPHA, GAMMA]),
    }})
    third = router_core.resolve_manual_route(GAMMA, product_tier="free")
    assert third.eligible_fallback == []
    assert third.reason_codes == ["manual_selection"]
    prepared, called, _decision = _prepared_and_called(monkeypatch, GAMMA, "free")
    assert prepared == called == [GAMMA]


def test_previous_primary_gets_the_new_order_candidates(client, registry, monkeypatch):
    """c. After a change (including the first save) the old primary continues."""
    # First save: the previous version is the registry order (ALPHA primary).
    first = post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([BETA, ALPHA]),
    }})
    assert first.status_code == 200
    decision = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert [row["model_id"] for row in decision.eligible_fallback] == [BETA]
    assert "grade_roster_continuation:free" in decision.reason_codes
    prepared, called, _decision = _prepared_and_called(monkeypatch, ALPHA, "free")
    assert prepared == called == [ALPHA, BETA]

    # A later save: the immediately previous primary BETA gets the new order.
    second = post(client, ORDER, {"expected_version": 1, "grades": {
        "free": _grade([GAMMA, BETA, ALPHA]),
    }})
    assert second.status_code == 200
    changed = router_core.resolve_manual_route(BETA, product_tier="free")
    assert [row["model_id"] for row in changed.eligible_fallback] == [GAMMA, ALPHA]
    assert "grade_roster_continuation:free" in changed.reason_codes
    prepared, called, _decision = _prepared_and_called(monkeypatch, BETA, "free")
    assert prepared == called == [BETA, GAMMA, ALPHA]


def test_previous_grade_absent_from_the_previous_version_uses_the_registry_order(client, registry):
    """c-2. A grade that did not exist in the previous version compares to the registry."""
    post(client, ORDER, {"expected_version": 0, "grades": {"plus": _grade([BETA, GAMMA])}})
    second = post(client, ORDER, {"expected_version": 1, "grades": {
        "free": _grade([BETA, ALPHA]),
    }})
    assert second.status_code == 200
    decision = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert [row["model_id"] for row in decision.eligible_fallback] == [BETA]
    assert "grade_roster_continuation:free" in decision.reason_codes


def test_primary_two_versions_ago_gets_no_fallback(client, registry, monkeypatch):
    """d. Only the immediately previous version's primary continues."""
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([ALPHA, BETA])}})
    post(client, ORDER, {"expected_version": 1, "grades": {"free": _grade([BETA, ALPHA])}})
    third = post(client, ORDER, {"expected_version": 2, "grades": {
        "free": _grade([GAMMA, BETA]),
    }})
    assert third.status_code == 200
    old = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert old.eligible_fallback == []
    assert old.reason_codes == ["manual_selection"]
    prepared, called, _decision = _prepared_and_called(monkeypatch, ALPHA, "free")
    assert prepared == called == [ALPHA]
    # The immediately previous primary (BETA) still continues with the new order.
    previous = router_core.resolve_manual_route(BETA, product_tier="free")
    assert [row["model_id"] for row in previous.eligible_fallback] == [GAMMA]
    prepared, called, _decision = _prepared_and_called(monkeypatch, BETA, "free")
    assert prepared == called == [BETA, GAMMA]


def test_prepared_secret_candidates_equal_the_called_candidates(client, registry, monkeypatch):
    """e. The router's own candidates and the prepared secret candidates agree."""
    # Current primary with no stored order.
    prepared, called, _decision = _prepared_and_called(monkeypatch, ALPHA, "free")
    assert prepared == called == [ALPHA, BETA]
    # Stored order owner primary.
    post(client, ORDER, {"expected_version": 0, "grades": {"plus": _grade([BETA, ALPHA, GAMMA])}})
    prepared, called, _decision = _prepared_and_called(monkeypatch, BETA, "plus")
    assert prepared == called == [BETA, ALPHA, GAMMA]


@pytest.mark.parametrize("failing", ["stored_table", "registered"])
def test_order_read_exception_keeps_health_200_and_registry_order(
    client, registry, monkeypatch, caplog, failing,
):
    """3. A read failure never takes health down; routes fall back to the registry."""
    post(client, ORDER, {"expected_version": 0, "grades": {"free": _grade([BETA, ALPHA])}})
    from app.pilot import platform, tier_fallback
    from app.pilot.b14_runtime_config import runtime_config
    from app.pilot.errors import UpstreamClientError
    from _pilot_lane_paths import chat_surface

    def boom(*args, **kwargs):
        raise RuntimeError("simulated read failure")

    if failing == "stored_table":
        monkeypatch.setattr(store, "stored_table", boom)
    else:
        monkeypatch.setattr(tier_fallback, "_registered_capabilities", boom)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="app.pilot.tier_fallback"):
        health = client.get(PREFIX + "/health")
    assert health.status_code == 200, health.text
    assert any("model_order_scope_failed" in r.getMessage() for r in caplog.records)

    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    calls = []

    async def fake_provider(*, model_id, upstream_model, **kwargs):
        calls.append(model_id)
        raise UpstreamClientError(404)

    monkeypatch.setattr(platform, "call_platform_chat_completions", fake_provider)
    raw = json.dumps({
        "model": BETA, "messages": [{"role": "user", "content": "hi"}],
        "business14": {"product_tier": "free"},
    }).encode("utf-8")
    response = client.post(chat_surface(), content=raw,
                           headers={"content-type": "application/json", **_proof(raw)})
    # Registry order: BETA is the free fallback, not the primary -> no continuation.
    assert response.status_code != 200
    assert calls == [BETA]


def test_registry_unavailable_matches_main_without_fallbacks(client, registry, monkeypatch):
    """3-2. When the registry itself is unusable the answer is main's fail-closed one."""
    from app.pilot import tier_fallback

    monkeypatch.setattr(tier_fallback, "_private_registry", lambda: None)
    health = client.get(PREFIX + "/health")
    assert health.status_code == 200
    decision = router_core.resolve_manual_route(ALPHA, product_tier="free")
    assert decision.eligible_fallback == []
    assert decision.reason_codes == ["manual_selection"]


def test_saving_a_disabled_registered_model_is_refused(client, registry):
    refused = post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([ALPHA, OFF]),
    }})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "model_order_model_disabled"
    assert "사용 안 함" in refused.json()["error"]["message"]
    assert not store.order_path().exists()
    off_but_listed = post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([ALPHA, OFF], disabled=[OFF]),
    }})
    assert off_but_listed.status_code == 400
    assert off_but_listed.json()["error"]["code"] == "model_order_model_disabled"
    image = post(client, ORDER, {"expected_version": 0, "grades": {
        "free": _grade([ALPHA], image_order=[OFF]),
    }})
    assert image.status_code == 400
    assert image.json()["error"]["code"] == "model_order_model_disabled"


def test_a_model_disabled_after_saving_is_skipped_and_reported(client, registry, caplog):
    store.order_path().write_text(json.dumps({
        "schema_version": 1, "version": 2, "updated_at": "2026-12-22T00:00:00+00:00",
        "grades": {
            "free": _grade([ALPHA, OFF], image_order=[OFF]),
            "plus": _grade([BETA, ALPHA]),
        },
        "history": [],
    }), encoding="utf-8")
    store.clear_log_state()
    with caplog.at_level(logging.WARNING, logger="app.pilot.tier_order_store"):
        assert tier_fallback.tier_primary_for_grade("free") == ALPHA
        assert tier_fallback.effective_tier_fallback()["free"] == ()
        assert tier_fallback.tier_primary_for_grade("plus") == BETA
        assert any("model_disabled" in r.getMessage() for r in caplog.records)
    view = get(client, ORDER).json()
    assert view["status"] == "ok"
    reasons = {(item["grade"], item["model_id"], item["reason"]) for item in view["skipped"]}
    assert ("free", OFF, "model_disabled") in reasons
    assert view["effective"]["plus"]["order"] == [BETA, ALPHA]
    assert view["effective"]["free"]["order"] == [ALPHA]


# --- 8. the route uses the existing caller proof -----------------------------

def test_order_routes_require_the_caller_proof(registry, monkeypatch):
    monkeypatch.setenv("PADIEM_B14_SERVICE_PROOF_SECRET", PROOF_SECRET)
    with TestClient(create_app()) as unproven:
        assert unproven.get(ORDER).status_code == 401
        assert unproven.post(ORDER, json={"expected_version": 0, "grades": {}}).status_code == 401
        assert unproven.post(REVERT, json={"expected_version": 0, "history_version": 0}).status_code == 401
    monkeypatch.delenv("PADIEM_B14_SERVICE_PROOF_SECRET")
    with TestClient(create_app()) as unconfigured:
        response = unconfigured.get(ORDER)
        assert response.status_code == 503
        assert response.json()["error"]["code"] == "b14_service_proof_unconfigured"
