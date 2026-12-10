"""#9723 lovetree_assistant tree_tidy/intro JSON modes. Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.local_runtime import SqliteLedger
from app.pilot import lovetree_assistant as contract
from app.pilot import lovetree_assistant_runtime as runtime
from app.pilot import tier_fallback
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeRequestError,
    validate_lovetree_input,
)
from app.pilot.lovetree_assistant_runtime import FormalFreeLovetreeClient
from app.pilot.router_core import RouteDecision
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "b" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

TIDY = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": "tree-1", "name": "우리 나무"},
        "moments": [
            {"id": "m-1", "title": "봄 산책", "note": "벚꽃 아래를 걸었다 tidy-secret-note-9723",
             "emotion": "평온", "tags": ["봄"]},
            {"id": "m-2", "title": "공연 관람", "note": "무대 조명이 화려했다"},
        ],
        "vocab": ["봄", "음악", "산책"],
        "limits": {"max_tags_per_moment": 5, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
INTRO = {
    "mode": "intro",
    "intro": {
        "kinds": ["tree_intro", "share_line"],
        "tree": {"id": "tree-1", "name": "우리 나무", "moment_count": 12,
                 "top_tags": ["봄", "음악"]},
        "moments": [
            {"id": "m-1", "title": "봄 산책", "note": "벚꽃 아래를 걸었다 intro-secret-note-9723",
             "tags": ["봄"]},
        ],
    },
    "user_hash": USER_HASH,
}
CAPTURE = {
    "mode": "capture",
    "capture": {
        "video": {"url": "https://video.invalid/watch?v=public", "id": "v1",
                  "title": "공개 영상", "channel": "공개 채널",
                  "start_seconds": 1, "end_seconds": 9},
        "draft": {"title": "초안", "tags": ["봄"], "memo": "메모", "tree_id": "tree-1"},
        "trees": [{"id": "tree-1", "name": "우리 나무", "tags": ["봄"], "moment_count": 3}],
    },
    "messages": [{"role": "user", "content": "안녕"}],
    "user_hash": USER_HASH,
}
GOOD_CAPTURE = {"text": "짧은 답변입니다.", "proposals": {"title": "새 제목"}}


class ModeFake:
    """Canned provider answering per mode named in the prompt payload."""

    def __init__(self, results):
        self.results = results
        self.calls = []
        self.last_rank = 1
        self.last_attempts = []

    async def complete(self, *, system, user):
        self.calls.append({"system": system, "user": user})
        mode = json.loads(user).get("mode", "capture")
        result = self.results[mode]
        return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)


def make_client(monkeypatch, results, *, daily_limit=20):
    monkeypatch.setenv(SCOUT_CLIENT_KEY_ENV, FAKE_SECRET)
    app = create_app()
    fake = ModeFake(results)
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, ledger, daily_limit=daily_limit)
    return TestClient(app), fake, ledger


def post(client, body, *, suffix=""):
    return client.post(f"{PATH}{suffix}", json=body, headers=AUTH)


def tidy_body(**changes):
    body = copy.deepcopy(TIDY)
    body.update(changes)
    return body


def test_tree_tidy_normal_proposals_are_ok_json(monkeypatch):
    client, _, ledger = make_client(monkeypatch, {"tree_tidy": {
        "tag_proposals": [
            {"moment_id": "m-1", "tags": ["봄산책", "벚꽃"]},
            {"moment_id": "m-2", "tags": ["공연"]},
        ]}})
    response = post(client, TIDY)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    answer = response.json()
    assert answer["status"] == "ok"
    assert answer["tag_proposals"] == [
        {"moment_id": "m-1", "tags": ["봄산책", "벚꽃"]},
        {"moment_id": "m-2", "tags": ["공연"]},
    ]
    assert set(answer) == {"status", "rank", "elapsed_ms", "tag_proposals"}
    assert ledger.rows[0]["feature"] == "tree_tidy"
    assert ledger.rows[0]["char_count"] == len("봄산책") + len("벚꽃") + len("공연")


def test_intro_normal_blurbs_are_ok_json(monkeypatch):
    client, _, ledger = make_client(monkeypatch, {"intro": {
        "blurb_proposals": [
            {"kind": "tree_intro", "text": "봄의 순간을 모은 나무입니다."},
            {"kind": "share_line", "text": "우리 나무에 놀러 오세요"},
        ]}})
    response = post(client, INTRO)
    assert response.status_code == 200
    answer = response.json()
    assert answer["status"] == "ok"
    assert [row["kind"] for row in answer["blurb_proposals"]] == ["tree_intro", "share_line"]
    assert set(answer) == {"status", "rank", "elapsed_ms", "blurb_proposals"}
    assert ledger.rows[0]["feature"] == "intro"


def test_tidy_unknown_moment_id_is_removed_as_partial(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"tree_tidy": {
        "tag_proposals": [
            {"moment_id": "m-unknown", "tags": ["없는순간"]},
            {"moment_id": "m-1", "tags": ["봄"]},
        ]}})
    answer = post(client, TIDY).json()
    assert answer["status"] == "partial"
    assert answer["tag_proposals"] == [{"moment_id": "m-1", "tags": ["봄"]}]


def test_tidy_tags_are_cut_to_char_and_count_caps(monkeypatch):
    long_tag = "가" * 30
    client, _, _ = make_client(monkeypatch, {"tree_tidy": {
        "tag_proposals": [
            {"moment_id": "m-1", "tags": [long_tag, "둘", "셋", "넷", "다섯", "여섯", "일곱"]},
            {"moment_id": "m-2", "tags": ["", 7]},
        ]}})
    answer = post(client, TIDY).json()
    assert answer["status"] == "partial"
    assert answer["tag_proposals"] == [
        {"moment_id": "m-1", "tags": ["가" * 24, "둘", "셋", "넷", "다섯"]}]


def test_intro_blurbs_are_cut_to_kind_caps_and_missing_kind_is_partial(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"intro": {
        "blurb_proposals": [
            {"kind": "tree_intro", "text": "나무" * 200},
            {"kind": "book_opening", "text": "책에서만 허용되는 종류"},
            {"kind": "share_line", "text": "가" * 90},
        ]}})
    answer = post(client, INTRO).json()
    assert answer["status"] == "partial"
    by_kind = {row["kind"]: row["text"] for row in answer["blurb_proposals"]}
    assert by_kind == {"tree_intro": "나무" * 150, "share_line": "가" * 80}


def test_intro_missing_requested_kind_is_partial(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"intro": {
        "blurb_proposals": [{"kind": "share_line", "text": "짧은 공유 문구"}]}})
    answer = post(client, INTRO).json()
    assert answer["status"] == "partial"
    assert answer["blurb_proposals"] == [{"kind": "share_line", "text": "짧은 공유 문구"}]


def _field_error(body):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(body)
    return caught.value.field, caught.value.reason


def test_tidy_field_errors_name_field_and_reason_without_values():
    sentinel = "tidy-detail-sentinel-9723"
    cases = []

    body = tidy_body()
    body["tidy"]["moments"] = [
        {"id": f"m-{i}", "title": "제목", "note": "메모"} for i in range(41)]
    cases.append((body, "tidy.moments", "too_many"))

    body = tidy_body()
    body["tidy"]["moments"][0]["title"] = sentinel + "가" * 100
    cases.append((body, "tidy.moments[0].title", "too_long"))

    body = tidy_body()
    body["tidy"]["moments"][0]["note"] = sentinel + "가" * 300
    cases.append((body, "tidy.moments[0].note", "too_long"))

    body = tidy_body()
    body["tidy"]["vocab"] = [f"단어{i}" for i in range(31)]
    cases.append((body, "tidy.vocab", "too_many"))

    body = tidy_body()
    body["tidy"]["limits"]["max_tags_per_moment"] = 0
    cases.append((body, "tidy.limits.max_tags_per_moment", "invalid_value"))

    body = tidy_body()
    body["tidy"]["limits"]["tag_max_chars"] = sentinel
    cases.append((body, "tidy.limits.tag_max_chars", "invalid_type"))

    body = tidy_body()
    body["tidy"]["extra_field"] = sentinel
    cases.append((body, "tidy.extra_field", "unknown_field"))

    body = tidy_body()
    body["tidy"]["moments"][0]["email"] = sentinel
    cases.append((body, "tidy.moments[0].email", "private_field"))

    body = tidy_body()
    del body["tidy"]["limits"]
    cases.append((body, "tidy.limits", "missing"))

    for body, field, reason in cases:
        assert _field_error(body) == (field, reason), field
        with pytest.raises(LovetreeRequestError) as caught:
            validate_lovetree_input(body)
        assert sentinel not in str(caught.value)


def test_intro_field_errors_name_field_and_reason_without_values():
    sentinel = "intro-detail-sentinel-9723"

    def intro_body(**changes):
        body = copy.deepcopy(INTRO)
        body["intro"].update(changes)
        return body

    cases = [
        (intro_body(kinds=[]), "intro.kinds", "invalid_value"),
        (intro_body(kinds=["tree_intro", "book_opening", "share_line", "tree_intro"]),
         "intro.kinds", "too_many"),
        (intro_body(kinds=["tree_intro", "tree_intro"]), "intro.kinds[1]", "invalid_value"),
        (intro_body(kinds=[sentinel]), "intro.kinds[0]", "invalid_value"),
        (intro_body(kinds=sentinel), "intro.kinds", "invalid_type"),
    ]
    body = intro_body()
    body["intro"]["tree"]["top_tags"] = [f"태그{i}" for i in range(11)]
    cases.append((body, "intro.tree.top_tags", "too_many"))
    body = intro_body()
    del body["intro"]["tree"]
    cases.append((body, "intro.tree", "missing"))
    body = intro_body()
    body["intro"]["moments"] = [
        {"id": f"m-{i}", "title": "제목", "note": "메모"} for i in range(21)]
    cases.append((body, "intro.moments", "too_many"))

    for body, field, reason in cases:
        assert _field_error(body) == (field, reason), field
        with pytest.raises(LovetreeRequestError) as caught:
            validate_lovetree_input(body)
        assert sentinel not in str(caught.value)


def test_route_400_details_shape_for_json_modes(monkeypatch):
    client, fake, _ = make_client(monkeypatch, {"tree_tidy": {"tag_proposals": []}})
    body = tidy_body()
    del body["tidy"]["limits"]
    response = post(client, body)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "lovetree_request_invalid"
    assert error["details"] == [{"field": "tidy.limits", "reason": "missing"}]
    assert fake.calls == []


def test_daily_limit_is_shared_across_all_three_modes(monkeypatch):
    client, fake, ledger = make_client(monkeypatch, {
        "capture": GOOD_CAPTURE,
        "tree_tidy": {"tag_proposals": [{"moment_id": "m-1", "tags": ["봄"]}]},
        "intro": {"blurb_proposals": [
            {"kind": "tree_intro", "text": "소개"}, {"kind": "share_line", "text": "공유"}]},
    }, daily_limit=3)
    assert post(client, CAPTURE, suffix="?format=json").json()["status"] == "ok"
    assert post(client, TIDY).json()["status"] == "ok"
    assert post(client, INTRO).json()["status"] == "ok"
    limited = post(client, TIDY).json()
    assert limited["status"] == "limited"
    assert limited["tag_proposals"] == []
    assert len(fake.calls) == 3
    assert [row["feature"] for row in ledger.rows] == [
        "capture", "tree_tidy", "intro", "tree_tidy"]
    assert ledger.rows[-1]["status"] == "limited"


def test_ledger_rows_have_no_request_or_response_body(monkeypatch):
    client, _, ledger = make_client(monkeypatch, {
        "tree_tidy": {"tag_proposals": [{"moment_id": "m-1", "tags": ["제안태그-9723"]}]},
        "intro": {"blurb_proposals": [
            {"kind": "tree_intro", "text": "소개본문-9723"},
            {"kind": "share_line", "text": "짧은글"}]},
    })
    assert post(client, TIDY).status_code == 200
    assert post(client, INTRO).status_code == 200
    serialized = json.dumps(ledger.rows, ensure_ascii=False)
    for marker in ("tidy-secret-note-9723", "intro-secret-note-9723",
                   "제안태그-9723", "소개본문-9723", "벚꽃 아래를 걸었다"):
        assert marker not in serialized
    for row in ledger.rows:
        assert set(row) == {
            "app_id", "task", "feature", "elapsed_ms", "rank", "status", "char_count"}


def test_d1_feature_column_defaults_existing_rows_to_capture(tmp_path):
    path = tmp_path / "feature.sqlite3"
    binding = SqliteLedger(path)
    binding.apply_migrations()
    connection = binding.connect()
    connection.execute(
        "INSERT INTO lovetree_assistant_calls "
        "(app_id,task,elapsed_ms,rank,status,char_count) "
        "VALUES('lovetree','lovetree_assistant',1,1,'ok',3)")
    connection.commit()
    assert connection.execute(
        "SELECT feature FROM lovetree_assistant_calls").fetchone()[0] == "capture"
    with pytest.raises(Exception):
        connection.execute(
            "INSERT INTO lovetree_assistant_calls "
            "(app_id,task,feature,elapsed_ms,rank,status,char_count) "
            "VALUES('lovetree','lovetree_assistant','bogus',1,1,'ok',3)")
    binding.close()


def test_capture_json_shape_and_sse_are_unchanged(monkeypatch):
    client, _, _ = make_client(monkeypatch, {"capture": GOOD_CAPTURE})
    json_answer = post(client, CAPTURE, suffix="?format=json")
    assert json_answer.status_code == 200
    assert set(json_answer.json()) == {"text", "status", "rank", "elapsed_ms", "proposals"}
    sse = post(client, CAPTURE)
    assert sse.headers["content-type"].startswith("text/event-stream")
    assert "event: complete" in sse.text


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
    monkeypatch.setattr(tier_fallback, "effective_tier_default",
                        lambda: "free-primary-placeholder")


def test_json_modes_get_the_60s_budget_and_capture_keeps_40s(monkeypatch):
    assert contract.LOVETREE_JSON_BUDGET_SECONDS == 60.0
    assert contract.LOVETREE_BUDGET_SECONDS == 40.0
    install_rank_walk(monkeypatch)
    from app.pilot.stream_types import StreamEvent

    def slow_call(**kwargs):
        async def gen():
            await asyncio.sleep(1.0)
            yield StreamEvent(delta_content='{"tag_proposals":[]}')
            yield StreamEvent(done=True)

        return gen()

    monkeypatch.setattr(runtime, "LOVETREE_JSON_BUDGET_SECONDS", 0.25)
    client = FormalFreeLovetreeClient(caller=slow_call)
    assert client._effective_budget("tree_tidy") == 0.25
    assert client._effective_budget("intro") == 0.25
    assert client._effective_budget("capture") == contract.LOVETREE_BUDGET_SECONDS

    async def run():
        await client.complete(
            system="system", user=json.dumps({"mode": "tree_tidy", "tidy": {}}))

    started = time.perf_counter()
    with pytest.raises(contract.LovetreeModelUnavailable):
        asyncio.run(run())
    assert time.perf_counter() - started < 0.9
