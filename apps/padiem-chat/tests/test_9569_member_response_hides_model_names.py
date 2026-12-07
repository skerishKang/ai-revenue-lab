"""#9569 서버 숨김 계약 — 회원 세션 응답에 실제 모델·공급 업체 이름 0건.

대상 응답: 모델 목록·대화 옵션 API, 대화 응답, 대화 기록, 오류 문구.
관리자 세션만 원본을 받는다. 등록된 모델 표시 이름 목록(시험 카탈로그의
이름과 식별자)으로 전수 검사한다.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from padiem_ai_core.conversation_bounds import current_turn_options
from padiem_control_plane.model_tier_routes import TierRoute, TierRouteSnapshot

from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.history import D1HistoryStore
from app.main import create_app
from app.model_policy import current_request_route_model

from _support.b66_conversation_isolation import D1Sqlite, OWNER, OTHER_OWNER, setup_database

ORIGIN = "https://chat.test"
OPTIONS = "/api/chat/conversation-options"
PRIMARY = "fixture/first"
SECOND = "fixture/second"
CID = "chat_" + "c" * 32
# 등록된 모델 표시 이름 목록과 식별자 — 회원 응답에 한 글자도 나가면 안 된다.
REGISTERED_MODEL_NAMES = ("시험 모델 하나", "시험 모델 둘", PRIMARY, SECOND)


def _policy(**change):
    return {"depth_supported": True, "depth_default": "normal",
            "allowed_depths": ["off", "normal", "deep"],
            "input_default": 80, "input_max": 140, **change}


class Catalog:
    def __init__(self):
        self.rows = {
            model_id: {
                "model_id": model_id, "name": label, "visible_tiers": ["max", "free"],
                "b14_enabled": True, "owner_excluded": False,
                "conversation_policy": {"free": _policy(), "max": _policy(), "admin": _policy()},
                "provider": "fixture-provider",
            }
            for model_id, label in [(PRIMARY, "시험 모델 하나"), (SECOND, "시험 모델 둘")]
        }
        self.toggles = {}

    async def conversation_catalog(self):
        return list(self.rows.values()), self.toggles, {}


class Routes:
    async def snapshot(self, workspace_id):
        return TierRouteSnapshot(workspace_id, 1, tuple(
            TierRoute("chat", tier, PRIMARY, SECOND, True) for tier in ("FREE", "MAX")
        ))


class LeakyReply:
    """내부 결과에 모델·공급 업체 이름을 일부러 실어 보내는 공급자 흉내."""

    def __init__(self):
        self.calls = []

    async def complete(self, messages, **_kwargs):
        self.calls.append((current_request_route_model(), current_turn_options()))
        return {
            "answer": "시험 답변",
            "model_id": PRIMARY,
            "model_name": "시험 모델 하나",
            "provider": "fixture-provider",
            "metadata": {"selected_model": SECOND},
        }


@pytest.fixture
def scene(monkeypatch):
    from app import conversation_model_options as options
    from app import member_grade_access

    monkeypatch.setattr(member_grade_access, "_PC_TOOL_LIMITS_CACHE", {})

    async def admin(*, user_id):
        return user_id == OWNER

    db = setup_database()
    migration = Path(__file__).resolve().parents[1] / "migrations/159_conversation_model_options.sql"
    db.executescript(migration.read_text(encoding="utf-8"))
    db.execute(
        "INSERT INTO conversations(id,user_id,title,created_at,updated_at,product_scope) "
        "VALUES (?,?,?,?,?,?)", (CID, OTHER_OWNER, "시험 대화", "2026-12-06", "2026-12-06", "b62-chat"),
    )
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=ORIGIN,
        session_secret="test-member-response-signing-key",
    )
    app = create_app(settings=settings, history_store=D1HistoryStore(D1Sqlite(db)))
    app.state.central_model_route_store = Routes()
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=admin)
    app.state.b14_model_choice_resolver = Catalog()
    app.state.b14_client = LeakyReply()
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    async def verified(user_id):
        return user_id == OWNER
    app.state.b66_member_admin_store = SimpleNamespace(is_google_admin=verified)
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OTHER_OWNER, canonical_session_id="session_fixture_member"))
        yield client, app.state, settings
    db.close()


def _assert_no_model_names(text: str):
    for name in REGISTERED_MODEL_NAMES + ("fixture-provider",):
        assert name not in text, f"회원 응답에 실제 모델 이름이 나감: {name}"


def _chat(client, text, selection=None, *, tier="max"):
    payload = {"tier": tier, "messages": [{"role": "user", "content": text}]}
    if selection is not None:
        payload["conversation_options"] = selection
    return client.post("/api/chat", json=payload, headers={"Origin": ORIGIN})


def test_member_options_chat_history_and_errors_hide_model_names(scene):
    client, state, settings = scene

    # 1) 모델 목록·대화 옵션 API
    options = client.get(OPTIONS, params={"tier": "max"})
    assert options.status_code == 200, options.text
    _assert_no_model_names(options.text)
    view = options.json()
    assert view["show_models"] is False
    assert all(row["label"] is None and row["ref"] is None for row in view["models"])

    # 대화에 생각을 깊게 저장해도 모델 이름은 나가지 않는다.
    saved = client.put(OPTIONS, params={"tier": "max", "conversation_id": CID},
                       json={"depth": "deep"}, headers={"Origin": ORIGIN})
    assert saved.status_code == 200, saved.text
    _assert_no_model_names(saved.text)

    # 2) 대화 응답 (공급자가 내부 결과에 이름을 실어 보내도 공개 투영이 막는다)
    reply = _chat(client, "안녕하세요")
    assert reply.status_code == 200, reply.text
    _assert_no_model_names(reply.text)

    # 3) 오류 문구 (입력 길이 초과)
    over = _chat(client, "가" * 119 + "끝")
    assert over.status_code == 422, over.text
    _assert_no_model_names(over.text)

    # 4) 대화 기록
    detail = client.get(f"/api/conversations/{CID}")
    assert detail.status_code == 200, detail.text
    _assert_no_model_names(detail.text)

    # 관리자 세션은 원본을 받는다.
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER, canonical_session_id="session_fixture_admin"))
    admin_view = client.get(OPTIONS, params={"tier": "max"})
    assert admin_view.status_code == 200, admin_view.text
    assert [row["label"] for row in admin_view.json()["models"]] == ["시험 모델 하나", "시험 모델 둘"]
    assert admin_view.json()["show_models"] is True
