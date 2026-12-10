"""#9723 lovetree_assistant JSON lanes (tree_tidy, intro). Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import lovetree_assistant as contract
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
        "draft": {
            "title": "지금 제목",
            "tags": ["기존 태그"],
            "memo": "대화 본문 저장 금지 표시 memo-9723",
            "tree_id": "tree-known",
        },
        "trees": [
            {"id": "tree-known", "name": "우리 나무", "tags": ["노래", "봄"], "moment_count": 4},
        ],
    },
    "messages": [{"role": "user", "content": "대화 본문 저장 금지 표시 message-9723"}],
    "user_hash": USER_HASH,
}
GOOD_CAPTURE = {
    "text": "영상의 분위기를 살려 제목을 짧게 다듬었어요. 원하는 칸만 검토하고 적용해 주세요.",
    "proposals": {"title": "봄날의 작은 공연", "tags": ["노래", "봄"], "tree_id": "tree-known"},
}
TIDY_REQUEST = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "moments": [
            {
                "id": "moment-1",
                "title": "봄 공연",
                "note": "순간 메모 sentinel-tidy-note-1",
                "emotion": "기쁨",
                "date": "2026-04-01",
                "video_title": "영상 제목",
                "channel": "영상 채널",
                "tags": ["기존"],
            },
            {"id": "moment-2", "title": "겨울 연습", "note": "다른 메모", "tags": []},
        ],
        "vocab": ["봄", "노래", "공연"],
        "limits": {"max_tags_per_moment": 5, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
GOOD_TIDY = {
    "tag_proposals": [
        {"moment_id": "moment-1", "tags": ["봄", "노래", "제안태그-sentinel-tidy-tag"]},
        {"moment_id": "moment-2", "tags": ["공연"]},
    ]
}
INTRO_REQUEST = {
    "mode": "intro",
    "intro": {
        "kinds": ["tree_intro", "book_opening", "share_line"],
        "tree": {
            "id": "tree-known",
            "name": "우리 나무",
            "moment_count": 7,
            "top_tags": ["봄", "노래"],
        },
        "moments": [
            {
                "id": "moment-1",
                "title": "봄 공연",
                "note": "순간 메모 sentinel-intro-note-1",
                "date": "2026-04-01",
                "tags": ["봄"],
            },
        ],
    },
    "user_hash": USER_HASH,
}
GOOD_INTRO = {
    "blurb_proposals": [
        {"kind": "tree_intro", "text": "우리 나무는 봄의 순간들을 모아 둔 작은 숲이에요."},
        {"kind": "book_opening", "text": "이 책은 한 나무 아래 모인 순간들의 기록입니다."},
        {"kind": "share_line", "text": "소개글 sentinel-intro-text 한 줄"},
    ]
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
        results or {"capture": GOOD_CAPTURE, "tree_tidy": GOOD_TIDY, "intro": GOOD_INTRO}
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


def install_rank_walk(monkeypatch):
    import app.pilot.router_core as router_core

    def fake_resolve(model_id, product_tier="free"):
        return _decision("free-primary-placeholder", ["free-fallback-placeholder"])

    monkeypatch.setattr(router_core, "resolve_manual_route", fake_resolve)
    monkeypatch.setattr(
        tier_fallback, "effective_tier_default", lambda: "free-primary-placeholder"
    )


def test_tidy_ok_returns_tag_proposals_as_one_shot_json(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    # No format parameter: the JSON lanes never stream.
    response = post(client, TIDY_REQUEST)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok", "tag_proposals": GOOD_TIDY["tag_proposals"]}
    assert len(fake.calls) == 1
    prompt = fake.calls[0]
    assert USER_HASH not in prompt["system"] + prompt["user"]
    context = json.loads(prompt["user"])
    assert "user_hash" not in context
    assert context["mode"] == "tree_tidy"
    assert context["tidy"] == validate_lovetree_input(TIDY_REQUEST)["tidy"]


def test_intro_ok_returns_blurb_proposals_for_each_requested_kind(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    response = post(client, INTRO_REQUEST)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok", "blurb_proposals": GOOD_INTRO["blurb_proposals"]}
    context = json.loads(fake.calls[0]["user"])
    assert "user_hash" not in context
    assert context["mode"] == "intro"


def test_tidy_unknown_moment_id_is_removed_and_partial(monkeypatch):
    foreign = {
        "tag_proposals": [
            {"moment_id": "moment-1", "tags": ["봄"]},
            {"moment_id": "moment-not-in-request", "tags": ["남의 태그"]},
        ]
    }
    client, _, _ = make_client(monkeypatch, {"tree_tidy": foreign})
    response = post(client, TIDY_REQUEST)
    assert response.json() == {
        "status": "partial",
        "tag_proposals": [{"moment_id": "moment-1", "tags": ["봄"]}],
    }
    assert "moment-not-in-request" not in response.text
    assert "남의 태그" not in response.text


def test_tidy_moment_filter_mutation_is_caught(monkeypatch):
    raw = {"tag_proposals": [{"moment_id": "moment-not-in-request", "tags": ["x"]}]}
    request = validate_lovetree_input(TIDY_REQUEST)
    assert contract.validate_tidy_model_answer(raw, request)["tag_proposals"] == []
    original = contract.validate_tidy_model_answer

    def no_filter(candidate, req):
        answer = original(candidate, req)
        answer["tag_proposals"] = candidate["tag_proposals"]
        return answer

    monkeypatch.setattr(contract, "validate_tidy_model_answer", no_filter)
    mutated = contract.validate_tidy_model_answer(raw, request)
    with pytest.raises(AssertionError):
        assert mutated["tag_proposals"] == []


def test_tidy_tags_are_bounded_by_count_length_and_duplicates(monkeypatch):
    overlong = "x" * 25
    raw = {
        "tag_proposals": [
            {
                "moment_id": "moment-1",
                "tags": ["봄", "노래", overlong, " 봄 ", " ", "공연", "연습", "겨울", "바다"],
            }
        ]
    }
    client, _, _ = make_client(monkeypatch, {"tree_tidy": raw})
    response = post(client, TIDY_REQUEST)
    assert response.json() == {
        "status": "partial",
        "tag_proposals": [
            {"moment_id": "moment-1", "tags": ["봄", "노래", "공연", "연습", "겨울"]}
        ],
    }


def test_tidy_requested_limits_tighten_the_output_bounds(monkeypatch):
    body = copy.deepcopy(TIDY_REQUEST)
    body["tidy"]["limits"] = {"max_tags_per_moment": 2, "tag_max_chars": 3}
    raw = {
        "tag_proposals": [
            {"moment_id": "moment-1", "tags": ["봄날여름", "노래", "공연", "겨울"]}
        ]
    }
    client, _, _ = make_client(monkeypatch, {"tree_tidy": raw})
    response = post(client, body)
    assert response.json() == {
        "status": "partial",
        "tag_proposals": [{"moment_id": "moment-1", "tags": ["노래", "공연"]}],
    }


def test_tidy_moments_without_proposals_are_omitted_not_partial(monkeypatch):
    raw = {"tag_proposals": [{"moment_id": "moment-2", "tags": ["겨울"]}]}
    client, _, _ = make_client(monkeypatch, {"tree_tidy": raw})
    response = post(client, TIDY_REQUEST)
    assert response.json() == {
        "status": "ok",
        "tag_proposals": [{"moment_id": "moment-2", "tags": ["겨울"]}],
    }


def test_intro_overlong_blurbs_are_cut_at_their_kind_caps(monkeypatch):
    raw = {
        "blurb_proposals": [
            {"kind": "tree_intro", "text": "가" * 301},
            {"kind": "book_opening", "text": "나" * 601},
            {"kind": "share_line", "text": "다" * 100},
        ]
    }
    client, _, _ = make_client(monkeypatch, {"intro": raw})
    response = post(client, INTRO_REQUEST)
    payload = response.json()
    assert payload["status"] == "partial"
    assert payload["blurb_proposals"] == [
        {"kind": "tree_intro", "text": "가" * 300},
        {"kind": "book_opening", "text": "나" * 600},
        {"kind": "share_line", "text": "다" * 80},
    ]


def test_intro_unrequested_kind_is_removed_and_missing_kind_is_partial(monkeypatch):
    body = copy.deepcopy(INTRO_REQUEST)
    body["intro"]["kinds"] = ["tree_intro", "share_line"]
    raw = {
        "blurb_proposals": [
            {"kind": "tree_intro", "text": "나무 소개"},
            {"kind": "book_opening", "text": "요청에 없는 종류"},
            {"kind": "tree_intro", "text": "중복 제안"},
        ]
    }
    client, _, _ = make_client(monkeypatch, {"intro": raw})
    payload = post(client, body).json()
    assert payload == {
        "status": "partial",
        "blurb_proposals": [{"kind": "tree_intro", "text": "나무 소개"}],
    }


def test_intro_without_any_valid_blurb_is_unavailable(monkeypatch):
    raw = {"blurb_proposals": [{"kind": "tree_intro", "text": "   "}]}
    client, _, _ = make_client(monkeypatch, {"intro": raw})
    assert post(client, INTRO_REQUEST).json() == {
        "status": "unavailable", "blurb_proposals": []
    }


@pytest.mark.parametrize(
    "mode,body",
    [
        ("tree_tidy", TIDY_REQUEST),
        ("intro", INTRO_REQUEST),
    ],
)
def test_wrong_shape_model_reply_is_unavailable(monkeypatch, mode, body):
    wrong = GOOD_CAPTURE if mode == "tree_tidy" else "not json at all"
    client, _, _ = make_client(monkeypatch, {mode: wrong})
    payload = post(client, body).json()
    expected_key = "tag_proposals" if mode == "tree_tidy" else "blurb_proposals"
    assert payload == {"status": "unavailable", expected_key: []}


_SENTINEL = "sentinel-9723-value"


def _tidy_case(mutator):
    body = copy.deepcopy(TIDY_REQUEST)
    mutator(body)
    return body


def _intro_case(mutator):
    body = copy.deepcopy(INTRO_REQUEST)
    mutator(body)
    return body


def _field_error_cases():
    s = _SENTINEL
    return [
        (_tidy_case(lambda b: b["tidy"].__setitem__("moments", [
            {"id": f"moment-{i}", "title": "제목", "note": "", "tags": []}
            for i in range(41)])), "tidy.moments", "too_many", s, "tidy-moments-too-many"),
        (_tidy_case(lambda b: b["tidy"]["moments"][0].__setitem__("title", s + "가" * 101)),
         "tidy.moments[0].title", "too_long", s, "tidy-title-too-long"),
        (_tidy_case(lambda b: b["tidy"]["moments"][0].__setitem__("note", s + "가" * 301)),
         "tidy.moments[0].note", "too_long", s, "tidy-note-too-long"),
        (_tidy_case(lambda b: b["tidy"]["moments"][1].__setitem__(
            "id", b["tidy"]["moments"][0]["id"])),
         "tidy.moments[1].id", "invalid_value", s, "tidy-moment-id-duplicate"),
        (_tidy_case(lambda b: b["tidy"]["moments"][0].__setitem__("extra", s)),
         "tidy.moments[0].extra", "unknown_field", s, "tidy-moment-unknown"),
        (_tidy_case(lambda b: b["tidy"].__setitem__("vocab", [f"단어{i}" for i in range(31)])),
         "tidy.vocab", "too_many", s, "tidy-vocab-too-many"),
        (_tidy_case(lambda b: b["tidy"]["limits"].__setitem__("max_tags_per_moment", 0)),
         "tidy.limits.max_tags_per_moment", "invalid_value", s, "tidy-limit-zero"),
        (_tidy_case(lambda b: b["tidy"]["limits"].__setitem__("tag_max_chars", True)),
         "tidy.limits.tag_max_chars", "invalid_type", s, "tidy-limit-bool"),
        (_tidy_case(lambda b: b["tidy"]["limits"].__delitem__("tag_max_chars")),
         "tidy.limits.tag_max_chars", "missing", s, "tidy-limit-missing"),
        (_tidy_case(lambda b: b["tidy"]["tree"].__setitem__("id", "bad id " + s)),
         "tidy.tree.id", "invalid_value", s, "tidy-tree-id-pattern"),
        (_tidy_case(lambda b: b["tidy"]["moments"][0].__setitem__("email", s)),
         "tidy.moments[0].email", "private_field", s, "tidy-private-nested"),
        (_intro_case(lambda b: b["intro"].__setitem__("kinds", [])),
         "intro.kinds", "invalid_value", s, "intro-kinds-empty"),
        (_intro_case(lambda b: b["intro"].__setitem__(
            "kinds", ["tree_intro", "book_opening", "share_line", "tree_intro"])),
         "intro.kinds", "too_many", s, "intro-kinds-too-many"),
        (_intro_case(lambda b: b["intro"].__setitem__("kinds", ["bogus-" + s])),
         "intro.kinds[0]", "invalid_value", s, "intro-kind-bogus"),
        (_intro_case(lambda b: b["intro"].__setitem__("kinds", ["share_line", "share_line"])),
         "intro.kinds[1]", "invalid_value", s, "intro-kind-duplicate"),
        (_intro_case(lambda b: b["intro"]["tree"].__setitem__(
            "top_tags", [f"단어{i}" for i in range(11)])),
         "intro.tree.top_tags", "too_many", s, "intro-top-tags-too-many"),
        (_intro_case(lambda b: b["intro"].__setitem__("moments", [
            {"id": f"moment-{i}", "title": "제목", "note": "", "tags": []}
            for i in range(21)])), "intro.moments", "too_many", s, "intro-moments-too-many"),
        (_intro_case(lambda b: b["intro"]["moments"][0].__setitem__("note", s + "가" * 301)),
         "intro.moments[0].note", "too_long", s, "intro-note-too-long"),
        (_intro_case(lambda b: b["intro"].__setitem__("extra", s)),
         "intro.extra", "unknown_field", s, "intro-unknown"),
    ]


@pytest.mark.parametrize(
    "body,field,reason,leak",
    [pytest.param(body, field, reason, leak, id=case_id)
     for body, field, reason, leak, case_id in _field_error_cases()],
)
def test_json_lane_field_errors_name_field_and_reason_without_values(body, field, reason, leak):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(body)
    exc = caught.value
    assert (exc.field, exc.reason) == (field, reason)
    assert leak not in str(exc)
    assert leak not in (exc.field or "")
    assert _SENTINEL not in str(exc)


def test_route_400_details_for_a_new_mode_failure(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    body = _tidy_case(lambda b: b["tidy"]["moments"][0].__setitem__("title", _SENTINEL + "가" * 101))
    response = post(client, body)
    assert response.status_code == 400
    assert response.json() == {
        "error": {
            "code": "lovetree_request_invalid",
            "message": "입력 형식이 올바르지 않습니다.",
            "details": [{"field": "tidy.moments[0].title", "reason": "too_long"}],
        }
    }
    assert _SENTINEL not in response.text
    assert fake.calls == []


def test_daily_limit_is_shared_across_all_three_modes(monkeypatch):
    client, fake, ledger = make_client(monkeypatch, daily_limit=2)
    assert post(client, CAPTURE_REQUEST, one_shot=True).json()["status"] == "ok"
    assert post(client, TIDY_REQUEST).json()["status"] == "ok"
    limited = post(client, INTRO_REQUEST)
    assert limited.json() == {"status": "limited", "blurb_proposals": []}
    assert len(fake.calls) == 2
    assert [row["feature"] for row in ledger.rows] == ["capture", "tree_tidy", "intro"]
    assert [row["status"] for row in ledger.rows] == ["ok", "ok", "limited"]


def test_ledger_rows_carry_feature_only_metadata(monkeypatch):
    client, _, ledger = make_client(monkeypatch)
    post(client, CAPTURE_REQUEST, one_shot=True)
    post(client, TIDY_REQUEST)
    post(client, INTRO_REQUEST)
    assert [row["feature"] for row in ledger.rows] == ["capture", "tree_tidy", "intro"]
    for row in ledger.rows:
        assert set(row) == {
            "app_id", "task", "feature", "elapsed_ms", "rank", "status", "char_count"
        }
    assert ledger.rows[0]["char_count"] == len(GOOD_CAPTURE["text"])
    assert ledger.rows[1]["char_count"] == sum(
        len(tag) for proposal in GOOD_TIDY["tag_proposals"] for tag in proposal["tags"]
    )
    assert ledger.rows[2]["char_count"] == sum(
        len(proposal["text"]) for proposal in GOOD_INTRO["blurb_proposals"]
    )
    serialized = json.dumps(ledger.rows, ensure_ascii=False)
    for marker in (
        "sentinel-tidy-note-1", "sentinel-intro-note-1",
        "sentinel-tidy-tag", "sentinel-intro-text",
        "memo-9723", "message-9723",
    ):
        assert marker not in serialized


def test_d1_store_records_feature_without_content_columns(tmp_path):
    path = tmp_path / "assistant-9723.sqlite3"
    binding = SqliteLedger(path)
    binding.apply_migrations()
    store = D1LovetreeStore(binding)
    fake = FakeModeModel({"tree_tidy": GOOD_TIDY, "intro": GOOD_INTRO})
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, store, day_factory=lambda: "2026-12-10")

    async def run():
        await service.assist(TIDY_REQUEST)
        await service.assist(INTRO_REQUEST)

    asyncio.run(run())
    connection = binding.connect()
    columns = {row[1] for row in connection.execute("PRAGMA table_info(lovetree_assistant_calls)")}
    assert columns == {
        "id", "app_id", "task", "feature", "elapsed_ms", "rank", "status",
        "char_count", "recorded_at",
    }
    rows = connection.execute(
        "SELECT feature,status,char_count FROM lovetree_assistant_calls ORDER BY id"
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("tree_tidy", "ok", sum(
            len(tag) for p in GOOD_TIDY["tag_proposals"] for tag in p["tags"])),
        ("intro", "ok", sum(len(p["text"]) for p in GOOD_INTRO["blurb_proposals"])),
    ]
    raw = path.read_bytes()
    for marker in (b"sentinel-tidy-note-1", b"sentinel-intro-note-1",
                   b"sentinel-tidy-tag", b"sentinel-intro-text"):
        assert marker not in raw
    binding.close()


def test_json_lane_budget_exhaustion_is_unavailable(monkeypatch):
    install_rank_walk(monkeypatch)

    def slow_call(**kwargs):
        return _ok_stream(json.dumps(GOOD_TIDY, ensure_ascii=False), delay=0.05)

    client_model = FormalFreeLovetreeClient(
        caller=slow_call, lane="json",
        first_byte_seconds=0.01, attempt_seconds=0.03, budget_seconds=0.045,
    )
    fake = FakeModeModel({"tree_tidy": GOOD_TIDY})
    model = LovetreeAssistantModel(
        fake.complete, rank_source=fake,
        json_complete=client_model.complete, json_rank_source=client_model,
    )
    service = LovetreeAssistantService(model, InMemoryLovetreeLedger())
    answer = asyncio.run(service.assist(TIDY_REQUEST))
    assert answer == {"status": "unavailable", "tag_proposals": []}
    assert client_model.last_attempts
    assert all(row["outcome"] == "timeout" for row in client_model.last_attempts)
    assert contract.LOVETREE_JSON_BUDGET_SECONDS == 60
    assert contract.LOVETREE_BUDGET_SECONDS == 40


def test_capture_json_and_sse_shapes_are_unchanged(monkeypatch):
    client, _, _ = make_client(monkeypatch)
    one_shot = post(client, CAPTURE_REQUEST, one_shot=True)
    assert one_shot.status_code == 200
    assert one_shot.headers["content-type"].startswith("application/json")
    assert one_shot.json() == {
        "text": GOOD_CAPTURE["text"],
        "status": "ok",
        "rank": 1,
        "elapsed_ms": one_shot.json()["elapsed_ms"],
        "proposals": GOOD_CAPTURE["proposals"],
    }
    streamed = post(client, CAPTURE_REQUEST)
    assert streamed.headers["content-type"].startswith("text/event-stream")
    frames = [frame for frame in streamed.text.split("\n\n") if frame.startswith("event: ")]
    events = []
    for frame in frames:
        lines = frame.splitlines()
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    deltas = [payload["delta"] for name, payload in events if name == "delta"]
    assert "".join(deltas) == GOOD_CAPTURE["text"]
    assert events[-1][0] == "complete"
    complete = events[-1][1]
    assert set(complete) == {"status", "rank", "elapsed_ms", "proposals"}
    assert complete["status"] == "ok"
    assert complete["rank"] == 1
    assert complete["proposals"] == GOOD_CAPTURE["proposals"]
