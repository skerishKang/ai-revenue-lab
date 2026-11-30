"""Owner-tier limits are selected by verified sessions, never by request input."""
from __future__ import annotations

from fastapi.testclient import TestClient
from starlette.requests import Request
import pytest

from app.ai.mock import MockProvider
from app.auth import (
    create_admin_session, create_participant_session, decode_admin_session_token,
    sign_admin_session_token, sign_session_token,
)
from app.config import settings
from app.domain.models import EditionContent, EditionSection, EditorialPlan, EditorialPlanSection, InputSegment
from app.factory import create_app
from app.pipeline.errors import DraftValidationError, SegmentationError
from app.pipeline.segmentation import MAX_SEGMENTS, segment_text
from app.pipeline.validators import validate_draft
from app.routes.admin import _get_admin
from app.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS


def _request(cookie: str = "") -> Request:
    headers = [(b"cookie", cookie.encode())] if cookie else []
    return Request({"type": "http", "method": "GET", "path": "/admin/", "headers": headers, "query_string": b""})


def test_only_a_signed_unexpired_admin_session_can_select_admin_access(monkeypatch):
    signed_admin = sign_admin_session_token(create_admin_session())
    signed_participant = sign_session_token(create_participant_session("participant-1"))
    signed_nonadmin = sign_admin_session_token({"is_admin": False})
    assert _get_admin(_request("pe_admin_session=" + signed_admin))
    for cookie in ("", "pe_admin_session=unsigned", "pe_admin_session=" + signed_participant,
                   "pe_admin_session=" + signed_nonadmin):
        assert not _get_admin(_request(cookie)), cookie[:16]
    monkeypatch.setattr(settings, "session_max_age_seconds", -1)
    assert decode_admin_session_token(signed_admin) is None
    assert not _get_admin(_request("pe_admin_session=" + signed_admin))


@pytest.mark.parametrize("cookie", ("", "pe_admin_session=unsigned", "participant"))
def test_unverified_admin_generation_never_uses_admin_tier(tmp_path, cookie):
    app = create_app(db_path=str(tmp_path / "app.db"), provider=MockProvider())
    if cookie == "participant":
        cookie = "pe_session=" + sign_session_token(create_participant_session("participant-1"))
    client = TestClient(app, follow_redirects=False)
    headers = {"cookie": cookie} if cookie else {}
    response = client.post("/admin/participants/participant-1/generate",
                           data={"input_id": "any", "is_admin": "true"},
                           headers=headers)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/access"
    client.close()


def test_valid_admin_without_csrf_cannot_generate(tmp_path):
    app = create_app(db_path=str(tmp_path / "app.db"), provider=MockProvider())
    cookie = "pe_admin_session=" + sign_admin_session_token(create_admin_session())
    with TestClient(app, follow_redirects=False) as client:
        response = client.post("/admin/participants/participant-1/generate",
                               data={"input_id": "any"}, headers={"cookie": cookie})
    assert response.status_code == 303
    assert response.headers["location"].endswith("error=csrf")


def test_member_segment_count_remains_bounded_but_admin_has_no_segment_count_cap():
    text = "Short sentence. " * (MAX_SEGMENTS * 10)
    with pytest.raises(SegmentationError, match="maximum"):
        segment_text(text, target_chars=1)
    segments = segment_text(text, target_chars=1, max_segments=ADMIN_LIMITS.max_segments)
    assert len(segments) > MAX_SEGMENTS
    assert "".join(seg.text for seg in segments) == text.strip()


def _draft_with_plan():
    seg = InputSegment(segment_id="s001", text="Source information.", start_offset=0, end_offset=19)
    plan = EditorialPlan(
        plan_version="1", language="en", central_theme="theme", reader_value="value",
        opening_intent="intro", highlighted_insight="insight",
        sections=[
            EditorialPlanSection(section_id=f"section-{i}", working_title="Title",
                                 purpose="purpose", source_segment_ids=["s001"])
            for i in (1, 2)
        ],
    )
    draft = EditionContent(
        content_version="1", language="en", publication_title="A title",
        edition_title="An edition", deck="A deck",
        opening="An opening paragraph with enough information to validate.",
        highlighted_insight="insight", provenance_note="Source provenance.",
        sections=[
            EditionSection(section_id=f"section-{i}", title="Section title",
                           paragraphs=["Source information."], source_segment_ids=["s001"])
            for i in (1, 2)
        ],
    )
    return draft, plan, [seg]


@pytest.mark.parametrize("field,value", [
    ("publication_title", "T" * (MEMBER_LIMITS.max_title_chars + 1)),
    ("deck", "D" * (MEMBER_LIMITS.max_deck_chars + 1)),
    ("paragraphs", ["Source information."] * (MEMBER_LIMITS.max_paragraphs_per_section + 1)),
    ("paragraph_chars", "P" * (MEMBER_LIMITS.max_paragraph_chars + 1)),
])
def test_member_length_limits_still_fail_while_admin_draft_limits_do_not(field, value):
    draft, plan, segments = _draft_with_plan()
    if field == "paragraphs":
        draft.sections[0].paragraphs = value
    elif field == "paragraph_chars":
        draft.sections[0].paragraphs = [value]
    else:
        setattr(draft, field, value)
    with pytest.raises(DraftValidationError):
        validate_draft(draft, plan=plan, segments=segments, is_follow_up=False)
    validate_draft(draft, plan=plan, segments=segments, is_follow_up=False,
                   limits=ADMIN_LIMITS)
