"""#4643 Chat/Claw live voice wiring: browser recognizer + Worker bridge contract.

These are offline tests. They exercise the wiring module's recognizer factory and
the Chat Worker bridge's fail-closed decisions with fakes only. They perform no
provider call, no real microphone access and no paid STT request.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
from _support.voice_static import code, script_order, source


def _node(script: str) -> str:
    result = subprocess.run(
        [sys.executable and "node", "-e", script],
        capture_output=True,
        text=True, encoding="utf-8",
        timeout=60,
        cwd=str(ROOT),
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


# ---------------------------------------------------------------------------
# Static wiring facts
# ---------------------------------------------------------------------------


def test_wiring_module_is_loaded_after_the_composer_it_wires():
    scripts = script_order()
    assert "./voice-stt-wiring.js" in scripts
    assert scripts.index("./voice-composer.js") < scripts.index("./voice-stt-wiring.js")


def test_wiring_module_calls_the_reviewed_composer_seam():
    js = source("voice-stt-wiring.js")
    # The wiring must go through registerRecognizerFactory, the only seam the
    # merged composer exposes, and must not reach into composer internals.
    assert "registerRecognizerFactory" in js


def test_browser_never_speaks_to_the_private_stt_worker_or_holds_a_key():
    executable = code("voice-stt-wiring.js")
    # No provider endpoint, no provider key, no direct call to the private
    # worker origin. Audio leaves only through the same-origin Chat route.
    assert "padiem-voice-stt" not in executable
    assert "generativelanguage" not in executable
    assert "api.groq.com" not in executable
    assert "PADIEM_GROQ_API_KEY" not in executable
    assert "PADIEM_GEMINI_API_KEY" not in executable
    assert '"/api/voice/transcribe"' in executable
    assert "/api/voice/transcribe" in executable
    # No provider auth header is ever constructed in the browser.
    assert "Authorization" not in executable


def test_wiring_never_sends_a_chat_message():
    js = source("voice-stt-wiring.js")
    for forbidden in ("composerForm.requestSubmit", "form.submit", "requestSubmit"):
        assert forbidden not in js


# ---------------------------------------------------------------------------
# Recognizer factory contract (offline, fakes only)
# ---------------------------------------------------------------------------


def test_recognizer_factory_returns_a_stop_handle():
    out = _node(
        """
        const m = require('./static/voice-stt-wiring.js');
        const factory = m.createRecognizerFactory({
          win: { MediaRecorder: function(){}, setTimeout, clearTimeout, Blob: function(){} },
          mediaDevices: null,
        });
        const session = factory({}, { generation: 1, sessionToken: 's1' });
        console.log(typeof session.stop);
        """
    )
    assert out == "function"


def test_recognizer_reports_permission_denial_without_throwing():
    out = _node(
        """
        const m = require('./static/voice-stt-wiring.js');
        const codes = [];
        const factory = m.createRecognizerFactory({
          win: { MediaRecorder: function(){}, setTimeout, clearTimeout, Blob: function(){} },
          mediaDevices: {
            getUserMedia: function () {
              const err = new Error('denied');
              err.name = 'NotAllowedError';
              return Promise.reject(err);
            },
          },
        });
        factory({ onError: function (c) { codes.push(c); } }, { generation: 1, sessionToken: 's1' });
        setTimeout(function () { console.log(codes.join(',')); }, 30);
        """
    )
    assert out == "permission-denied"


def test_recognizer_reports_unsupported_browser():
    out = _node(
        """
        const m = require('./static/voice-stt-wiring.js');
        const codes = [];
        const factory = m.createRecognizerFactory({
          win: { setTimeout, clearTimeout },
          mediaDevices: null,
        });
        factory({ onError: function (c) { codes.push(c); } }, { generation: 1, sessionToken: 's1' });
        setTimeout(function () { console.log(codes.join(',')); }, 30);
        """
    )
    assert out == "unsupported-browser"


def test_constants_match_reviewed_chunking_contract():
    out = _node(
        """
        const m = require('./static/voice-stt-wiring.js');
        console.log([m.RECORDED_MIN_CHUNK_MS, m.RECORDED_SILENCE_CUT_MS, m.RECORDED_MAX_CHUNK_MS].join(','));
        """
    )
    assert out == "4000,700,30000"


# ---------------------------------------------------------------------------
# Chat Worker bridge: fail-closed decisions
# ---------------------------------------------------------------------------


def _routes_module():
    import sys as _sys

    root = str(ROOT)
    if root not in _sys.path:
        _sys.path.insert(0, root)
    from app import voice_stt_routes

    return voice_stt_routes


def test_voice_routes_are_registered_on_the_app():
    app_source = source("app/app_factory.py")
    assert "voice_identity" in app_source
    assert "voice_transcribe" in app_source


def _voice_binary_request(raw=b"ABC", mime_type="audio/webm"):
    """Exercise the shipped public voice route with a real raw HTTP request."""
    import asyncio
    import httpx
    from starlette.applications import Starlette
    from starlette.routing import Route

    routes = _routes_module()
    app = Starlette(routes=[
        Route("/api/voice/transcribe", routes.voice_transcribe, methods=["POST"])
    ])
    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://unit.invalid",
        ) as client:
            return await client.post(
                "/api/voice/transcribe", content=raw,
                headers={"Content-Type": "application/octet-stream",
                         "x-padiem-audio-type": str(mime_type)},
            )
    return asyncio.run(run())


def test_transcribe_rejects_anonymous_caller_before_any_forward():
    routes = _routes_module()
    assert routes.GROQ_DIRECT_ATTACHMENT_BYTES == 25_000_000
    response = _voice_binary_request()
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "voice_signin_required"


def test_browser_fields_are_closed_and_no_authority_field_exists():
    routes = _routes_module()
    import inspect
    src = inspect.getsource(routes.voice_transcribe)
    assert 'media_type != "application/octet-stream"' in src
    assert 'GROQ_DIRECT_ATTACHMENT_BYTES' in src
    assert 'auth_session.product_id' in src and 'auth_session.session_id' in src
    # No product, tenant or cost value is projected from browser JSON fields.
    for forbidden in ('payload.get("product_id")', 'payload.get("tenant_id")',
                      'payload.get("entitlement")', 'payload.get("plan")'):
        assert forbidden not in src


def test_unsupported_browser_field_is_rejected():
    response = _voice_binary_request(
        b'{"audio_base64":"QUJD","product_id":"forged"}',
        "audio/webm",
    )
    # JSON is never parsed or granted an authority surface; no canonical
    # session means the fake still fails before any paid provider work.
    assert response.status_code == 401
    from starlette.applications import Starlette
    # A client cannot opt into a JSON audio envelope to supply authority.
    import asyncio
    import httpx
    routes = _routes_module()
    app = Starlette()
    from starlette.routing import Route
    app.router.routes.append(Route("/api/voice/transcribe", routes.voice_transcribe, methods=["POST"]))
    async def check():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="https://unit.invalid") as client:
            return await client.post("/api/voice/transcribe",
                                     content=b'{"audio_base64":"QUJD","product_id":"forged"}',
                                     headers={"Content-Type": "application/json"})
    rejected = asyncio.run(check())
    assert rejected.status_code == 415
    assert rejected.json()["error"]["code"] == "unsupported_media_type"


def test_invalid_audio_is_rejected_before_forwarding():
    for mime in ("text/html", "image/png", "audio/", "audio/a", ""):
        result = _voice_binary_request(b"ABC", mime)
        assert result.status_code == 400, mime
        assert result.json()["error"]["code"] == "invalid_audio"
    blank = _voice_binary_request(b"")
    assert blank.status_code == 400
    assert blank.json()["error"]["code"] == "invalid_audio"


def test_valid_audio_is_accepted_by_validation_then_blocked_by_login():
    response = _voice_binary_request(b"ABC", "audio/webm")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "voice_signin_required"


def test_mediarecorder_codec_parameter_envelope_is_accepted():
    """MIME parameters on real MediaRecorder Blob must be discarded."""
    recorded = b"\x1aE\xdf\xa3" + b"\x00" * 2044
    response = _voice_binary_request(recorded, "audio/webm;codecs=opus")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "voice_signin_required"


def test_media_type_parameters_cannot_smuggle_a_non_audio_type():
    for mime in ("text/html;codecs=opus", "audio/;codecs=opus", "", 123):
        rejected = _voice_binary_request(b"ABC", mime)
        assert rejected.status_code == 400, mime
        assert rejected.json()["error"]["code"] == "invalid_audio"


def test_utterance_id_is_bounded_and_never_used_for_authority():
    routes = _routes_module()
    assert routes._utterance_id({"utterance_id": "u1-2.3"}) == "u1-2.3"
    assert routes._utterance_id({"utterance_id": "bad id with spaces"}) is None
    assert routes._utterance_id({"utterance_id": "x" * 500}) is None


def test_identity_key_is_opaque_stable_and_secret_dependent():
    routes = _routes_module()

    class Settings:
        session_secret = "secret-a"

    a1 = routes._identity_key(Settings(), "sess-1")
    a2 = routes._identity_key(Settings(), "sess-1")
    assert a1 == a2 and a1
    # A different session must differ, and no session id may be recoverable.
    assert routes._identity_key(Settings(), "sess-2") != a1
    assert "sess-1" not in a1

    class Other(Settings):
        session_secret = "secret-b"

    assert routes._identity_key(Other(), "sess-1") != a1


def test_identity_key_is_empty_without_a_session_secret():
    routes = _routes_module()

    class Settings:
        session_secret = ""

    assert routes._identity_key(Settings(), "sess-1") == ""


def test_language_is_a_server_constant_not_a_browser_field():
    routes = _routes_module()
    app_source = source("app/voice_stt_routes.py")
    assert "VOICE_STT_LANGUAGE" in app_source
    assert routes.VOICE_STT_LANGUAGE == "auto"
    # The forwarded envelope carries exactly the STT contract's two fields.
    assert '"audio": raw_audio' in app_source
    assert "base64.b64encode(raw_body)" not in app_source
    assert '"language"' in app_source


def test_service_binding_transport_sends_both_opaque_clues():
    routes = _routes_module()
    seen = {}

    class FakeResponse:
        status = 200

        def __init__(self, payload):
            self._payload = payload

        async def text(self):
            return self._payload

    class FakeBinding:
        async def fetch(self, req):
            seen["headers"] = req["headers"]
            seen["body"] = req["body"]
            return FakeResponse(json.dumps({"text": "안녕하세요"}, ensure_ascii=False))

    class FakeRequest:
        def __init__(self, url, method, headers, body):
            self.url = url
            self.method = method
            self.headers = headers
            self.body = body

        @property
        def js_object(self):
            return {
                "url": self.url,
                "method": self.method,
                "headers": self.headers,
                "body": self.body,
            }

    import asyncio

    transport = routes.CloudflareVoiceSttServiceTransport(FakeBinding(), FakeRequest)
    status, raw = asyncio.run(
        transport.transcribe(
            body={"language": "auto", "mime_type": "audio/webm", "audio": b"ABC"},
            product_id="b62",
            session_id="sess-xyz",
        )
    )
    assert status == 200
    assert json.loads(raw.decode("utf-8"))["text"] == "안녕하세요"
    assert seen["headers"]["x-padiem-product-id"] == "b62"
    assert seen["headers"]["x-padiem-auth-session-id"] == "sess-xyz"
    assert seen["headers"]["Content-Type"] == "application/octet-stream"
    assert seen["headers"]["X-Padiem-Audio-Type"] == "audio/webm"
    assert seen["body"] == b"ABC"
    # The internal STT origin/path is never exposed to the browser.
    assert routes.STT_INTERNAL_ORIGIN.startswith("https://")


def test_voice_stt_service_binding_declared_and_missing_runtime_fails_closed():
    # The reviewed manifest includes the private service target. Until that
    # target is deployed and bound in Production, the API fails closed with 503.
    wrangler = source("wrangler.toml")
    assert 'binding = "VOICE_STT_SERVICE"' in wrangler
    assert 'service = "padiem-voice-stt"' in wrangler
    routes = _routes_module()
    app_source = source("app/voice_stt_routes.py")
    assert "voice_stt_unavailable" in app_source
    assert routes.IDENTITY_PATH == "/api/voice/identity"
    assert routes.TRANSCRIBE_PATH == "/api/voice/transcribe"


def test_permissions_policy_allows_microphone_on_self_origin_only():
    from app.worker_config import PERMISSIONS_POLICY

    assert "microphone=(self)" in PERMISSIONS_POLICY
    assert "camera=()" in PERMISSIONS_POLICY
    assert "geolocation=()" in PERMISSIONS_POLICY
    assert "microphone=*" not in PERMISSIONS_POLICY


def test_composer_tracks_an_identity_key_for_account_switch():
    composer = source("voice-composer.js")
    assert "identityKey" in composer
    assert "padiem:voice-identity" in composer
    # R1 moves the publisher, not the identity-free event contract (#3790).
    #7216 R5 step 4: this contract moved into chat-auth-module.js.
    module = source("chat-auth-module.js")
    assert "window.PadiemAuthSession.update(deps.authState, deps.authViewEpoch)" in module
    out = _node(r"""
        const events = [];
        global.window = {dispatchEvent: event => events.push(event)};
        global.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
        require('./static/auth-session.js');
        window.PadiemAuthSession.update({ready:true, authenticated:true,
          user:{email:'owner@example.test', name:'Owner'}, project_files_ready:true}, 7);
        console.log(JSON.stringify({events}));
    """)
    assert json.loads(out)["events"] == [{"type": "padiem:auth-state", "detail": {"authenticated": True, "generation": 7}}]


def test_4979_voice_idle_event_identity_and_mic_start():
    """No timer while idle; first identity read happens when the microphone is used.

    #261223: first screen does not prove voice identity. The auth/focus events
    before the first microphone use ask for nothing; the microphone run proves
    identity once, and after that a session/focus refresh still follows.
    """
    out = _node(r"""
        const v = require('./static/voice-stt-wiring.js');
        const listeners = {};
        let id = 'owner-a', hits = 0, micOpens = 0, registered;
        const doc = { hidden:false, addEventListener:(n,fn)=>(listeners[n]=fn),
          removeEventListener:(n)=>delete listeners[n], querySelector:()=>null };
        const win = {
          document:doc, MediaRecorder:function(){}, setTimeout, clearTimeout,
          navigator:{mediaDevices:{getUserMedia:()=>{micOpens++;return new Promise(()=>{});}}},
          addEventListener:(n,fn)=>(listeners[n]=fn),
          removeEventListener:(n)=>delete listeners[n],
          dispatchEvent:()=>{}, CustomEvent:function(n,p){this.type=n;this.detail=p.detail},
        };
        const composer={registerRecognizerFactory:(fn)=>{registered=fn}};
        const fetchImpl=(path)=>{
          if(path==='/health')return Promise.resolve({ok:true,json:()=>Promise.resolve({voice_stt_available:true})});
          hits++;
          return Promise.resolve({ok:true,json:()=>Promise.resolve({identity_key:id})});
        };
        const wiring=v.createVoiceSttWiring({win,doc,composer,fetchImpl,mediaDevices:win.navigator.mediaDevices,intervalMs:1});
        setTimeout(async()=>{
          const idle=hits;
          listeners['padiem:account-changed']();
          await new Promise(r=>setTimeout(r,5));
          const eventHits=hits;
          registered({}, {generation:1,sessionToken:'test'});
          await new Promise(r=>setTimeout(r,10));
          const afterMic={hits, identity:wiring.getIdentityKey()};
          id='owner-b';
          listeners['padiem:account-changed']();
          await new Promise(r=>setTimeout(r,10));
          const afterEvent={hits, identity:wiring.getIdentityKey()};
          console.log(JSON.stringify({idle,eventHits,afterMic,afterEvent,micOpens}));
          wiring.destroy();
        },25);
    """)
    result = json.loads(out)
    assert result["idle"] == 0
    assert result["eventHits"] == 0
    assert result["afterMic"] == {"hits": 1, "identity": "owner-a"}
    assert result["afterEvent"] == {"hits": 2, "identity": "owner-b"}
    assert result["micOpens"] == 1


def test_4979_voice_wiring_has_no_identity_interval():
    js = source("voice-stt-wiring.js")
    assert "pollHandle = win.setTimeout" not in js
    assert "win.setTimeout(poll" not in js
    assert 'listen(win, "focus", onAuthChange)' in js
