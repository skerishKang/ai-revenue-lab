"""#9099: tier-gated Drive session, host-bound limits, no client role flag."""
from __future__ import annotations

import json

import pytest

from app import member_grade_access
from app import meeting_drive_upload_routes as route
from padiem_ai_core.tier_limits import ADMIN_LIMITS, MEMBER_LIMITS
from types import SimpleNamespace

from starlette.requests import Request


ORIGIN = "https://chat.example.test"
SESSION = ("https://www.googleapis.com/upload/drive/v3/files"
           "?uploadType=resumable&upload_id=testsessionABC012345")


def make_request(payload=None, *, origin=ORIGIN, port=None):
    if payload is None:
        payload = {"mime_type": "audio/webm", "byte_size": 52}
    raw = json.dumps(payload).encode()
    state = SimpleNamespace(
        settings=SimpleNamespace(public_base_url=ORIGIN),
        history_store=SimpleNamespace(get_user=lambda user: {"id": user}),
        identity_shadow_store=SimpleNamespace(
            load_projection=lambda user: SimpleNamespace(auth_session_id="canonical-session")),
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_workspace=lambda **_: "workspace_own"),
        meeting_drive_upload_session_port=port,
    )
    scope = {
        "type": "http",
        "method": "POST",
        "path": route.MEETING_DRIVE_SESSION_PATH,
        "query_string": b"",
        "headers": [
            (b"origin", origin.encode()),
            (b"content-type", b"application/json"),
        ],
        "app": SimpleNamespace(state=state),
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive=receive)


class SessionPort:
    def __init__(self):
        self.calls = []

    def begin_authorized_upload(self, **kwargs):
        self.calls.append(kwargs)
        return {"session_uri": SESSION}


@pytest.mark.asyncio
async def test_verified_admin_accepts_audio_above_member_size_and_uses_canonical_drive_port(monkeypatch):
    monkeypatch.setattr(route, "auth_ready", lambda _: True)
    monkeypatch.setattr(route, "current_user_id", lambda _: "owner_a")
    monkeypatch.setattr(member_grade_access, "is_model_admin",
                        lambda _request, _owner: __import__("asyncio").sleep(0, result=True))
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
    try:
        port = SessionPort()
        size = 181 * 1024 * 1024
        response = await route.meeting_drive_upload_session(
            make_request(payload={"mime_type": "audio/webm", "byte_size": size},
                         port=port))
        assert response.status_code == 200, response.body
        assert port.calls[0]["byte_size"] == size
        assert port.calls[0]["owner_id"] == "owner_a"
        assert port.calls[0]["workspace_ref"] == "workspace_own"
        assert json.loads(response.body)["session_uri"] == SESSION
    finally:
        member_grade_access._PC_TOOL_LIMITS_CACHE.clear()


@pytest.mark.asyncio
async def test_unknown_and_member_grade_keep_current_audio_and_text_limits(monkeypatch):
    monkeypatch.setattr(route, "auth_ready", lambda _: True)
    monkeypatch.setattr(route, "current_user_id", lambda _: "owner_a")
    for answer in (None, False):
        async def decide(_request, _owner):
            return answer
        monkeypatch.setattr(member_grade_access, "is_model_admin", decide)
        member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
        port = SessionPort()
        for mime, max_bytes in (("audio/webm", 180 * 1024 * 1024),
                                ("text/plain", 10 * 1024 * 1024)):
            at_cap = await route.meeting_drive_upload_session(
                make_request(payload={"mime_type": mime, "byte_size": max_bytes}, port=port))
            above = await route.meeting_drive_upload_session(
                make_request(payload={"mime_type": mime, "byte_size": max_bytes + 1}, port=port))
            assert at_cap.status_code == 200
            assert above.status_code == 400
            assert json.loads(above.body)["error"]["max_bytes"] == max_bytes
        assert len(port.calls) == 2
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()


@pytest.mark.asyncio
async def test_provider_bound_is_reported_without_issuing_a_session(monkeypatch):
    monkeypatch.setattr(route, "auth_ready", lambda _: True)
    monkeypatch.setattr(route, "current_user_id", lambda _: "owner_a")
    async def admin(_request, _owner):
        return True
    monkeypatch.setattr(member_grade_access, "is_model_admin", admin)
    member_grade_access._PC_TOOL_LIMITS_CACHE.clear()
    port = SessionPort()
    try:
        too_big = route._DRIVE_PROVIDER_MAX_BYTES + 1
        response = await route.meeting_drive_upload_session(
            make_request(payload={"mime_type": "audio/ogg", "byte_size": too_big},
                         port=port))
        assert response.status_code == 400
        assert json.loads(response.body)["error"]["max_bytes"] == route._DRIVE_PROVIDER_MAX_BYTES
        assert port.calls == []
    finally:
        member_grade_access._PC_TOOL_LIMITS_CACHE.clear()


def test_both_rows_are_in_same_central_grade_table():
    assert MEMBER_LIMITS.meeting_drive_audio_bytes == 180 * 1024 * 1024
    assert MEMBER_LIMITS.meeting_drive_text_bytes == 10 * 1024 * 1024
    assert ADMIN_LIMITS.meeting_drive_audio_bytes is None
    assert ADMIN_LIMITS.meeting_drive_text_bytes is None
