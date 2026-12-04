"""#9225: Groq file ceiling is consistent through the Chat voice bridge."""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

from app import voice_stt_routes as voice


def _run(method, content, content_type):
    app = Starlette(routes=[Route("/api/voice/transcribe", voice.voice_transcribe, methods=["POST"])])

    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://unit.invalid",
        ) as client:
            return await client.request(
                method, "/api/voice/transcribe",
                content=content, headers={"Content-Type": content_type},
            )

    return asyncio.run(go())


def test_25mb_binary_bridge_admits_exact_and_refuses_plus_one():
    limit = voice.GROQ_DIRECT_ATTACHMENT_BYTES
    assert limit == 25_000_000
    recording = b"a" * limit
    exact = _run("POST", recording, "application/octet-stream")
    # Past the byte check: the unsigned test request stops at authentication.
    assert exact.status_code == 401
    assert exact.json()["error"]["code"] == "voice_signin_required"

    over = _run("POST", recording + b"b", "application/octet-stream")
    assert over.status_code == 413
    assert over.json()["error"]["code"] == "request_too_large"


def test_legacy_json_audio_is_rejected_before_auth_or_provider():
    body = b'{"audio_base64":"QUJD","mime_type":"audio/webm"}'
    response = _run("POST", body, "application/json")
    assert response.status_code == 415
    assert response.json()["error"]["code"] == "unsupported_media_type"


def test_no_content_length_stream_rejects_exactly_one_byte_over():
    """A chunked body has no Content-Length; accumulating must stop at +1."""
    limit = voice.GROQ_DIRECT_ATTACHMENT_BYTES
    observed = []
    async def upload():
        yield b"x" * limit
        yield b"y"
    async def endpoint(request):
        observed.append(request.headers.get("content-length"))
        return await voice.voice_transcribe(request)
    app = Starlette(routes=[
        Route("/api/voice/transcribe", endpoint, methods=["POST"])
    ])
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://unit.invalid"
        ) as client:
            return await client.post(
                "/api/voice/transcribe", content=upload(),
                headers={"Content-Type": "application/octet-stream"},
            )
    resp = asyncio.run(go())
    assert observed == [None]
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "request_too_large"
    # Privacy boundary stays code-only. The Korean copy is asserted below in
    # the shipped locale and exercised in the composer runtime harness.
    assert resp.json()["error"] == {
        "code": "request_too_large", "message": "request_too_large"
    }


def test_declared_over_limit_refused_before_stream_is_read():
    from starlette.requests import Request
    read_called = []
    async def do_not_read():
        read_called.append(True)
        raise AssertionError("reader must not be used")
    # A valid declared size above 25 MB is rejected before accessing receive.
    scope = {
        "type": "http", "method": "POST", "path": "/api/voice/transcribe",
        "app": Starlette(),
        "headers": [
            (b"content-type", b"application/octet-stream"),
            (b"content-length", str(voice.GROQ_DIRECT_ATTACHMENT_BYTES + 1).encode()),
        ],
    }
    async def receive():
        await do_not_read()
    response = asyncio.run(voice.voice_transcribe(Request(scope, receive=receive)))
    assert response.status_code == 413
    assert json.loads(response.body)["error"]["code"] == "request_too_large"
    assert read_called == []


def test_413_refusal_is_code_only_and_shipped_locale_preserves_korean_guidance():
    """The public response remains private; the same Korean copy lives in UI."""
    from pathlib import Path

    expected_ko = "녹음 파일은 25MB까지 보낼 수 있습니다. 녹음을 짧게 나누어 다시 시도해 주세요."
    expected_en = "Audio can be up to 25 MB. Record a shorter part and try again."
    for code in ("audio_too_large", "request_too_large"):
        response = voice._error(code, 413)
        assert response.status_code == 413
        assert json.loads(response.body) == {"error": {"code": code, "message": code}}

    assert json.loads(voice._error("invalid_audio", 400).body) == {
        "error": {"code": "invalid_audio", "message": "invalid_audio"}
    }
    app_root = Path(__file__).resolve().parents[1]
    for path in (app_root / "static" / "locale-chat.js",
                 app_root / "tests" / "fixtures" / "locale_merged.js"):
        shipped = path.read_text(encoding="utf-8")
        assert shipped.count(f'"voice-error-audio-size": "{expected_ko}"') == 1, path
        assert shipped.count(f'"voice-error-audio-size": "{expected_en}"') == 1, path
    composer = (app_root / "static" / "voice-composer.js").read_text(encoding="utf-8")
    for code in ("audio_too_large", "request_too_large"):
        assert f'"{code}": STATUS_KEYS.ERROR_AUDIO_SIZE' in composer


def test_recorded_wiring_preserves_bounded_server_codes_for_composer():
    """Safe 413 codes travel through fetch rejection into the localized UI."""
    from pathlib import Path

    wiring = (Path(__file__).resolve().parents[1] / "static" /
              "voice-stt-wiring.js").read_text(encoding="utf-8")
    assert 'const code = payload && payload.error && payload.error.code;' in wiring
    assert 'throw new Error(code || ERROR_CODES.TRANSCRIBE_FAILED);' in wiring
    assert 'emitError(reason === "audio_too_large" || reason === "request_too_large"' in wiring
    assert '? reason : ERROR_CODES.TRANSCRIBE_FAILED' in wiring


def test_live_token_and_browser_speech_have_no_new_audio_guard():
    assert voice.MAX_VOICE_LIVE_TOKEN_BYTES == 8 * 1024
    # The 25 MB limit must be attached to transcribe alone, not live-token.
    import inspect
    source = inspect.getsource(voice.voice_live_token)
    assert "GROQ_DIRECT_ATTACHMENT_BYTES" not in source
    assert "MAX_VOICE_TRANSCRIBE_BYTES" not in source
