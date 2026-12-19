"""Chat's default-turn stream bodies against B14's real streaming endpoint.

Incident (2026-12-17 COM2 release): with no model chosen, Chat sends
``business14.product_tier`` and no ``model`` (#10002). B14 resolved the grade
primary inside the shared preview validation and ran route admission there, but
loaded that route's platform secrets only afterwards. On COM2 every request
binds its credentials as handles that read empty until loaded, so admission
refused every such turn (503 ``no_safe_route``, ``credential_reason=unresolved``)
before any provider call. The existing suites used a keyless provider or a
stubbed credential check, so none saw it.

This contract runs the bodies Chat actually sends (the shared fixture, pinned
on the Chat side by test_chat_b14_default_turn_wire_contract.py) through
``create_local_app()`` - the same request-scope middleware COM2 runs - with
host-file credentials and the real credential check. Only the provider stream
itself is replaced.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.pilot import stream_gateway
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.stream_types import StreamEvent
from app.pilot.tier_fallback import tier_primary_for_grade
from app.pilot.tool_channel import TOOL_CAPABILITY

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "chat_default_turn_stream_bodies.json"
CONTRACT = json.loads(FIXTURE.read_text(encoding="utf-8"))
TURNS = CONTRACT["turns"]
TOOL_TURNS = CONTRACT["tool_turns"]
GRADES = ("free", "plus", "pro", "max", "admin")
TOOL_CASES = [
    (scenario, grade)
    for scenario, by_grade in sorted(TOOL_TURNS.items())
    for grade in sorted(by_grade)
]


def _frames(text: str) -> list[dict]:
    return [
        json.loads(line[6:]) for line in text.splitlines()
        if line.startswith("data: ") and line[6:].strip() != "[DONE]"
    ]


@pytest.fixture()
def com2_scope(monkeypatch, tmp_path):
    """COM2-shaped request scope: host-file credentials, real admission."""
    from app.local_runtime import create_local_app
    from app.pilot.platform_secrets import CredentialSource, list_platform_providers

    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    monkeypatch.setenv("B14_PROVIDER_MODE", "live")
    secret_dir = tmp_path / "secrets"
    secret_dir.mkdir()
    # Provider credentials only: the service-proof secret stays the one the
    # suite's signing fixture installed.
    names = sorted({
        spec.credential_binding_name for spec in list_platform_providers()
        if spec.credential_source == CredentialSource.PLATFORM_SECRET
        and spec.credential_binding_name
    })
    assert names
    for name in names:
        # The process environment must not mask a loading gap: every value
        # reaches the route only through the request-scoped handle.
        monkeypatch.delenv(name, raising=False)
        path = secret_dir / name
        path.write_text("synthetic-credential-not-a-secret", encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:
            pass
    monkeypatch.setenv("B14_SECRET_DIR", str(secret_dir))

    attempts: list[str] = []
    records: list = []
    calls: list[dict] = []

    async def fake_stream(**kwargs):
        calls.append(kwargs)
        attempts.append(kwargs["model_id"])
        yield StreamEvent(delta_content="OK", model=kwargs["upstream_model"])
        yield StreamEvent(done=True)

    monkeypatch.setattr(stream_gateway, "stream_platform_chat_completions", fake_stream)
    monkeypatch.setattr(stream_gateway, "_enqueue_ledger", records.append)
    with TestClient(create_local_app()) as client:
        client.provider_calls = calls
        yield client, attempts, records


def test_fixture_is_the_chat_default_turn_shape():
    assert set(TURNS) == set(GRADES)
    for grade, turn in TURNS.items():
        body = turn["body"]
        assert turn["path"].endswith("/chat/completions/stream-preview")
        assert "model" not in body
        assert body["stream"] is True
        assert body["business14"]["product_tier"] == grade


@pytest.mark.parametrize("grade", GRADES)
def test_chat_default_turn_streams_on_its_grade_primary(com2_scope, grade):
    client, attempts, records = com2_scope
    primary = tier_primary_for_grade(grade)
    assert primary, grade
    response = client.post(TURNS[grade]["path"], json=TURNS[grade]["body"])
    assert response.status_code == 200, response.text
    assert "no_safe_route" not in response.text
    assert attempts == [primary]
    assert _frames(response.text)[0]["business14"]["selected_model"] == primary
    record = records[-1]
    assert record.outcome == "success"
    assert record.requested_model_id is None
    assert record.selected_model_id == primary
    assert record.membership_tier == grade


@pytest.mark.parametrize("grade", ("free", "admin"))
def test_an_explicit_model_request_still_streams(com2_scope, grade):
    """New B14 keeps serving the old Chat, which names the model itself."""
    client, attempts, records = com2_scope
    primary = tier_primary_for_grade(grade)
    body = {**TURNS[grade]["body"], "model": primary}
    response = client.post(TURNS[grade]["path"], json=body)
    assert response.status_code == 200, response.text
    assert attempts == [primary]
    assert records[-1].requested_model_id == primary
    assert records[-1].membership_tier == grade


def test_a_body_with_neither_model_nor_grade_is_refused_not_defaulted(com2_scope):
    client, attempts, records = com2_scope
    body = json.loads(json.dumps(TURNS["free"]["body"]))
    del body["business14"]["product_tier"]
    body["business14"].pop("conversation_options", None)
    response = client.post(TURNS["free"]["path"], json=body)
    assert 400 <= response.status_code < 500, response.text
    assert attempts == []


@pytest.fixture()
def primaries_declare_tools(monkeypatch):
    """The test registry's grade primaries declare no tool capability.

    Production routes that serve tool turns do, so the tool-turn cases give each
    grade primary the capability the registry would carry; the refusal of a
    primary without it is pinned separately below.
    """
    import app.pilot.catalog as cat

    for grade in GRADES:
        primary = tier_primary_for_grade(grade)
        model = cat.CATALOG_BY_ID[primary]
        monkeypatch.setitem(cat.CATALOG_BY_ID, primary, replace(
            model, capabilities=frozenset(model.capabilities) | {TOOL_CAPABILITY},
        ))


def test_the_tool_turns_are_the_chat_tool_shapes():
    assert set(TOOL_TURNS) == {"pc_read_auto", "pc_write_required", "connector_read"}
    assert {"admin", "free", "max"} <= {grade for _, grade in TOOL_CASES}
    for scenario, grade in TOOL_CASES:
        body = TOOL_TURNS[scenario][grade]["body"]
        assert "model" not in body and body["stream"] is True
        assert body["tools"] and body["tool_choice"] in ("auto", "required")
        assert body["business14"]["product_tier"] == grade


@pytest.mark.parametrize("scenario,grade", TOOL_CASES)
def test_chat_tool_turn_streams_on_its_grade_primary_with_its_tools(
    com2_scope, primaries_declare_tools, scenario, grade,
):
    client, attempts, records = com2_scope
    primary = tier_primary_for_grade(grade)
    turn = TOOL_TURNS[scenario][grade]
    response = client.post(turn["path"], json=turn["body"])
    assert response.status_code == 200, response.text
    assert "no_safe_route" not in response.text
    assert attempts == [primary]
    # The provider call carries the tools and the tool choice Chat declared.
    sent = client.provider_calls[-1]
    assert [item["function"]["name"] for item in sent["tools"]] == [
        item["function"]["name"] for item in turn["body"]["tools"]
    ]
    assert sent["tool_choice"] == turn["body"]["tool_choice"]
    record = records[-1]
    assert record.outcome == "success"
    assert record.requested_model_id is None
    assert record.selected_model_id == primary
    assert record.membership_tier == grade


@pytest.mark.parametrize("grade", ("free", "admin"))
def test_a_tool_turn_on_a_primary_without_tools_is_refused_before_any_provider_call(com2_scope, grade):
    client, attempts, records = com2_scope
    turn = TOOL_TURNS["pc_read_auto"][grade]
    response = client.post(turn["path"], json=turn["body"])
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "tools_not_supported"
    assert attempts == []


def test_a_grade_only_turn_refused_before_route_keeps_its_grade_in_the_ledger(com2_scope):
    """The refusal row names the grade the body declared, model or not.

    A default Chat turn sends no model. The row a refusal before route
    admission leaves behind used to carry neither a model nor a grade, so a
    refused default turn was invisible to the grade aggregates.
    """
    client, attempts, records = com2_scope
    turn = TOOL_TURNS["pc_read_auto"]["max"]
    response = client.post(turn["path"], json=turn["body"])
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "tools_not_supported"
    assert attempts == []
    record = records[-1]
    assert record.requested_model_id is None
    assert record.membership_tier == "max"
    assert record.outcome == "error"
    assert record.error_code == "tools_not_supported"
