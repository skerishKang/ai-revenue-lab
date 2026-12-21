"""#10034: Desktop, voice and automation faults answer 503, never a false refusal."""

from __future__ import annotations

import asyncio
import base64

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from app import desktop_conversation_routes as desktop_routes
from app import voice_stt_routes as voice_routes
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings

BASE_URL = "https://chat.example.test"
OWNER = "usr_" + "1" * 32
CONVERSATION_ID = "chat_" + "a" * 32
DEVICE_HEADERS = {
    desktop_routes.DEVICE_SESSION_ID_HEADER: "sess.1",
    desktop_routes.DEVICE_SESSION_BINDING_REF_HEADER: "bind.1",
    desktop_routes.DEVICE_SESSION_CREDENTIAL_HEADER: base64.b64encode(b"cred").decode("ascii"),
}


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=BASE_URL,
        google_client_id="voice-unavailable-client.apps.googleusercontent.com",
        google_client_secret="voice-unavailable-google-secret",
        session_secret="voice-unavailable-session-secret-not-real-00",
        session_max_age_seconds=3600,
    )


async def _request(
    app: Starlette,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
    content: bytes | None = None,
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url=BASE_URL, timeout=5.0
    ) as client:
        if cookies:
            for name, value in cookies.items():
                client.cookies.set(name, value)
        return await asyncio.wait_for(
            client.request(method, path, headers=headers, content=content),
            timeout=10.0,
        )


class _RecordingHistory:
    def __init__(self) -> None:
        self.list_calls: list[str] = []
        self.detail_calls: list[tuple[str, str]] = []

    async def list_conversations(self, user_id: str, *, product_scope: str, limit: int = 30):
        self.list_calls.append(user_id)
        return []

    async def get_conversation(self, user_id: str, conversation_id: str, *, product_scope: str):
        self.detail_calls.append((user_id, conversation_id))
        return None


class _BrokenDeviceAuthority:
    configured = True

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    async def authenticate_device_session(
        self, *, session_id: str, binding_ref: str, credential_b64: str
    ):
        self.calls.append(
            {
                "session_id": session_id,
                "binding_ref": binding_ref,
                "credential_b64": credential_b64,
            }
        )
        raise RuntimeError("broker authority unavailable")


class _RefusingDeviceAuthority:
    configured = True

    async def authenticate_device_session(
        self, *, session_id: str, binding_ref: str, credential_b64: str
    ):
        return {"authenticated": False}


def _desktop_app(authority) -> tuple[Starlette, _RecordingHistory]:
    store = _RecordingHistory()
    app = Starlette(
        routes=[
            Route(
                desktop_routes.DESKTOP_CONVERSATIONS_PATH,
                desktop_routes.desktop_conversations,
                methods=["GET"],
            ),
            Route(
                desktop_routes.DESKTOP_CONVERSATION_DETAIL_PATH,
                desktop_routes.desktop_conversation_detail,
                methods=["GET"],
            ),
        ]
    )
    app.state.history_store = store
    app.state.desktop_device_session_authority = authority
    return app, store


@pytest.mark.asyncio
async def test_desktop_authority_failure_is_503_not_auth_required():
    authority = _BrokenDeviceAuthority()
    app, store = _desktop_app(authority)
    for path in (
        desktop_routes.DESKTOP_CONVERSATIONS_PATH,
        f"/api/desktop/conversations/{CONVERSATION_ID}",
    ):
        response = await _request(app, "GET", path, headers=DEVICE_HEADERS)
        assert response.status_code == 503, response.text
        body = response.json()
        assert body["ok"] is False
        assert body["error"]["code"] == "desktop_device_session_unavailable"
        assert "잠시 후" in body["error"]["message"]
    assert len(authority.calls) == 2
    assert store.list_calls == []
    assert store.detail_calls == []


@pytest.mark.asyncio
async def test_desktop_refusals_keep_401_device_session_auth_required():
    app, store = _desktop_app(_RefusingDeviceAuthority())
    missing = await _request(app, "GET", desktop_routes.DESKTOP_CONVERSATIONS_PATH)
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "device_session_auth_required"
    refused = await _request(
        app, "GET", desktop_routes.DESKTOP_CONVERSATIONS_PATH, headers=DEVICE_HEADERS
    )
    assert refused.status_code == 401
    assert refused.json()["error"]["code"] == "device_session_auth_required"
    assert store.list_calls == []
    assert store.detail_calls == []


class _BrokenSessionAuthority:
    async def resolve_current_auth_session(self, *, product_id: str, product_user_id: str):
        raise RuntimeError("canonical session store unavailable")


class _NoSessionAuthority:
    async def resolve_current_auth_session(self, *, product_id: str, product_user_id: str):
        return None


def _voice_app(authority) -> tuple[Starlette, Settings]:
    settings = _settings()
    app = Starlette(
        routes=[
            Route(voice_routes.IDENTITY_PATH, voice_routes.voice_identity, methods=["GET"]),
            Route(
                voice_routes.TRANSCRIBE_PATH,
                voice_routes.voice_transcribe,
                methods=["POST"],
            ),
            Route(
                voice_routes.LIVE_TOKEN_PATH,
                voice_routes.voice_live_token,
                methods=["POST"],
            ),
        ]
    )
    app.state.settings = settings
    app.state.history_store = object()
    app.state.control_plane_identity_authority = authority
    return app, settings


def _signed_in_cookies(settings: Settings) -> dict[str, str]:
    return {
        SESSION_COOKIE: create_session_token(
            settings, OWNER, canonical_session_id="session_test_a"
        )
    }


@pytest.mark.asyncio
async def test_voice_session_lookup_failure_is_503_not_signin_required():
    app, settings = _voice_app(_BrokenSessionAuthority())
    cookies = _signed_in_cookies(settings)
    transcribe = await _request(
        app,
        "POST",
        voice_routes.TRANSCRIBE_PATH,
        headers={
            "Content-Type": "application/octet-stream",
            "x-padiem-audio-type": "audio/webm",
        },
        content=b"ABC",
        cookies=cookies,
    )
    assert transcribe.status_code == 503, transcribe.text
    error = transcribe.json()["error"]
    assert error["code"] == "voice_session_unavailable"
    assert "잠시 후" in error["message"]

    live = await _request(
        app,
        "POST",
        voice_routes.LIVE_TOKEN_PATH,
        headers={"Content-Type": "application/json"},
        content=b"{}",
        cookies=cookies,
    )
    assert live.status_code == 503, live.text
    error = live.json()["error"]
    assert error["code"] == "voice_session_unavailable"
    assert "잠시 후" in error["message"]

    identity = await _request(
        app, "GET", voice_routes.IDENTITY_PATH, cookies=cookies
    )
    assert identity.status_code == 503, identity.text
    error = identity.json()["error"]
    assert error["code"] == "voice_session_unavailable"
    assert "잠시 후" in error["message"]


@pytest.mark.asyncio
async def test_voice_refusals_keep_401_signin_required():
    app, settings = _voice_app(_NoSessionAuthority())
    cookies = _signed_in_cookies(settings)
    for cookie_values in (None, cookies):
        transcribe = await _request(
            app,
            "POST",
            voice_routes.TRANSCRIBE_PATH,
            headers={
                "Content-Type": "application/octet-stream",
                "x-padiem-audio-type": "audio/webm",
            },
            content=b"ABC",
            cookies=cookie_values,
        )
        assert transcribe.status_code == 401
        assert transcribe.json()["error"]["code"] == "voice_signin_required"
        live = await _request(
            app,
            "POST",
            voice_routes.LIVE_TOKEN_PATH,
            headers={"Content-Type": "application/json"},
            content=b"{}",
            cookies=cookie_values,
        )
        assert live.status_code == 401
        assert live.json()["error"]["code"] == "voice_signin_required"
    signed_out_identity = await _request(
        app, "GET", voice_routes.IDENTITY_PATH
    )
    assert signed_out_identity.status_code == 200
    assert signed_out_identity.json() == {"identity_key": ""}
