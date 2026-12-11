"""Lovetree assistant user_tier: only free counts against the daily limit.

The caller sends its member grade as the optional ``user_tier`` field. Every
mode accepts it, an absent or unknown value reads as free (never a 400), and
only free is judged against the shared daily counter. The grade itself never
reaches the model prompt, the response, or the ledger rows. Providers are
fake; every service call is bounded by an explicit wait_for timeout.
"""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    validate_lovetree_input,
)
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "a" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"
TIMEOUT_SECONDS = 15
DAILY_LIMIT = 20

CAPTURE_REQUEST = {
    "mode": "capture",
    "capture": {
        "video": {
            "url": "https://video.invalid/watch?v=public",
            "id": "video-public-001",
            "title": "공개 영상 제목",
            "channel": "공개 채널",
            "start_seconds": 12,
            "end_seconds": 48,
        },
        "draft": {"title": "지금 제목", "tags": ["기존 태그"], "memo": "메모", "tree_id": "tree-known"},
        "trees": [
            {"id": "tree-known", "name": "우리 나무", "tags": ["노래", "봄"], "moment_count": 4},
        ],
    },
    "messages": [{"role": "user", "content": "대화"}],
    "user_hash": USER_HASH,
}
TIDY_REQUEST = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "moments": [{"id": "moment-1", "title": "봄 공연", "note": "메모", "tags": []}],
        "vocab": ["봄"],
        "limits": {"max_tags_per_moment": 5, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
INTRO_REQUEST = {
    "mode": "intro",
    "intro": {
        "kinds": ["tree_intro"],
        "tree": {"id": "tree-known", "name": "우리 나무", "moment_count": 7, "top_tags": ["봄", "노래"]},
        "moments": [{"id": "moment-1", "title": "봄 공연", "note": "메모", "tags": ["봄"]}],
    },
    "user_hash": USER_HASH,
}
IMPORT_REQUEST = {
    "mode": "import_sort",
    "import": {
        "items": [
            {"key": "video-1", "title": "봄 공연 영상", "channel": "공개 채널", "folder": "저장 폴더"},
            {"key": "video-2", "title": "겨울 연습 영상"},
            {"key": "video-3", "title": "바다 여행 영상", "folder": "여행"},
        ],
        "existing_trees": [
            {"id": "tree-known", "name": "우리 나무", "top_tags": ["봄", "노래"]},
        ],
        "instruction": "공연 영상은 한 나무에 모아",
        "previous": {
            "trees": [
                {"name": "이전 나무", "branches": [{"name": "이전 가지", "keys": ["video-1"]}]},
            ],
        },
    },
    "user_hash": USER_HASH,
}
REQUESTS = {
    "capture": CAPTURE_REQUEST,
    "tree_tidy": TIDY_REQUEST,
    "intro": INTRO_REQUEST,
    "import_sort": IMPORT_REQUEST,
}
RESULTS = {
    "capture": {
        "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요.",
        "proposals": {"title": "봄날의 작은 공연", "tags": ["노래", "봄"], "tree_id": "tree-known"},
    },
    "tree_tidy": {"tag_proposals": [{"moment_id": "moment-1", "tags": ["봄", "노래"]}]},
    "intro": {"blurb_proposals": [{"kind": "tree_intro", "text": "우리 나무는 봄의 순간들을 모아 둔 작은 숲이에요."}]},
    "import_sort": {
        "trees": [
            {"name": "공연 나무", "branches": [{"name": "무대", "keys": ["video-1", "video-2"]}]},
            {"name": "여행 나무", "branches": [{"name": "바다", "keys": ["video-3"]}]},
        ],
        "message": "공연 영상은 한 나무로 모았어요.",
    },
}
_MISSING = object()


class FakeModeModel:
    """Fake provider completion keyed by the rendered prompt mode."""

    def __init__(self, results):
        self.results = results
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        mode = json.loads(user).get("mode", "capture")
        result = self.results[mode]
        if isinstance(result, Exception):
            raise result
        if isinstance(result, str):
            return result
        return json.dumps(result, ensure_ascii=False)


def make_service(*, daily_limit=DAILY_LIMIT):
    fake = FakeModeModel(RESULTS)
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, ledger, daily_limit=daily_limit)
    return service, fake, ledger


def make_client(monkeypatch, *, daily_limit=DAILY_LIMIT):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = FakeModeModel(RESULTS)
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, ledger, daily_limit=daily_limit
    )
    return TestClient(app), fake, ledger


def with_tier(request, tier):
    body = copy.deepcopy(request)
    if tier is not _MISSING:
        body["user_tier"] = tier
    return body


async def assist_n(service, body, count):
    answers = []
    for _ in range(count):
        answers.append(
            await asyncio.wait_for(
                service.assist(copy.deepcopy(body)), timeout=TIMEOUT_SECONDS
            )
        )
    return answers


@pytest.mark.parametrize("mode", list(REQUESTS))
@pytest.mark.parametrize("tier", ["free", "plus", "pro", "max", "admin"])
def test_validate_accepts_known_tier_in_every_mode(mode, tier):
    normalized = validate_lovetree_input(with_tier(REQUESTS[mode], tier))
    assert normalized["user_tier"] == tier


@pytest.mark.parametrize("mode", list(REQUESTS))
def test_validate_without_tier_keeps_field_absent(mode):
    normalized = validate_lovetree_input(copy.deepcopy(REQUESTS[mode]))
    assert "user_tier" not in normalized


@pytest.mark.parametrize("mode", list(REQUESTS))
@pytest.mark.parametrize(
    "tier", ["gold", "MAX", "", " premium ", 123, 0, None, True, ["max"], {"grade": "max"}]
)
def test_validate_unknown_tier_values_read_as_free(mode, tier):
    normalized = validate_lovetree_input(with_tier(REQUESTS[mode], tier))
    assert normalized["user_tier"] == "free"


@pytest.mark.parametrize("mode", list(REQUESTS))
@pytest.mark.parametrize("tier", ["free", "gold", _MISSING], ids=["free", "unknown", "absent"])
async def test_free_absent_and_unknown_tiers_limited_at_daily_limit(mode, tier):
    service, fake, ledger = make_service()
    answers = await assist_n(service, with_tier(REQUESTS[mode], tier), DAILY_LIMIT + 1)
    assert [answer["status"] for answer in answers[:DAILY_LIMIT]] == ["ok"] * DAILY_LIMIT
    assert answers[DAILY_LIMIT]["status"] == "limited"
    assert len(fake.calls) == DAILY_LIMIT
    assert ledger.usage  # free counting still reserves against the daily counter


@pytest.mark.parametrize("mode", list(REQUESTS))
@pytest.mark.parametrize("tier", ["plus", "pro", "max", "admin"])
async def test_paid_and_admin_tiers_skip_the_daily_count(mode, tier):
    service, fake, ledger = make_service()
    answers = await assist_n(service, with_tier(REQUESTS[mode], tier), DAILY_LIMIT + 1)
    assert [answer["status"] for answer in answers] == ["ok"] * (DAILY_LIMIT + 1)
    assert len(fake.calls) == DAILY_LIMIT + 1
    assert ledger.usage == {}


@pytest.mark.parametrize("mode", list(REQUESTS))
async def test_tier_never_reaches_prompt_response_or_ledger(mode):
    service, fake, ledger = make_service()
    answer = await asyncio.wait_for(
        service.assist(with_tier(REQUESTS[mode], "admin")), timeout=TIMEOUT_SECONDS
    )
    assert answer["status"] == "ok"
    prompt_text = "\n".join(call["system"] + call["user"] for call in fake.calls)
    assert "user_tier" not in prompt_text
    assert "admin" not in prompt_text
    answer_text = json.dumps(answer, ensure_ascii=False)
    assert "user_tier" not in answer_text
    assert "admin" not in answer_text
    assert "user_tier" not in str(ledger.rows)
    assert "admin" not in str(ledger.rows)


def test_route_accepts_user_tier_in_every_mode(monkeypatch):
    client, _fake, ledger = make_client(monkeypatch)
    for mode, request in REQUESTS.items():
        response = client.post(
            f"{PATH}?format=json", json=with_tier(request, "max"), headers=AUTH
        )
        assert response.status_code == 200, mode
        assert response.json()["status"] == "ok", mode
    assert ledger.usage == {}
