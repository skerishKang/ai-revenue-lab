"""Verify common login, authenticated status and one small voice transcription."""

from __future__ import annotations

import base64
from http.client import HTTPException
import json
import os
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".github/scripts"))
from shared_login_client import SESSION_COOKIE, SharedLoginError, login_session_cookie


ORIGIN = "https://chat.padiem.net"
# The edge refuses the default urllib agent (403), so the smoke names itself
# the way the B62 signed-in smoke does.
USER_AGENT = "PADIEM-chat-release-worker-smoke/1.0"
SAMPLE = Path(__file__).with_name("smoke_voice.wav.zlib.b64")


class SmokeError(RuntimeError):
    """A bounded message safe for the release transcript."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Keep the QA session cookie on the exact origin of the request.
        return None


def fetch_object(opener, request: Request, step: str) -> dict:
    try:
        with opener.open(request, timeout=45) as response:
            if response.status != 200:
                raise SmokeError(f"{step}:http_{response.status}")
            value = json.load(response)
    except HTTPError as error:
        raise SmokeError(f"{step}:http_{error.code}") from None
    except (OSError, HTTPException, ValueError):
        raise SmokeError(f"{step}:transport_or_json_failed") from None
    if not isinstance(value, dict):
        raise SmokeError(f"{step}:unexpected_response_shape")
    return value


def smoke(username: str, password: str) -> None:
    if not username or not password:
        raise SmokeError("qa_credentials_missing")
    try:
        sample = zlib.decompress(base64.b64decode(b"".join(SAMPLE.read_bytes().split()), validate=True))
    except (OSError, ValueError, zlib.error):
        raise SmokeError("voice_sample_unavailable") from None
    try:
        cookie = login_session_cookie(ORIGIN, username, password)
    except SharedLoginError:
        raise SmokeError("login_session_unavailable") from None
    if not cookie:
        raise SmokeError("login_session_unavailable")

    opener = build_opener(NoRedirect())
    headers = {"Origin": ORIGIN, "User-Agent": USER_AGENT, "Cookie": f"{SESSION_COOKIE}={cookie}"}
    status = fetch_object(opener, Request(ORIGIN + "/api/auth/status", headers=headers), "auth_status")
    if status.get("authenticated") is not True:
        raise SmokeError("auth_status:session_not_authenticated")
    print("WORKER_SMOKE_LOGIN=PASS")

    voice_request = Request(
        ORIGIN + "/api/voice/transcribe", data=sample, method="POST",
        headers={**headers, "Content-Type": "application/octet-stream", "X-Padiem-Audio-Type": "audio/wav"},
    )
    result = fetch_object(opener, voice_request, "voice_transcribe")
    text = result.get("text")
    if not isinstance(text, str) or not text.strip() or "error" in result:
        raise SmokeError("voice_transcribe:missing_transcription")
    print("WORKER_SMOKE_VOICE=PASS")


def main() -> int:
    try:
        smoke(os.environ.get("QA_SMOKE_USERNAME", ""), os.environ.get("QA_SMOKE_PASSWORD", ""))
    except SmokeError as error:
        print(f"WORKER_SMOKE=FAILED {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
