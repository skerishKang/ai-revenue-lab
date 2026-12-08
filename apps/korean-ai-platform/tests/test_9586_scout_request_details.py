"""#9586 follow-up: 422 details name the offending field and reason.

Each validation raise must carry the exact ``field``/``reason`` pair, and
the 422 body must never echo submitted values (title, candidate label or
key text) — only the structural field path, the fixed reason code and the
candidate index.
"""
from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from app.factory import create_app
from app.pilot.scout_draft import (
    InMemoryScoutCache,
    InMemoryScoutLedger,
    ScoutDraftService,
    ScoutModel,
    ScoutRequestError,
    validate_scout_input,
)

from _scout_draft_support import FAKE_SECRET, REQUEST, FakeModel, GOOD, req

# Distinctive sentinels: if any of these appear in a 422 body or an error
# message/details, submitted content leaked into the response.
_SENTINEL_TITLE = "영상제목-센티넬-9586"
_SENTINEL_LABEL = "후보라벨-센티넬-9586"
_SENTINEL_KEY = "조건센티넬:ILLIT-9586"


def _error_for(value):
    with pytest.raises(ScoutRequestError) as caught:
        validate_scout_input(value)
    return caught.value


def _check(value, field, reason):
    exc = _error_for(value)
    assert (exc.field, exc.reason) == (field, reason)
    for sentinel in (_SENTINEL_TITLE, _SENTINEL_LABEL, _SENTINEL_KEY):
        assert sentinel not in str(exc)
        assert sentinel not in exc.field
        assert sentinel not in exc.reason


def test_root_missing_field_is_named():
    broken = req()
    del broken["video"]
    _check(broken, "video", "missing_field")


def test_root_unknown_field_reports_the_root():
    _check(req(private_note="x"), "", "unknown_field")


def test_root_not_an_object():
    _check(["not", "an", "object"], "", "bad_type")


def test_video_missing_child_is_named():
    broken = req(video={"id": "v1", "title": _SENTINEL_TITLE})
    _check(broken, "video.channel", "missing_field")


def test_video_unknown_child_reports_video_object():
    broken = req(video={"id": "v1", "title": "t", "channel": "c", "extra": 1})
    _check(broken, "video", "unknown_field")


def test_video_not_an_object():
    _check(req(video="v1"), "video", "bad_type")


def test_video_empty_identity_fields():
    for name in ("id", "title", "channel"):
        video = {"id": "v1", "title": "t", "channel": "c"}
        video[name] = "   "
        _check(req(video=video), f"video.{name}", "empty")


def test_candidates_not_a_list():
    _check(req(tag_candidates={"key": "singer-a"}), "tag_candidates", "not_a_list")


def test_candidates_over_limit():
    many = [{"key": f"k{i}", "type": "song", "label": f"라벨{i}"} for i in range(51)]
    _check(req(tag_candidates=many), "tag_candidates", "too_many")


def test_candidate_at_limit_is_accepted():
    fifty = [{"key": f"k{i}", "type": "song", "label": f"라벨{i}"} for i in range(50)]
    assert len(validate_scout_input(req(tag_candidates=fifty))["tag_candidates"]) == 50


def test_candidate_not_an_object():
    _check(req(tag_candidates=["singer-a"]), "tag_candidates[0]", "bad_type")


def test_candidate_missing_child_is_named():
    rows = [{"key": "singer-a", "label": _SENTINEL_LABEL}]
    _check(req(tag_candidates=rows), "tag_candidates[0].type", "missing_field")


def test_candidate_unknown_child_reports_entry_object():
    rows = [
        {"key": "singer-a", "type": "singer", "label": "가수"},
        {"key": "song-b", "type": "song", "label": "노래", "extra": 1},
    ]
    _check(req(tag_candidates=rows), "tag_candidates[1]", "unknown_field")


def test_candidate_korean_type_is_bad_type():
    rows = [{"key": "singer-a", "type": "가수", "label": _SENTINEL_LABEL}]
    _check(req(tag_candidates=rows), "tag_candidates[0].type", "bad_type")


def test_candidate_korean_key_is_bad_key():
    rows = [{"key": _SENTINEL_KEY, "type": "singer", "label": _SENTINEL_LABEL}]
    _check(req(tag_candidates=rows), "tag_candidates[0].key", "bad_key")


def test_candidate_key_wrong_type_is_bad_key():
    rows = [{"key": 42, "type": "song", "label": "노래"}]
    _check(req(tag_candidates=rows), "tag_candidates[0].key", "bad_key")


def test_candidate_duplicate_key():
    rows = [
        {"key": "singer-a", "type": "singer", "label": "가수"},
        {"key": "singer-a", "type": "song", "label": "노래"},
    ]
    _check(req(tag_candidates=rows), "tag_candidates[1].key", "duplicate_key")


def test_candidate_empty_label():
    rows = [{"key": "singer-a", "type": "singer", "label": "   "}]
    _check(req(tag_candidates=rows), "tag_candidates[0].label", "empty_label")


def test_catalog_version_empty():
    _check(req(tag_catalog_version="  "), "tag_catalog_version", "empty")


def test_locale_wrong_type():
    _check(req(locale=7), "locale", "bad_type")


def test_locale_bad_pattern():
    _check(req(locale="KO!"), "locale", "bad_key")


def test_emotion_choices_not_a_list():
    _check(req(emotion_choices="밝음"), "emotion_choices", "not_a_list")


def test_emotion_choices_empty_list():
    _check(req(emotion_choices=[]), "emotion_choices", "empty")


def test_emotion_choice_blank_entry():
    _check(req(emotion_choices=["밝음", "  "]), "emotion_choices", "empty")


def test_emotion_choice_duplicate():
    _check(req(emotion_choices=["밝음", "밝음"]), "emotion_choices", "duplicate")


def test_valid_request_still_passes():
    normalized = validate_scout_input(req())
    assert normalized["video"] == REQUEST["video"]
    assert [row["key"] for row in normalized["tag_candidates"]] == ["singer-a", "song-b"]


def _route_client(monkeypatch):
    monkeypatch.setenv("PADIEM_LOVETREE_SCOUT_CLIENT_KEY", FAKE_SECRET)
    app = create_app()
    fake = FakeModel(GOOD)
    app.state.scout_draft_service = ScoutDraftService(
        ScoutModel(fake.complete), InMemoryScoutCache(), InMemoryScoutLedger()
    )
    return TestClient(app)


def test_422_body_carries_details_without_submitted_values(monkeypatch):
    client = _route_client(monkeypatch)
    broken = req(
        video={"id": "v1", "title": _SENTINEL_TITLE, "channel": "c"},
        tag_candidates=[{"key": "singer-a", "type": "가수", "label": _SENTINEL_LABEL}],
    )
    answer = client.post(
        "/api/pilot/v1/tasks/scout_draft", json=broken,
        headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": FAKE_SECRET},
    )
    assert answer.status_code == 422
    error = answer.json()["error"]
    assert error["code"] == "scout_request_invalid"
    assert error["message"] == "입력 형식이 올바르지 않습니다."
    assert error["details"] == {"field": "tag_candidates[0].type", "reason": "bad_type"}
    for sentinel in (_SENTINEL_TITLE, _SENTINEL_LABEL, "가수"):
        assert sentinel not in answer.text


def test_422_for_non_json_body_still_has_details(monkeypatch):
    client = _route_client(monkeypatch)
    answer = client.post(
        "/api/pilot/v1/tasks/scout_draft", content=b"{not json",
        headers={
            "x-padiem-app-id": "lovetree",
            "x-padiem-app-key": FAKE_SECRET,
            "content-type": "application/json",
        },
    )
    assert answer.status_code == 422
    assert answer.json()["error"]["details"] == {"field": "", "reason": "bad_type"}


def test_other_error_shapes_are_unchanged(monkeypatch):
    client = _route_client(monkeypatch)
    answer = client.post(
        "/api/pilot/v1/tasks/scout_draft", json=REQUEST,
        headers={"x-padiem-app-id": "chat", "x-padiem-app-key": FAKE_SECRET},
    )
    assert answer.status_code == 401
    assert answer.json()["error"] == {
        "code": "scout_app_unauthorized",
        "message": "앱 인증이 필요합니다.",
    }
