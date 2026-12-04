"""#9225: Groq file ceiling is consistent through the Chat voice bridge."""
from __future__ import annotations

import asyncio
import base64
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


def test_25mb_base64_decoded_bridge_admits_exact_and_refuses_plus_one():
    limit = voice.GROQ_DIRECT_ATTACHMENT_BYTES
    encoded = base64.b64encode(b"a" * limit).decode("ascii")
    assert len(encoded) == voice.MAX_AUDIO_BASE64_CHARS
    mime, admitted = voice._read_audio({"audio_base64": encoded, "mime_type": "audio/webm"})
    assert mime == "audio/webm" and admitted == encoded
    assert voice.MAX_VOICE_TRANSCRIBE_BYTES >= len(encoded) + len('{"audio_base64":""}')
    assert voice.VOICE_TRANSCRIBE_METADATA_BYTES == 65_536

    extra = base64.b64encode(b"a" * (limit + 1)).decode("ascii")
    with pytest.raises(ValueError, match="audio_too_large"):
        voice._read_audio({"audio_base64": extra, "mime_type": "audio/webm"})


def test_korean_413_guidance_is_a_fixed_safe_message():
    audio = voice._error("audio_too_large", 413)
    request = voice._error("request_too_large", 413)
    assert audio.status_code == 413 and request.status_code == 413
    for response in (audio, request):
        payload = json.loads(response.body)
        assert payload["error"]["code"] in ("audio_too_large", "request_too_large")
        assert "25MB" in payload["error"]["message"] or "다시" in payload["error"]["message"]
        assert "다시" in payload["error"]["message"]
    assert voice._error("invalid_audio", 400).status_code == 400


def test_live_token_and_browser_speech_have_no_new_audio_guard():
    assert voice.MAX_VOICE_LIVE_TOKEN_BYTES == 8 * 1024
    # The 25 MB limit must be attached to transcribe alone, not live-token.
    import inspect
    source = inspect.getsource(voice.voice_live_token)
    assert "GROQ_DIRECT_ATTACHMENT_BYTES" not in source
    assert "MAX_AUDIO_BASE64_CHARS" not in source
