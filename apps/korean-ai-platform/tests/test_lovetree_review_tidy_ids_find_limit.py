"""tree_review/tree_tidy numeric ids, rejection logs, and find search limit.

Production (deploy a4f6be2f): find logged search_failed with a ValueError
because the find lane asks for 10 results per query while the default
member web-search bound is 5, so every real provider call raised before
any request left. tree_review returned upstream 400 with no B14 record
line; the caller sends numeric ids (as it did for tree_tidy), which the
validators rejected on type. Validation rejections for tree_review and
tree_tidy must leave a WARNING with mode, field name and reason code
only (never values), and numeric ids are normalized to strings on both
the request and the model-answer side.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    validate_lovetree_input,
    validate_review_model_answer,
    validate_tidy_model_answer,
)
from app.pilot.lovetree_assistant_find import run_find
from app.pilot.lovetree_assistant_runtime import (
    LOVETREE_WEB_PROVIDER_ENV,
    lovetree_web_search,
)
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "e" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

REVIEW_REQUEST = {
    "mode": "tree_review",
    "review": {
        "tree": {"id": 101, "name": "우리 나무"},
        "branches": [
            {"id": 201, "name": "노래 가지"},
            {"id": "branch-book", "name": "책 가지"},
        ],
        "moments": [
            {"id": 301, "title": "봄 공연", "tags": ["봄"], "branch_id": 201},
            {"id": "moment-2", "title": "겨울 연습", "tags": [], "branch_id": None},
        ],
        "limits": {"max_moments": 40, "max_tags_per_moment": 3, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}

TIDY_REQUEST = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": 101, "name": "우리 나무"},
        "moments": [
            {"id": 301, "title": "봄 공연", "note": "", "tags": []},
        ],
        "vocab": ["봄"],
        "limits": {"max_tags_per_moment": 3, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}


@pytest.fixture
def mock_provider(monkeypatch):
    monkeypatch.setenv(LOVETREE_WEB_PROVIDER_ENV, "mock")


def test_real_search_callable_accepts_find_limit(mock_provider):
    search = lovetree_web_search()
    assert search is not None
    items = asyncio.run(search("봄날 직캠", limit=10))
    assert isinstance(items, list)


def test_run_find_with_real_search_callable_is_not_unavailable(mock_provider):
    async def complete(*, system, user):
        return json.dumps({"queries": ["봄날 직캠"]})

    answer = asyncio.run(run_find(
        {"find": {"query": "봄날 직캠", "locale": "ko",
                  "limits": {"max_results": 8}, "exclude_video_ids": []}},
        complete=complete, search=lovetree_web_search()))
    assert answer["status"] != "unavailable"


def test_review_numeric_ids_are_normalized_to_strings():
    normalized = validate_lovetree_input(copy.deepcopy(REVIEW_REQUEST))
    review = normalized["review"]
    assert review["tree"]["id"] == "101"
    assert review["branches"][0]["id"] == "201"
    assert review["moments"][0]["id"] == "301"
    assert review["moments"][0]["branch_id"] == "201"
    assert review["moments"][1]["branch_id"] is None


def test_tidy_numeric_ids_are_normalized_to_strings():
    normalized = validate_lovetree_input(copy.deepcopy(TIDY_REQUEST))
    assert normalized["tidy"]["tree"]["id"] == "101"
    assert normalized["tidy"]["moments"][0]["id"] == "301"


def test_review_answer_numeric_ids_are_kept_and_normalized():
    request = validate_lovetree_input(copy.deepcopy(REVIEW_REQUEST))
    raw = {
        "findings": [
            {"kind": "mixed_branch", "moment_ids": [301, "moment-2"],
             "branch_id": 201, "reason": "섞여 있어요"},
        ],
        "proposals": [
            {"type": "branch_move", "moment_id": 301, "to_branch_id": "branch-book"},
            {"type": "tag_change", "moment_id": "moment-2", "tags": ["연습"]},
        ],
    }
    answer = validate_review_model_answer(raw, request)
    assert answer["status"] == "ok"
    assert answer["findings"][0]["moment_ids"] == ["301", "moment-2"]
    assert answer["findings"][0]["branch_id"] == "201"
    assert answer["proposals"][0]["moment_id"] == "301"
    assert answer["proposals"][0]["to_branch_id"] == "branch-book"


def test_tidy_answer_numeric_moment_id_is_kept_and_normalized():
    request = validate_lovetree_input(copy.deepcopy(TIDY_REQUEST))
    raw = {"tag_proposals": [{"moment_id": 301, "tags": ["봄"]}]}
    answer = validate_tidy_model_answer(raw, request)
    assert answer == {
        "status": "ok",
        "tag_proposals": [{"moment_id": "301", "tags": ["봄"]}],
    }


class _FakeComplete:
    def __init__(self):
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        return "{}"


def make_client(monkeypatch):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = _FakeComplete()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, InMemoryLovetreeLedger(), daily_limit=20
    )
    return TestClient(app), fake


def test_review_rejection_logs_mode_field_reason(monkeypatch, caplog):
    client, fake = make_client(monkeypatch)
    body = copy.deepcopy(REVIEW_REQUEST)
    body["locale"] = "ja"
    body["review"]["tree"]["id"] = "tree-known"
    for branch in body["review"]["branches"]:
        if isinstance(branch["id"], int):
            branch["id"] = "branch-song"
    body["review"]["moments"][0]["id"] = "moment-1"
    body["review"]["moments"][0]["branch_id"] = "branch-song"
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, json=body, headers=AUTH)
    assert response.status_code == 400
    assert "mode=tree_review" in caplog.text
    assert "field=locale" in caplog.text
    assert "reason=invalid_value" in caplog.text
    assert fake.calls == []


def test_tidy_rejection_logs_mode_field_reason(monkeypatch, caplog):
    client, fake = make_client(monkeypatch)
    body = copy.deepcopy(TIDY_REQUEST)
    body["tidy"]["tree"]["id"] = "tree-known"
    body["tidy"]["moments"][0]["id"] = "moment-1"
    body["tidy"]["moments"][0]["title"] = "가" * 101
    with caplog.at_level(logging.WARNING):
        response = client.post(PATH, json=body, headers=AUTH)
    assert response.status_code == 400
    assert "mode=tree_tidy" in caplog.text
    assert "field=tidy.moments[0].title" in caplog.text
    assert "reason=too_long" in caplog.text
    assert fake.calls == []
