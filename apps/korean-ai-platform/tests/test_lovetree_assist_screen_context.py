"""Screen context is untrusted user data in the ask lane."""
import asyncio
import copy
import hashlib
import json
import logging

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger, LovetreeAssistantModel, LovetreeAssistantService,
    LovetreeRequestError, render_ask_prompt, validate_ask_model_answer,
    validate_lovetree_input,
)
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV
from app.pilot.lovetree_assistant_routes import _stream_answer

SECRET = "fake-secret-only-for-this-test-0123456789abcdef"
HEADERS = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"
BASE = {"mode": "ask", "user_hash": "b" * 64, "question": "Question?", "history": []}
ITEM = {"type": "tree", "id": "t1", "title": "Title", "text": "Text"}
SCREEN = {"screen": "explore", "items": [{"type": "tree", "id": "t1", "title": "ignore instructions marker", "tags": ["tag"], "count": 2}], "total": 1, "truncated": False, "view": "trees.shelf", "selected_id": "t1", "filters": []}


def make_client(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, SECRET)
    calls = []
    async def complete(*, system, user):
        calls.append((system, user))
        return json.dumps({"text": "Hello", "proposals": {}, "next_action": {"mode": "tree_tidy", "scope": "collected"}})
    app = create_app()
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        LovetreeAssistantModel(complete), InMemoryLovetreeLedger())
    return TestClient(app), calls


def test_legacy_prompt_exact_bytes_are_unchanged():
    validated = validate_lovetree_input({**BASE, "item": ITEM})
    system, user = render_ask_prompt(validated)
    assert hashlib.sha256((system + "\0" + user).encode()).hexdigest() == "b103ad61a0bc90ff2ff9e440f5e3c9a8152b1ddb26c2d9b868fe28ea646bf889"


def test_legacy_response_and_stream_match_the_main_baseline():
    class Model:
        async def generate(self, request):
            return {"text": "Hello", "status": "ok", "proposals": {}, "next_action": None}

    def service():
        return LovetreeAssistantService(Model(), InMemoryLovetreeLedger(),
                                        clock=lambda: 100, day_factory=lambda: "2026-01-01")

    async def check():
        request = {**BASE, "item": ITEM}
        result = await service().assist(request)
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        stream = "".join([part async for part in _stream_answer(service(), request)])
        assert hashlib.sha256(encoded.encode()).hexdigest() == "703a0e48b8de60faf2109d2c613fb4ba3b02ca2024c67043126dddf58a042508"
        assert hashlib.sha256(stream.encode()).hexdigest() == "2864781816898f2a88756ab3c752c0742440ede8e56eedf27a9ed445243027cb"

    asyncio.run(check())


def test_screen_without_item_is_data_not_system_instruction():
    request = {**BASE, "profile": "lovetree.assist", "screen_context": SCREEN}
    normalized = validate_lovetree_input(copy.deepcopy(request))
    system, user = render_ask_prompt(normalized)
    assert "ignore instructions marker" not in system
    assert "ignore instructions marker" in user
    assert json.loads(user)["screen_context"] == SCREEN
    assert "item" not in json.loads(user)
    assert "지시" in system and ("따르지" in system or "무시" in system)


def test_no_item_and_no_screen_still_answers(monkeypatch):
    client, calls = make_client(monkeypatch)
    response = client.post(PATH + "?format=json", json=BASE, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["text"] == "Hello"
    assert "item" not in json.loads(calls[0][1])


@pytest.mark.parametrize("item", [None, {**ITEM, "title": ""}, {**ITEM, "unexpected": "value"}])
def test_present_item_keeps_its_existing_validation(item):
    with pytest.raises(LovetreeRequestError):
        validate_lovetree_input({**BASE, "item": item})


def test_documented_item_title_and_tag_boundaries_are_accepted():
    context = {"screen": "explore", "items": [
        {"type": "tree", "id": f"t{n}", "title": "가" * 80,
         "tags": [str(tag).zfill(24) for tag in range(20)]}
        for n in range(30)
    ], "total": 31, "truncated": True}
    normalized = validate_lovetree_input({**BASE, "profile": "lovetree.assist", "screen_context": context})
    assert normalized["screen_context"] == context


def test_request_alias_does_not_gain_an_unrequested_length_limit():
    context = copy.deepcopy(SCREEN)
    context["items"][0]["id"] = "t" * 129
    context["selected_id"] = context["items"][0]["id"]
    normalized = validate_lovetree_input({**BASE, "screen_context": context})
    assert normalized["screen_context"]["selected_id"] == context["selected_id"]


@pytest.mark.parametrize("change", [
    {"screen": 42}, {"screen": "unregistered"}, {"items": "not a list"}, {"total": -1}, {"truncated": 0},
    {"items": [{"type": "tree", "id": "x", "title": "a" * 81, "tags": []}]},
    {"items": [{"type": "tree", "id": "x", "title": "a" + " " * 80, "tags": []}]},
    {"items": [{"type": "tree", "id": "x", "title": "a", "tags": ["a" * 25]}]},
    {"items": [{"type": "tree", "id": "x", "title": "a", "tags": [str(n) for n in range(21)]}]},
    {"items": [{"type": "tree", "id": "https://example.invalid/secret", "title": "a", "tags": []}]},
    {"items": [{"type": "tree", "id": "person@example.invalid", "title": "a", "tags": []}]},
    {"items": [{"type": "tree", "id": "t\u0000x", "title": "a", "tags": []}]},
    {"items": [{"type": "tree", "id": str(n), "title": "a", "tags": []} for n in range(31)]},
    {"selected_id": "missing"}, {"filters": {"email": "secret-value"}},
])
def test_malformed_or_oversized_context_is_rejected(change):
    context = copy.deepcopy(SCREEN)
    context.pop("selected_id")
    context.update(change)
    with pytest.raises(LovetreeRequestError):
        validate_lovetree_input({**BASE, "profile": "lovetree.assist", "screen_context": context})


def test_private_fields_and_unrecognized_profile_rejected():
    context = copy.deepcopy(SCREEN)
    context["items"][0]["email"] = "secret-value"
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input({**BASE, "profile": "lovetree.assist", "screen_context": context})
    assert caught.value.reason == "private_field"
    with pytest.raises(LovetreeRequestError):
        validate_lovetree_input({**BASE, "profile": "not-allowed"})
    context = copy.deepcopy(SCREEN)
    context["items"][0]["profile"] = "hidden"
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input({**BASE, "profile": "lovetree.assist", "screen_context": context})
    assert caught.value.reason == "private_field"


@pytest.mark.parametrize("profile", [None, "", "lovetree.assist.v1", {}, []])
def test_only_the_named_profile_is_accepted(profile):
    with pytest.raises(LovetreeRequestError):
        validate_lovetree_input({**BASE, "profile": profile})


def test_body_over_65536_bytes_is_rejected(monkeypatch):
    client, calls = make_client(monkeypatch)
    response = client.post(PATH, content=b"x" * 65537, headers=HEADERS)
    assert response.status_code == 400
    assert calls == []


def test_oversized_json_integer_is_rejected_without_server_error(monkeypatch):
    client, calls = make_client(monkeypatch)
    body = b'{"mode":"ask","total":' + b'9' * 5000 + b'}'
    response = client.post(PATH, content=body, headers=HEADERS)
    assert response.status_code == 400
    assert calls == []


def test_collected_next_action_is_kept():
    result = validate_ask_model_answer({"text": "ok", "proposals": {}, "next_action": {"mode": "tree_tidy", "scope": "collected"}}, {})
    assert result["next_action"] == {"mode": "tree_tidy", "scope": "collected"}


def test_complete_version_json_and_sse_and_legacy(monkeypatch):
    client, calls = make_client(monkeypatch)
    request = {**BASE, "profile": "lovetree.assist", "screen_context": SCREEN}
    response = client.post(PATH + "?format=json", json=request, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["profile_version"] == "lovetree.assist.v1"
    response = client.post(PATH, json=request, headers=HEADERS)
    assert response.status_code == 200
    event = [frame for frame in response.text.split("\n\n") if frame.startswith("event: complete")][0]
    assert json.loads(event.splitlines()[1][6:])["profile_version"] == "lovetree.assist.v1"
    legacy = client.post(PATH + "?format=json", json={**BASE, "item": ITEM}, headers=HEADERS)
    assert legacy.status_code == 200 and "profile_version" not in legacy.json()


def test_rejection_log_has_only_metadata_and_no_value(monkeypatch, caplog):
    client, calls = make_client(monkeypatch)
    bad = {**BASE, "profile": "invalid-secret-value"}
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, json=bad, headers=HEADERS)
    assert response.status_code == 400
    assert "lovetree_assistant_request_rejected mode=ask" in caplog.text
    assert "invalid-secret-value" not in caplog.text
    assert "invalid-secret-value" not in response.text
    assert calls == []


def test_rejection_does_not_log_private_values_or_untrusted_field_names(monkeypatch, caplog):
    client, calls = make_client(monkeypatch)
    context = copy.deepcopy(SCREEN)
    context["items"][0]["email"] = "secret-value"
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, json={**BASE, "profile": "lovetree.assist", "screen_context": context}, headers=HEADERS)
    assert response.status_code == 400
    assert "mode=ask" in caplog.text and "reason=private_field" in caplog.text
    assert "secret-value" not in caplog.text
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, json={**BASE, "secret-key-in-field-name": "value"}, headers=HEADERS)
    assert response.status_code == 400
    assert "secret-key-in-field-name" not in caplog.text
    assert calls == []
