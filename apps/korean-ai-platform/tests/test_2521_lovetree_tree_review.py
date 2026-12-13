"""Lovetree #2521 lovetree_assistant tree_review lane. Providers are fake."""
from __future__ import annotations

import asyncio
import copy
import json
import logging

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot import lovetree_assistant as contract
from app.pilot.lovetree_assistant import (
    InMemoryLovetreeLedger,
    LovetreeAssistantModel,
    LovetreeAssistantService,
    LovetreeModelUnavailable,
    LovetreeRequestError,
    validate_lovetree_input,
)
from app.pilot.scout_draft_runtime import SCOUT_CLIENT_KEY_ENV

FAKE_SECRET = "shared-client-only-fake-secret-never-a-real-key-0123456789"
USER_HASH = "a" * 64
AUTH = {"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET}
PATH = "/api/pilot/v1/tasks/lovetree_assistant"

REVIEW_REQUEST = {
    "mode": "tree_review",
    "review": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "branches": [
            {"id": "branch-song", "name": "노래 가지"},
            {"id": "branch-book", "name": "책 가지"},
        ],
        "moments": [
            {"id": "moment-1", "title": "봄 공연 sentinel-review-title-1",
             "tags": ["봄"], "branch_id": "branch-song"},
            {"id": "moment-2", "title": "겨울 연습",
             "tags": ["연습"], "branch_id": "branch-song"},
            {"id": "moment-3", "title": "산책 기록",
             "tags": [], "branch_id": None},
        ],
        "limits": {"max_moments": 40, "max_tags_per_moment": 3, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
GOOD_REVIEW = {
    "findings": [
        {"kind": "mixed_branch", "moment_ids": ["moment-1", "moment-2"],
         "branch_id": "branch-song", "reason": "노래와 책이 한 가지에 섞여 있어요"},
        {"kind": "tag_mismatch", "moment_ids": ["moment-3"],
         "branch_id": None, "reason": "산책 순간에 태그가 없어요"},
    ],
    "proposals": [
        {"type": "branch_move", "moment_id": "moment-2", "to_branch_id": "branch-book"},
        {"type": "tag_change", "moment_id": "moment-3", "tags": ["산책", "봄"]},
    ],
}
TIDY_REQUEST = {
    "mode": "tree_tidy",
    "tidy": {
        "tree": {"id": "tree-known", "name": "우리 나무"},
        "moments": [
            {"id": "moment-1", "title": "봄 공연", "note": "", "tags": []},
        ],
        "vocab": ["봄"],
        "limits": {"max_tags_per_moment": 5, "tag_max_chars": 24},
    },
    "user_hash": USER_HASH,
}
GOOD_TIDY = {"tag_proposals": [{"moment_id": "moment-1", "tags": ["봄"]}]}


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
        results or {"tree_review": GOOD_REVIEW, "tree_tidy": GOOD_TIDY}
    )
    ledger = InMemoryLovetreeLedger()
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    app.state.lovetree_assistant_service = LovetreeAssistantService(
        model, ledger, daily_limit=daily_limit
    )
    return TestClient(app), fake, ledger


def post(client, body):
    return client.post(PATH, json=body, headers=AUTH)


def run_service(result, body=None):
    fake = FakeModeModel({"tree_review": result})
    model = LovetreeAssistantModel(fake.complete, rank_source=fake)
    service = LovetreeAssistantService(model, InMemoryLovetreeLedger())
    return asyncio.run(service.assist(body or copy.deepcopy(REVIEW_REQUEST)))


def test_review_ok_returns_findings_and_proposals_as_one_shot_json(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    # No format parameter: the review lane never streams.
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {"status": "ok", **GOOD_REVIEW}
    assert len(fake.calls) == 1
    prompt = fake.calls[0]
    assert USER_HASH not in prompt["system"] + prompt["user"]
    context = json.loads(prompt["user"])
    assert "user_hash" not in context
    assert context["mode"] == "tree_review"
    assert context["locale"] == "ko"
    assert context["review"] == validate_lovetree_input(REVIEW_REQUEST)["review"]
    assert "한국어" in prompt["system"]


def test_review_en_locale_puts_english_reason_instruction_in_prompt(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    body = copy.deepcopy(REVIEW_REQUEST)
    body["locale"] = "en"
    response = post(client, body)
    assert response.status_code == 200
    assert json.loads(fake.calls[0]["user"])["locale"] == "en"
    assert "영어로" in fake.calls[0]["system"]


def test_review_empty_findings_and_proposals_is_ok(monkeypatch):
    client, _, _ = make_client(
        monkeypatch, {"tree_review": {"findings": [], "proposals": []}})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {"status": "ok", "findings": [], "proposals": []}


def test_review_unknown_moment_ids_are_dropped_and_partial(monkeypatch):
    raw = {
        "findings": [
            {"kind": "tag_mismatch", "moment_ids": ["moment-1", "moment-foreign"],
             "branch_id": None, "reason": "태그가 맞지 않아요"},
            {"kind": "tag_mismatch", "moment_ids": ["moment-foreign"],
             "branch_id": None, "reason": "남의 순간 이유 sentinel-foreign"},
        ],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-foreign", "tags": ["남의태그"]},
            {"type": "tag_change", "moment_id": "moment-1", "tags": ["봄"]},
        ],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {
        "status": "partial",
        "findings": [
            {"kind": "tag_mismatch", "moment_ids": ["moment-1"],
             "branch_id": None, "reason": "태그가 맞지 않아요"},
        ],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-1", "tags": ["봄"]},
        ],
    }
    assert "sentinel-foreign" not in response.text
    assert "남의태그" not in response.text


def test_review_unknown_branch_ids_are_dropped_and_partial(monkeypatch):
    raw = {
        "findings": [
            {"kind": "mixed_branch", "moment_ids": ["moment-1"],
             "branch_id": "branch-foreign", "reason": "섞인 가지 sentinel-branch"},
            {"kind": "tag_mismatch", "moment_ids": ["moment-3"],
             "branch_id": "branch-foreign", "reason": "태그가 없어요"},
        ],
        "proposals": [
            {"type": "branch_move", "moment_id": "moment-1",
             "to_branch_id": "branch-foreign"},
            {"type": "branch_move", "moment_id": "moment-3",
             "to_branch_id": "branch-book"},
        ],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {
        "status": "partial",
        "findings": [
            {"kind": "tag_mismatch", "moment_ids": ["moment-3"],
             "branch_id": None, "reason": "태그가 없어요"},
        ],
        "proposals": [
            {"type": "branch_move", "moment_id": "moment-3",
             "to_branch_id": "branch-book"},
        ],
    }
    assert "sentinel-branch" not in response.text


def test_review_move_to_current_branch_is_dropped_and_partial(monkeypatch):
    raw = {
        "findings": [],
        "proposals": [
            {"type": "branch_move", "moment_id": "moment-1",
             "to_branch_id": "branch-song"},
        ],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {"status": "partial", "findings": [], "proposals": []}


def test_review_tags_over_limits_are_trimmed_or_dropped_and_partial(monkeypatch):
    overlong = "x" * 25
    raw = {
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-1",
             "tags": ["봄", overlong, " 봄 ", "노래", "공연", "연습"]},
            {"type": "tag_change", "moment_id": "moment-2",
             "tags": [overlong, " "]},
        ],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {
        "status": "partial",
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-1",
             "tags": ["봄", "노래", "공연"]},
        ],
    }


def test_review_only_first_proposal_per_moment_is_kept(monkeypatch):
    raw = {
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-1", "tags": ["봄"]},
            {"type": "branch_move", "moment_id": "moment-1",
             "to_branch_id": "branch-book"},
            {"type": "tag_change", "moment_id": "moment-1", "tags": ["노래"]},
        ],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {
        "status": "partial",
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-1", "tags": ["봄"]},
        ],
    }


def test_review_findings_over_cap_are_trimmed_and_partial(monkeypatch):
    raw = {
        "findings": [
            {"kind": "tag_mismatch", "moment_ids": ["moment-1"],
             "branch_id": None, "reason": f"이유 {index}"}
            for index in range(21)
        ],
        "proposals": [],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    payload = response.json()
    assert payload["status"] == "partial"
    assert payload["findings"] == raw["findings"][:20]
    assert payload["proposals"] == []


def test_review_proposals_over_cap_are_trimmed_and_partial():
    request = {
        "mode": "tree_review",
        "review": {
            "tree": {"id": "tree-known", "name": "우리 나무"},
            "branches": [{"id": "branch-song", "name": "노래 가지"}],
            "moments": [
                {"id": f"moment-{index}", "title": "제목", "tags": [],
                 "branch_id": "branch-song"}
                for index in range(41)
            ],
            "limits": {"max_moments": 40, "max_tags_per_moment": 3,
                       "tag_max_chars": 24},
        },
    }
    raw = {
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": f"moment-{index}", "tags": ["봄"]}
            for index in range(41)
        ],
    }
    answer = contract.validate_review_model_answer(raw, request)
    assert answer["status"] == "partial"
    assert len(answer["proposals"]) == 40


def test_review_mixed_finding_without_branch_is_dropped_and_partial(monkeypatch):
    raw = {
        "findings": [
            {"kind": "mixed_branch", "moment_ids": ["moment-1"],
             "branch_id": None, "reason": "가지가 필요해요"},
            {"kind": "scattered_moments", "moment_ids": ["moment-2"],
             "branch_id": "branch-book", "reason": "같은 이야기가 흩어져 있어요"},
        ],
        "proposals": [],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json() == {
        "status": "partial",
        "findings": [
            {"kind": "scattered_moments", "moment_ids": ["moment-2"],
             "branch_id": "branch-book", "reason": "같은 이야기가 흩어져 있어요"},
        ],
        "proposals": [],
    }


def test_review_overlong_reason_is_cut_and_partial(monkeypatch):
    raw = {
        "findings": [
            {"kind": "tag_mismatch", "moment_ids": ["moment-1"],
             "branch_id": None, "reason": "가" * 121},
        ],
        "proposals": [],
    }
    client, _, _ = make_client(monkeypatch, {"tree_review": raw})
    response = post(client, copy.deepcopy(REVIEW_REQUEST))
    payload = response.json()
    assert payload["status"] == "partial"
    assert payload["findings"][0]["reason"] == "가" * 120


_SENTINEL = "sentinel-2521-value"


def _review_case(mutator):
    body = copy.deepcopy(REVIEW_REQUEST)
    mutator(body)
    return body


def _request_error_cases():
    s = _SENTINEL
    return [
        (_review_case(lambda b: b["review"].__setitem__("branches", [
            {"id": f"branch-{i}", "name": "가지"} for i in range(21)])),
         "review.branches", "too_many", "review-branches-too-many"),
        (_review_case(lambda b: b["review"].__setitem__("moments", [
            {"id": f"moment-{i}", "title": "제목", "tags": [], "branch_id": None}
            for i in range(41)])),
         "review.moments", "too_many", "review-moments-too-many"),
        (_review_case(lambda b: b["review"]["moments"][0].__setitem__(
            "title", s + "가" * 100)),
         "review.moments[0].title", "too_long", "review-title-too-long"),
        (_review_case(lambda b: b["review"]["limits"].__setitem__(
            "max_tags_per_moment", 0)),
         "review.limits.max_tags_per_moment", "invalid_value", "review-limit-zero"),
        (_review_case(lambda b: b.__setitem__("locale", "ja")),
         "locale", "invalid_value", "review-locale-ja"),
        (_review_case(lambda b: b["review"]["moments"][1].__setitem__(
            "id", b["review"]["moments"][0]["id"])),
         "review.moments[1].id", "invalid_value", "review-moment-id-duplicate"),
        (_review_case(lambda b: b["review"]["branches"][1].__setitem__(
            "id", b["review"]["branches"][0]["id"])),
         "review.branches[1].id", "invalid_value", "review-branch-id-duplicate"),
        (_review_case(lambda b: b["review"].__setitem__("extra", s)),
         "review.extra", "unknown_field", "review-unknown"),
        (_review_case(lambda b: b["review"]["moments"][0].__setitem__("email", s)),
         "review.moments[0].email", "private_field", "review-private-nested"),
    ]


@pytest.mark.parametrize(
    "body,field,reason",
    [pytest.param(body, field, reason, id=case_id)
     for body, field, reason, case_id in _request_error_cases()],
)
def test_review_over_limit_requests_are_400_without_values(body, field, reason):
    with pytest.raises(LovetreeRequestError) as caught:
        validate_lovetree_input(body)
    exc = caught.value
    assert (exc.field, exc.reason) == (field, reason)
    assert _SENTINEL not in str(exc)


def test_review_route_400_details_and_no_model_call(monkeypatch):
    client, fake, _ = make_client(monkeypatch)
    body = _review_case(
        lambda b: b["review"]["moments"][0].__setitem__("title", _SENTINEL + "가" * 100))
    response = post(client, body)
    assert response.status_code == 400
    assert response.json() == {
        "error": {
            "code": "lovetree_request_invalid",
            "message": "입력 형식이 올바르지 않습니다.",
            "details": [{"field": "review.moments[0].title", "reason": "too_long"}],
        }
    }
    assert _SENTINEL not in response.text
    assert fake.calls == []


def test_review_daily_limit_is_shared_with_other_modes(monkeypatch):
    client, fake, ledger = make_client(monkeypatch, daily_limit=2)
    assert post(client, copy.deepcopy(TIDY_REQUEST)).json()["status"] == "ok"
    assert post(client, copy.deepcopy(REVIEW_REQUEST)).json()["status"] == "ok"
    limited = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert limited.json() == {"status": "limited", "findings": [], "proposals": []}
    assert len(fake.calls) == 2
    assert [row["feature"] for row in ledger.rows] == [
        "tree_tidy", "tree_review", "tree_review"]
    assert [row["status"] for row in ledger.rows] == ["ok", "ok", "limited"]


@pytest.mark.parametrize(
    "result,reason",
    [
        ("", "no_json_object"),
        ("설명뿐인 답이라 객체가 없다", "no_json_object"),
        ("{ not json }", "bad_json"),
        ({"unexpected": []}, "bad_shape"),
        ({"findings": []}, "bad_shape"),
        (LovetreeModelUnavailable(), "model_unavailable"),
    ],
)
def test_review_unavailable_paths_leave_mode_and_reason(result, reason, caplog):
    with caplog.at_level(logging.WARNING):
        answer = run_service(result)
    assert answer == {"status": "unavailable", "findings": [], "proposals": []}
    assert "mode=tree_review" in caplog.text
    assert f"reason={reason}" in caplog.text


def test_review_filtered_log_counts_drops_without_content(monkeypatch, caplog):
    raw = {
        "findings": [],
        "proposals": [
            {"type": "tag_change", "moment_id": "moment-foreign",
             "tags": ["sentinel-dropped-tag"]},
        ],
    }
    client, _, ledger = make_client(monkeypatch, {"tree_review": raw})
    with caplog.at_level(logging.WARNING):
        response = post(client, copy.deepcopy(REVIEW_REQUEST))
    assert response.json()["status"] == "partial"
    assert "mode=tree_review" in caplog.text
    assert "dropped=1" in caplog.text
    assert "sentinel-dropped-tag" not in caplog.text
    assert ledger.rows[-1]["feature"] == "tree_review"
    assert ledger.rows[-1]["char_count"] == 0


def test_review_ledger_rows_carry_no_title_tag_or_reason_text(monkeypatch):
    client, _, ledger = make_client(monkeypatch)
    post(client, copy.deepcopy(REVIEW_REQUEST))
    rows_text = repr(ledger.rows)
    assert "sentinel-review-title-1" not in rows_text
    assert "노래와 책이 한 가지에 섞여 있어요" not in rows_text
    for row in ledger.rows:
        assert set(row) == {
            "app_id", "task", "feature", "elapsed_ms", "rank", "status", "char_count"
        }
