"""#9736 lovetree_assistant import_sort lane. Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeRequestError,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import (
    D1LovetreeStore,
    FormalFreeLovetreeClient,
)
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "a" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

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
GOOD_CAPTURE = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요.",
    "proposals": {"title": "봄날의 작은 공연", "tags": ["노래", "봄"], "tree_id": "tree-known"},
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
GOOD_TIDY = {"tag_proposals": [{"moment_id": "moment-1", "tags": ["봄", "노래"]}]}
INTRO_REQUEST = {
    "mode": "intro",
    "intro": {
        "kinds": ["tree_intro"],
        "tree": {"id": "tree-known", "name": "우리 나무", "moment_count": 7, "top_tags": ["봄", "노래"]},
        "moments": [{"id": "moment-1", "title": "봄 공연", "note": "메모", "tags": ["봄"]}],
    },
    "user_hash": USER_HASH,
}
GOOD_INTRO = {"blurb_proposals": [{"kind": "tree_intro", "text": "우리 나무는 봄의 순간들을 모아 둔 작은 숲이에요."}]}

IMPORT_REQUEST = {
    "mode": "import_sort",
    "import": {
        "items": [
            {
                "key": "video-1",
                "title": "봄 공연 영상 sentinel-import-title",
                "channel": "공개 채널",
                "folder": "저장 폴더",
            },
            {"key": "video-2", "title": "겨울 연습 영상"},
            {"key": "video-3", "title": "바다 여행 영상", "folder": "여행"},
        ],
        "existing_trees": [
            {"id": "tree-known", "name": "우리 나무", "top_tags": ["봄", "노래"]},
        ],
        "instruction": "공연 영상은 한 나무에 모아 sentinel-import-instruction",
        "previous": {
            "trees": [
                {"name": "이전 나무", "branches": [{"name": "이전 가지", "keys": ["video-1"]}]},
            ],
        },
    },
    "user_hash": USER_HASH,
}
GOOD_IMPORT = {
    "trees": [
        {"name": "공연 나무", "branches": [{"name": "무대", "keys": ["video-1", "video-2"]}]},
        {"name": "여행 나무", "branches": [{"name": "바다", "keys": ["video-3"]}]},
    ],
    "tag_suggestions": {"video-1": ["공연", "봄 sentinel-import-tag"]},
    "suggested_per_tree": {"공연 나무": "공연 영상 두 개를 모았어요"},
    "message": "공연 영상은 한 나무로 모았어요.",
}
UNAVAILABLE_IMPORT = {
    "status": "unavailable",
    "trees": [],
    "message": "지금은 정리안을 만들 수 없습니다. 잠시 후 다시 시도해 주세요.",
}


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


def make_client(monkeypatch, results=None, *, daily_limit=20):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = FakeModeModel(
        results
        or {
            "capture": GOOD_CAPTURE,
            "tree_tidy": GOOD_TIDY,
            "intro": GOOD_INTRO,
            "import_sort": GOOD_IMPORT,
        }
    )
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, ledger, daily_limit=daily_limit
    )
    return TestClient(app), fake, ledger


def post(client, body, *, one_shot=False):
    suffix = "?format=json" if one_shot else ""
    return client.post(f"{PATH}{suffix}", json=body, headers=AUTH)


def _all_keys(trees):
    return [key for tree in trees for branch in tree["branches"] for key in branch["keys"]]


def _char_count(payload):
    total = len(payload["message"])
    total += sum(len(tree["name"]) for tree in payload["trees"])
    total += sum(
        len(branch["name"])
        for tree in payload["trees"]
        for branch in tree["branches"]
    )
    total += sum(
        len(tag)
        for tags in payload.get("tag_suggestions", {}).values()
        for tag in tags
    )
    return total


def test_import_ok_returns_trees_as_one_shot_json(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    response = post(client, IMPORT_REQUEST)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok", **GOOD_IMPORT}
    assert len(fake.calls) == 1
    prompt = fake.calls[0]
    assert USER_HASH not in prompt["system"] + prompt["user"]
    context = json.loads(prompt["user"])
    assert "user_hash" not in context
    assert context["mode"] == "import_sort"
    assert context["import"] == validate_lovetree_input(IMPORT_REQUEST)["import"]


def test_import_previous_and_instruction_reach_the_prompt(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    assert post(client, IMPORT_REQUEST).json()["status"] == "ok"
    context = json.loads(fake.calls[0]["user"])
    assert context["import"]["instruction"] == "공연 영상은 한 나무에 모아 sentinel-import-instruction"
    assert context["import"]["previous"] == IMPORT_REQUEST["import"]["previous"]


def test_import_unknown_key_is_dropped_and_counted(monkeypatch):
    raw = copy.deepcopy(GOOD_IMPORT)
    raw["trees"].append(
        {"name": "남의 나무", "branches": [{"name": "남의 가지", "keys": ["video-outside"]}]}
    )
    client, _, _ = make_client(monkeypatch, {"import_sort": raw})
    response = post(client, IMPORT_REQUEST)
    payload = response.json()
    assert payload["status"] == "partial"
    assert payload["trees"] == GOOD_IMPORT["trees"]
    assert payload["repaired"] == {
        "dropped_unknown": 1,
        "deduplicated": 0,
        "moved_to_other": 0,
        "truncated_names": 0,
        "merged_trees": 0,
    }
    assert "video-outside" not in response.text
    assert "남의 가지" not in response.text


def test_import_duplicate_key_keeps_first_and_counts(monkeypatch):
    raw = copy.deepcopy(GOOD_IMPORT)
    raw["trees"][1]["branches"][0]["keys"].append("video-1")
    client, _, _ = make_client(monkeypatch, {"import_sort": raw})
    payload = post(client, IMPORT_REQUEST).json()
    assert payload["status"] == "partial"
    assert payload["trees"] == GOOD_IMPORT["trees"]
    assert payload["repaired"]["deduplicated"] == 1
    assert _all_keys(payload["trees"]) == ["video-1", "video-2", "video-3"]


def test_import_missing_key_moves_to_other_tree(monkeypatch):
    raw = copy.deepcopy(GOOD_IMPORT)
    raw["trees"][1]["branches"][0]["keys"] = []
    client, _, _ = make_client(monkeypatch, {"import_sort": raw})
    payload = post(client, IMPORT_REQUEST).json()
    assert payload["status"] == "partial"
    assert payload["trees"] == [
        GOOD_IMPORT["trees"][0],
        {"name": "기타", "branches": [{"name": "기타", "keys": ["video-3"]}]},
    ]
    assert payload["repaired"]["moved_to_other"] == 1


def test_import_missing_key_joins_an_existing_other_tree(monkeypatch):
    raw = {
        "trees": [
            {"name": "기타", "branches": [{"name": "직접 넣음", "keys": ["video-1"]}]},
            {"name": "공연 나무", "branches": [{"name": "무대", "keys": ["video-2"]}]},
        ],
        "message": "정리했어요.",
    }
    client, _, _ = make_client(monkeypatch, {"import_sort": raw})
    payload = post(client, IMPORT_REQUEST).json()
    assert payload["status"] == "partial"
    assert payload["trees"][0] == {
        "name": "기타",
        "branches": [
            {"name": "직접 넣음", "keys": ["video-1"]},
            {"name": "기타", "keys": ["video-3"]},
        ],
    }
    assert payload["repaired"]["moved_to_other"] == 1


def test_import_caps_tree_count_and_name_lengths(monkeypatch):
    items = [{"key": f"video-{index}", "title": f"영상 {index}"} for index in range(1, 26)]
    body = copy.deepcopy(IMPORT_REQUEST)
    body["import"]["items"] = items
    raw = {
        "trees": [
            {
                "name": "가" * 50,
                "branches": [{"name": ("나" * 45 if index == 1 else f"가지{index}"),
                              "keys": [f"video-{index}"]}],
            }
            for index in range(1, 26)
        ],
        "message": "많이 나눴어요.",
    }
    client, _, _ = make_client(monkeypatch, {"import_sort": raw})
    payload = post(client, body).json()
    assert payload["status"] == "partial"
    assert len(payload["trees"]) == 20
    assert all(len(tree["name"]) <= 40 for tree in payload["trees"])
    assert all(
        len(branch["name"]) <= 40
        for tree in payload["trees"]
        for branch in tree["branches"]
    )
    assert sorted(_all_keys(payload["trees"])) == sorted(
        item["key"] for item in items
    )
    assert payload["repaired"]["truncated_names"] == 26
    assert payload["repaired"]["merged_trees"] == 5
    assert payload["repaired"]["moved_to_other"] == 0


_SENTINEL = "sentinel-9736-value"


def _import_case(mutator):
    body = copy.deepcopy(IMPORT_REQUEST)
    mutator(body)
    return body


def _field_error_cases():
    s = _SENTINEL
    return [
        (_import_case(lambda b: b["import"].__setitem__(
            "items", [{"key": f"video-{i}", "title": "제목"} for i in range(201)])),
         "import.items", "too_many", "import-items-too-many"),
        (_import_case(lambda b: b["import"]["items"][1].__setitem__(
            "key", b["import"]["items"][0]["key"])),
         "import.items[1].key", "invalid_value", "import-key-duplicate"),
        (_import_case(lambda b: b["import"]["items"][0].__setitem__(
            "title", s + "가" * 201)),
         "import.items[0].title", "too_long", "import-title-too-long"),
        (_import_case(lambda b: b["import"]["items"][0].__setitem__("extra", s)),
         "import.items[0].extra", "unknown_field", "import-item-unknown"),
        (_import_case(lambda b: b["import"].__setitem__(
            "existing_trees", [
                {"id": f"tree-{i}", "name": "나무", "top_tags": []} for i in range(21)])),
         "import.existing_trees", "too_many", "import-trees-too-many"),
        (_import_case(lambda b: b["import"]["existing_trees"][0].__setitem__(
            "top_tags", [f"단어{i}" for i in range(11)])),
         "import.existing_trees[0].top_tags", "too_many", "import-top-tags-too-many"),
        (_import_case(lambda b: b["import"].__setitem__("instruction", s + "가" * 1001)),
         "import.instruction", "too_long", "import-instruction-too-long"),
        (_import_case(lambda b: b["import"]["previous"].__setitem__(
            "trees", [{"name": "나무", "branches": []} for _ in range(21)])),
         "import.previous.trees", "too_many", "import-previous-too-many"),
        (_import_case(lambda b: b["import"].__delitem__("items")),
         "import.items", "missing", "import-items-missing"),
        (_import_case(lambda b: b["import"]["items"][0].__setitem__("email", s)),
         "import.items[0].email", "private_field", "import-private-nested"),
    ]


@pytest.mark.parametrize(
    "body,field,reason",
    [pytest.param(body, field, reason, id=case_id)
     for body, field, reason, case_id in _field_error_cases()],
)
def test_import_field_errors_name_field_and_reason_without_values(body, field, reason):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(body)
    exc = caught.value
    assert (exc.field, exc.reason) == (field, reason)
    assert _SENTINEL not in str(exc)
    assert _SENTINEL not in (exc.field or "")


def test_import_route_400_details(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    body = _import_case(
        lambda b: b["import"]["items"][0].__setitem__("title", _SENTINEL + "가" * 201)
    )
    response = post(client, body)
    assert response.status_code == 400
    assert response.json() == {
        "error": {
            "code": "lovetree_request_invalid",
            "message": "입력 형식이 올바르지 않습니다.",
            "details": [{"field": "import.items[0].title", "reason": "too_long"}],
        }
    }
    assert _SENTINEL not in response.text
    assert fake.calls == []


def test_daily_limit_is_shared_across_all_four_modes(monkeypatch):
    client, fake, ledger = make_client(monkeypatch, daily_limit=3)
    assert post(client, CAPTURE_REQUEST, one_shot=True).json()["status"] == "ok"
    assert post(client, TIDY_REQUEST).json()["status"] == "ok"
    assert post(client, INTRO_REQUEST).json()["status"] == "ok"
    limited = post(client, IMPORT_REQUEST)
    assert limited.json() == {
        "status": "limited",
        "trees": [],
        "message": "오늘은 여기까지예요.",
    }
    assert len(fake.calls) == 3
    assert [row["feature"] for row in ledger.rows] == [
        "capture", "tree_tidy", "intro", "import_sort",
    ]
    assert [row["status"] for row in ledger.rows] == ["ok", "ok", "ok", "limited"]


def test_import_ledger_row_is_feature_only_metadata(monkeypatch):
    client, _, ledger = make_client(monkeypatch)
    response = post(client, IMPORT_REQUEST)
    assert response.json()["status"] == "ok"
    row = ledger.rows[-1]
    assert row["feature"] == "import_sort"
    assert row["status"] == "ok"
    assert row["char_count"] == _char_count(response.json())
    assert set(row) == {
        "app_id", "task", "feature", "elapsed_ms", "rank", "status", "char_count",
    }
    serialized = json.dumps(ledger.rows, ensure_ascii=False)
    for marker in (
        "sentinel-import-title", "sentinel-import-instruction", "sentinel-import-tag",
    ):
        assert marker not in serialized


def test_d1_store_records_import_sort_feature_without_content(tmp_path):
    path = tmp_path / "import-9736.sqlite3"
    binding = SqliteLedger(path)
    binding.apply_migrations()
    store = D1LovetreeStore(binding)
    fake = FakeModeModel({"import_sort": GOOD_IMPORT})
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, store, day_factory=lambda: "2026-12-10")
    answer = asyncio.run(service.assist(IMPORT_REQUEST))
    assert answer["status"] == "ok"
    rows = binding.connect().execute(
        "SELECT feature,status,char_count FROM lovetree_assistant_calls ORDER BY id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("import_sort", "ok", _char_count(GOOD_IMPORT))
    ]
    raw = path.read_bytes()
    for marker in (b"sentinel-import-title", b"sentinel-import-instruction",
                   b"sentinel-import-tag"):
        assert marker not in raw
    binding.close()


def _ok_stream(text: str, delay: float = 0.0):
    from app.pilot.stream_types import StreamEvent

    async def gen():
        if delay:
            await asyncio.sleep(delay)
        midpoint = max(1, len(text) // 2)
        yield StreamEvent(delta_content=text[:midpoint])
        yield StreamEvent(delta_content=text[midpoint:])
        yield StreamEvent(done=True)

    return gen()


def _decision(primary_id, fallback_ids):
    return RouteDecision(
        route_mode="manual",
        selected_provider="fake-provider",
        selected_model=primary_id,
        selected_upstream_model=f"up-{primary_id}",
        selected_route_id=f"platform:{primary_id}",
        reason_codes=["manual_selection"],
        fallback_allowed=bool(fallback_ids),
        eligible_fallback=[
            {
                "model_id": fallback,
                "upstream_model": f"up-{fallback}",
                "provider": "fake-provider",
                "platform_provider_id": "fake-provider",
                "route_id": f"platform:{fallback}",
                "reason": "owner_selected_tier_fallback",
            }
            for fallback in fallback_ids
        ],
        excluded_candidates=[],
        credential_available=True,
        credential_status="key_available",
        evidence_status="resolved_not_called",
        request_id="b14req_fake",
        provider_mode="live",
        credential_source="platform_secret",
        platform_provider_id="fake-provider",
    )


def test_import_budget_exhaustion_is_unavailable(monkeypatch):
    import app.pilot.router_core as router_core

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(
        tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder"
    )

    def slow_call(**kwargs):
        return _ok_stream(json.dumps(GOOD_IMPORT, ensure_ascii=False), delay=0.05)

    client_model = FormalFreeLovetreeClient(
        caller=slow_call, lane="json",
        first_byte_seconds=0.01, attempt_seconds=0.03, budget_seconds=0.045,
    )
    fake = FakeModeModel({"import_sort": GOOD_IMPORT})
    model = LovetreeAssistantModel(
        fake.complete, rank_source=fake,
        json_complete=client_model.complete, json_rank_source=client_model,
    )
    service = LovetreeAssistantService(model, InMemoryLovetreeLedger())
    answer = asyncio.run(service.assist(IMPORT_REQUEST))
    assert answer == UNAVAILABLE_IMPORT
    assert client_model.last_attempts
    assert all(row["outcome"] == "timeout" for row in client_model.last_attempts)


def test_import_wrong_shape_reply_is_unavailable(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"import_sort": GOOD_CAPTURE})
    assert post(client, IMPORT_REQUEST).json() == UNAVAILABLE_IMPORT
