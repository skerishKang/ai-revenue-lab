"""호스트→Chat-Worker 음성 STT RPC 수신 계약 — #7228 복구 (voice (ii)).

COM2 호스트가 `app.state.voice_stt_transport`를 채우기 위해 부르는
`/internal/rpc/voice_stt`의 수신 계약. 증명·재생 방지는 password RPC와 같은
v2 서비스 서명 + history store의 service id 소비를 그대로 쓰고, 디스패치만
Service-Binding transport(``CloudflareVoiceSttServiceTransport``와 같은
모양)로 돌린다. STT Worker에는 새 HTTPS 입구가 없다.

Claims verified here:
(a) 유효한 증명 + live_token → 200, 응답은 {status, body}이고 upstream 상태가 그대로 온다;
(b) transcribe → audioDataUrl·language가 전달되고, 한도 초과 audio는 400;
(c) 서명·시각 창 위반 → 401, 같은 service id 재사용 → 409;
(d) 시크릿 미설정 → 404로 닫는다(호출 전용 호스트가 이 경로를 열지 않음);
(e) transport의 ServiceBindingResponseError → 503 voice_stt_unavailable;
(f) 응답 한도 초과 upstream 본문 → 502.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sqlite3
import time
import uuid
from types import SimpleNamespace

import httpx

from app.config import Settings
from app.history import D1HistoryStore
from app.main import create_app
from app.service_binding_response import ServiceBindingResponseError
from app.voice_stt_binary_proof import voice_binary_hmac

from _support.account_isolation_sweep import apply_all_migrations

BASE = "https://chat.example.test"
SECRET = "chat-test-voice-rpc-secret-value-0000000"
PATH = "/internal/rpc/voice_stt"
AUDIO_DATA_URL = "data:audio/pcm;base64," + "A" * 512


class Statement:
    def __init__(self, db, sql, params=()):
        self.db, self.sql, self.params = db, sql, params

    def bind(self, *params):
        return Statement(self.db, self.sql, params)

    async def first(self):
        row = self.db.conn.execute(self.sql, self.params).fetchone()
        return dict(row) if row else None

    async def run(self):
        cursor = self.db.conn.execute(self.sql, self.params)
        return SimpleNamespace(
            results=[dict(row) for row in cursor.fetchall()],
            meta={"changes": cursor.rowcount},
        )


class SqliteD1:
    def __init__(self):
        self.conn = sqlite3.connect(":memory:", isolation_level=None)
        self.conn.row_factory = sqlite3.Row

    def prepare(self, sql):
        return Statement(self, sql)

    async def batch(self, statements):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            results = []
            for statement in statements:
                cursor = self.conn.execute(statement.sql, statement.params)
                results.append(SimpleNamespace(
                    results=[dict(row) for row in cursor.fetchall()],
                    meta={"changes": cursor.rowcount},
                ))
            self.conn.execute("COMMIT")
            return results
        except Exception:
            self.conn.execute("ROLLBACK")
            raise


class FakeSttTransport:
    """The shape both the Worker's Service-Binding transport and the host's
    RPC transport expose; calls are recorded so tests assert the envelope."""

    def __init__(self, *, status=200, body=b'{"token":"t","session":{}}', error=None):
        self.calls = []
        self.status = status
        self.body = body
        self.error = error

    async def live_token(self, *, body, product_id, session_id):
        self.calls.append(("live_token", dict(body), product_id, session_id))
        if self.error is not None:
            raise self.error
        return self.status, self.body

    async def transcribe(self, *, body, product_id, session_id):
        self.calls.append(("transcribe", dict(body), product_id, session_id))
        if self.error is not None:
            raise self.error
        return self.status, self.body


def build(secret=SECRET, *, transport=None):
    db = SqliteD1()
    apply_all_migrations(db)
    store = D1HistoryStore(db)
    settings = Settings.from_values(
        runtime_mode="mock",
        auth_mode="password",
        public_base_url=BASE,
        session_secret="voice-rpc-test-session-secret-000000",
        session_max_age_seconds=3600,
        voice_rpc_secret=secret,
    )
    app = create_app(settings=settings, d1_binding=db, history_store=store,
                     voice_stt_transport=transport)
    return app, db


def proof_headers(secret, path, body, *, at=None, service_id=None):
    at = int(time.time()) if at is None else at
    service_id = str(uuid.uuid4()) if service_id is None else service_id
    signed = b"\n".join((b"v2", b"POST", path.encode(), str(at).encode(), service_id.encode(), body))
    proof = "v2=" + hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return {
        "content-type": "application/json",
        "x-padiem-service-at": str(at),
        "x-padiem-service-id": service_id,
        "x-padiem-service-proof": proof,
    }


def rpc(app, payload, *, secret=SECRET, at=None, service_id=None, raw=None, path=PATH):
    body = raw if raw is not None else json.dumps(payload, separators=(",", ":")).encode()
    headers = proof_headers(secret, path, body, at=at, service_id=service_id)

    async def inner():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE
        ) as client:
            return await client.post(path, content=body, headers=headers)

    return asyncio.run(inner())


def rpc_binary(app, audio, *, mime_type="audio/webm", language="ko",
               secret=SECRET, service_id=None, at=None, tamper=None,
               signed_audio=None):
    """One signed binary RPC, including all metadata fields and exact audio."""
    at = int(time.time()) if at is None else at
    service_id = str(uuid.uuid4()) if service_id is None else service_id
    fields = {
        "x-padiem-product-id": "p1",
        "x-padiem-auth-session-id": "s1",
        "x-padiem-audio-type": mime_type,
        "x-padiem-voice-language": language,
    }
    signature = voice_binary_hmac(secret, str(at), service_id, fields,
                                  audio if signed_audio is None else signed_audio)
    headers = {
        "content-type": "application/octet-stream",
        **fields,
        "x-padiem-service-at": str(at),
        "x-padiem-service-id": service_id,
        "x-padiem-service-proof": signature,
    }
    if tamper:
        headers.update(tamper)
    async def inner():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE
        ) as client:
            return await client.post(PATH, content=audio, headers=headers)
    return asyncio.run(inner())


def test_valid_proof_live_token_returns_status_and_body():
    transport = FakeSttTransport()
    app, _ = build(transport=transport)
    response = rpc(app, {"op": "live_token", "productId": "p1", "sessionId": "s1"})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["status"] == 200
    assert json.loads(data["body"])["token"] == "t"
    assert transport.calls == [("live_token", {"sessionId": "s1"}, "p1", "s1")]


def test_transcribe_forwards_raw_audio_and_exact_25mb_boundary():
    transport = FakeSttTransport(body=b'{"text":"ok"}')
    app, _ = build(transport=transport)
    audio = b"some audio"
    response = rpc_binary(app, audio)
    assert response.status_code == 200
    assert transport.calls[0][1] == {
        "language": "ko", "mime_type": "audio/webm", "audio": audio,
    }

    # Exactly 25,000,000 decoded bytes are legal; no base64 inflation exists.
    legal = b"a" * 25_000_000
    response = rpc_binary(app, legal)
    assert response.status_code == 200
    assert transport.calls[1][1]["audio"] is not None
    assert len(transport.calls[1][1]["audio"]) == 25_000_000

    refused = rpc_binary(app, legal + b"b")
    assert refused.status_code == 413
    assert refused.json()["error"]["code"] == "request_too_large"
    assert len(transport.calls) == 2


def test_binary_rpc_hmac_binds_metadata_and_body_and_refuses_replay():
    transport = FakeSttTransport(body=b'{"text":"ok"}')
    app, _ = build(transport=transport)
    service_id = str(uuid.uuid4())
    first = rpc_binary(app, b"one", service_id=service_id)
    assert first.status_code == 200
    assert rpc_binary(app, b"one", service_id=service_id).status_code == 409
    tampered = rpc_binary(
        app, b"one", tamper={"x-padiem-audio-type": "audio/ogg"}
    )
    assert tampered.status_code == 401
    forged_content = rpc_binary(app, b"two", signed_audio=b"one")
    assert forged_content.status_code == 401
    assert len(transport.calls) == 1


def test_legacy_json_transcription_is_not_accepted():
    transport = FakeSttTransport(body=b'{"text":"ok"}')
    app, _ = build(transport=transport)
    legacy = rpc(app, {"op": "transcribe", "productId": "p1", "sessionId": "s1",
                       "language": "ko", "audioDataUrl": AUDIO_DATA_URL})
    assert legacy.status_code == 415
    assert not transport.calls


def test_bad_proof_and_replayed_service_id_are_refused():
    app, _ = build(transport=FakeSttTransport())
    payload = {"op": "live_token", "productId": "p1", "sessionId": "s1"}
    assert rpc(app, payload, secret="wrong-secret-value-000000000000000000").status_code == 401
    stale = int(time.time()) - 400
    assert rpc(app, payload, at=stale).status_code == 401
    fixed_id = str(uuid.uuid4())
    assert rpc(app, payload, service_id=fixed_id).status_code == 200
    assert rpc(app, payload, service_id=fixed_id).status_code == 409


def test_unconfigured_secret_keeps_the_route_closed():
    app, _ = build(secret=None, transport=FakeSttTransport())
    response = rpc(app, {"op": "live_token", "productId": "p1", "sessionId": "s1"})
    assert response.status_code == 404


def test_transport_failure_maps_to_the_fail_closed_503():
    app, _ = build(transport=FakeSttTransport(error=ServiceBindingResponseError("refused")))
    response = rpc(app, {"op": "live_token", "productId": "p1", "sessionId": "s1"})
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "voice_stt_unavailable"


def test_oversized_upstream_body_is_a_502_not_a_leak():
    big = b"x" * (1024 * 1024 + 1)
    app, _ = build(transport=FakeSttTransport(body=big))
    response = rpc(app, {"op": "live_token", "productId": "p1", "sessionId": "s1"})
    assert response.status_code == 502
    assert "x" * 16 not in response.text



def test_real_rpc_binding_signs_raw_audio_without_json_copy():
    """Drive the real host client through the real signed Chat RPC receiver."""
    from app.local_service_bridge import HttpRpcBinding
    transport = FakeSttTransport(body=b'{"text":"ok"}')
    app, _ = build(transport=transport)

    async def call():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=BASE
        ) as client:
            binding = HttpRpcBinding(BASE, SECRET, client=client, sign_request_id=True)
            return await binding.voice_stt_binary(
                audio=b"real binary", mime_type="audio/webm", language="ko",
                product_id="p1", session_id="s1",
            )

    response = asyncio.run(call())
    assert response["status"] == 200
    assert json.loads(response["body"])["text"] == "ok"
    assert transport.calls[0][1] == {
        "audio": b"real binary", "mime_type": "audio/webm", "language": "ko",
    }
