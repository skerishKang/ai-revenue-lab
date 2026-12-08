"""#9559: COM2 구성(queue 래핑 저장소)에서 대화 옵션 PUT이 저장되는지 고정한다.

운영 COM2 앱은 PC_QUEUE_BACKEND=com2 설정에서 history_store를
QueueForwardingHistoryStore로 감싼다. 그 구성에서는 GET(대화 없음)이
200이어도 PUT이 503 conversation_options_unavailable이었다. 같은 구성으로
앱을 켜서 PUT → 200 → GET으로 되돌아오는 흐름을 검증한다.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from padiem_control_plane.model_tier_routes import TierRoute, TierRouteSnapshot

from app.local_cpython import build_app
from app.queue_store_proxy import QueueForwardingHistoryStore

ORIGIN = "http://127.0.0.1:8773"
PRIMARY = "fixture/first"
SECOND = "fixture/second"
CID_FALLBACK = "chat_" + "9" * 32


def _policy(**change):
    policy = {"depth_supported": True, "depth_default": "normal",
              "allowed_depths": ["off", "normal", "deep"],
              "input_default": 80, "input_max": 140}
    policy.update(change)
    return policy


class _Catalog:
    """Signed-catalog stand-in with the shape load_grade_options consumes."""

    def __init__(self):
        self.rows = {
            model_id: {
                "model_id": model_id, "name": label, "visible_tiers": ["max", "free"],
                "b14_enabled": True, "owner_excluded": False,
                "conversation_policy": {"free": _policy(), "max": _policy(), "admin": _policy()},
            }
            for model_id, label in [(PRIMARY, "시험 모델 하나"), (SECOND, "시험 모델 둘")]
        }

    async def conversation_catalog(self):
        return list(self.rows.values()), {}, {}


class _Routes:
    async def snapshot(self, workspace_id):
        return TierRouteSnapshot(workspace_id, 1, tuple(
            TierRoute("chat", tier, PRIMARY, SECOND, True) for tier in ("FREE", "MAX")
        ))


@pytest.fixture()
def com2_queue_app(tmp_path, monkeypatch):
    monkeypatch.setenv("PADIEM_LOCAL_DEV", "1")
    monkeypatch.setenv("PADIEM_CHAT_RUNTIME_MODE", "mock")
    monkeypatch.setenv("PADIEM_CHAT_AUTH_MODE", "password")
    monkeypatch.setenv("PADIEM_CHAT_COOKIE_SECURE", "false")
    monkeypatch.setenv("PADIEM_CHAT_WEB_PROVIDER", "off")
    monkeypatch.setenv("PADIEM_CHAT_LIVE_ENABLED", "false")
    monkeypatch.setenv("PADIEM_CHAT_PUBLIC_BASE_URL", ORIGIN)
    monkeypatch.setenv("PADIEM_CHAT_LOCAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PADIEM_CHAT_SESSION_SECRET", "test-local-secret-0123456789abcdef")
    # 운영 COM2와 같은 queue 배선 설정 이름들. 비밀값은 임시 파일의 시험값뿐이다.
    secret_file = tmp_path / "queue-service-secret.txt"
    secret_file.write_text("queue-service-secret-0123456789", encoding="utf-8")
    monkeypatch.delenv("PC_QUEUE_SERVICE_SECRET", raising=False)
    monkeypatch.setenv("PC_QUEUE_BACKEND", "com2")
    monkeypatch.setenv("PC_QUEUE_ORIGIN", "http://127.0.0.1:8830")
    monkeypatch.setenv("PADIEM_CHAT_QUEUE_ALLOW_LOOPBACK_HTTP", "1")
    monkeypatch.setenv("PC_QUEUE_SERVICE_SECRET_FILE", str(secret_file))
    monkeypatch.delenv("MESH_QUEUE_PC_DEVICE_KEYS", raising=False)

    app = build_app()
    # 이 시험은 운영 구성에서만 의미가 있다. 감싸기가 없으면 시험이 아니다.
    assert isinstance(app.state.history_store, QueueForwardingHistoryStore)

    async def _not_admin(user_id):
        return False

    app.state.b14_model_choice_resolver = _Catalog()
    app.state.central_model_route_store = _Routes()
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=_not_admin)
    app.state.b66_member_admin_store = SimpleNamespace(is_google_admin=_not_admin)
    with TestClient(app, base_url=ORIGIN, headers={"Origin": ORIGIN}) as client:
        yield client, app


def _conversation_id(client) -> str:
    stream = client.post(
        "/api/chat/stream",
        json={"messages": [{"role": "user", "content": "옵션 저장 확인"}]},
    )
    assert stream.status_code == 200, stream.text
    frames = [line[6:] for line in stream.text.splitlines() if line.startswith("data: ")]
    assert frames, stream.text
    done = json.loads(frames[-1])
    cid = done.get("conversation_id") or CID_FALLBACK
    assert cid.startswith("chat_")
    return cid


def test_put_options_persists_and_reads_back_on_com2_queue_store(com2_queue_app):
    client, _app = com2_queue_app
    registered = client.post("/api/auth/password/register", json={
        "email": "9559-owner@example.test", "password": "test-password-9559",
    })
    assert registered.status_code == 200, registered.text
    cid = _conversation_id(client)

    # 운영에서 200이던 대화 없는 GET과 같은 결으로 먼저 확인한다.
    listed = client.get("/api/chat/conversation-options", params={"tier": "free"})
    assert listed.status_code == 200, listed.text

    view = client.get(
        "/api/chat/conversation-options",
        params={"tier": "free", "conversation_id": cid},
    )
    assert view.status_code == 200, view.text
    payload = view.json()
    assert payload["models"], payload
    selection = payload["selection"]

    saved = client.put(
        "/api/chat/conversation-options",
        params={"tier": "free", "conversation_id": cid},
        json={
            "tier": selection.get("tier", "free"),
            "model": selection.get("model"),
            "basis": payload["models"][0]["basis"],
            "depth": "deep",
            "input_chars": selection.get("input_chars"),
        },
    )
    assert saved.status_code == 200, saved.text

    reread = client.get(
        "/api/chat/conversation-options",
        params={"tier": "free", "conversation_id": cid},
    )
    assert reread.status_code == 200, reread.text
    assert reread.json()["selection"]["depth"] == "deep", reread.text
