"""Owner policy, request admission and existing conversation rows, using fixtures only."""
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
from _support.work_lane_body import work_lane_body  # noqa: F401

pytestmark = pytest.mark.usefixtures("work_lane_body")  # 작업 길의 몸통을 HTTP로 부른다

ORIGIN = "https://chat.test"
OPTIONS = "/api/chat/conversation-options"
PRIMARY = "fixture/first"
SECOND = "fixture/second"
CID = "chat_" + "c" * 32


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


class Reply:
    def __init__(self):
        self.calls = []

    async def complete(self, messages, **_kwargs):
        self.calls.append((current_request_route_model(), current_turn_options(), messages[-1]["content"]))
        return {"answer": "시험 답변"}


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
        session_secret="test-conversation-session-signing-key",
    )
    app = create_app(settings=settings, history_store=D1HistoryStore(D1Sqlite(db)))
    app.state.central_model_route_store = Routes()
    app.state.central_model_admin_authorizer = SimpleNamespace(is_global_model_admin=admin)
    app.state.b14_model_choice_resolver = Catalog()
    app.state.b14_client = Reply()
    monkeypatch.setattr(options, "ADMIN_B14_MODEL_ID", PRIMARY)
    async def verified(user_id):
        return user_id == OWNER
    app.state.b66_member_admin_store = SimpleNamespace(is_google_admin=verified)
    with TestClient(app, base_url=ORIGIN) as client:
        client.cookies.set(SESSION_COOKIE, create_session_token(settings, OTHER_OWNER, canonical_session_id="session_fixture_member"))
        yield client, app.state, settings
    db.close()


def _chat(client, text, selection=None, *, tier="max", route="/api/chat"):
    payload = {"tier": tier, "messages": [{"role": "user", "content": text}]}
    if selection is not None:
        payload["conversation_options"] = selection
    return client.post(route, json=payload, headers={"Origin": ORIGIN})


def test_app_enforces_server_range_before_provider(scene):
    client, state, _settings = scene
    state.b14_model_choice_resolver.rows[PRIMARY]["conversation_policy"]["max"] = _policy(
        allowed_depths=["normal"],
    )
    # Model refs, role and the length the user claims never grant authority.
    outside = {"depth": "deep", "input_chars": 999, "administrator": True}
    assert _chat(client, "현재도 보통으로 요청합니다.", outside).status_code == 200
    model_id, options, text = state.b14_client.calls[-1]
    assert model_id == PRIMARY and text == "현재도 보통으로 요청합니다."
    # #9653: the clamped depth travels as the concrete grade default, not
    # null-for-default, so received == applied == shown after re-read.
    assert options.depth == "normal" and options.input_chars is None and not options.administrator
    over = _chat(client, "가" * 81, outside)
    assert over.status_code == 422 and over.json()["error"]["code"] == "input_too_long"
    assert "80자" in over.text and "나눠 보내" in over.text
    assert len(state.b14_client.calls) == 1


def test_allowed_values_dispatch_the_exact_turn_and_new_thread_uses_defaults(scene):
    client, state, _settings = scene
    # #9569: 회원(max) 세션에는 실제 모델 이름 없이 등급만 간다. 모델 고르기와
    # 입력 길이는 보이지 않고, 허용된 생각 깊이만 서버 규칙으로 적용된다.
    view = client.get(OPTIONS, params={"tier": "max"}).json()
    first, second = view["models"]
    assert first["label"] is None and second["label"] is None
    assert first["ref"] is None and second["ref"] is None
    assert view["show_models"] is False and view["administrator"] is False
    assert "시험 모델" not in client.get(OPTIONS, params={"tier": "max"}).text
    text = "가" * 119 + "끝"
    assert _chat(client, text, {"depth": "deep", "input_chars": 120}).status_code == 200
    model_id, options, sent_text = state.b14_client.calls[-1]
    assert (model_id, options.depth, options.input_chars, sent_text) == (PRIMARY, "deep", 120, text)
    assert _chat(client, "새 대화", {}).status_code == 200
    assert state.b14_client.calls[-1][0] == PRIMARY
    # #9653: a new thread carries the concrete default depth on the wire.
    assert state.b14_client.calls[-1][1].depth == "normal"
    # 관리자 세션만 원본 모델 이름·모델 고르기를 받는다.
    _, _, settings = client, state, scene[2]
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER, canonical_session_id="session_fixture_admin"))
    admin_view = client.get(OPTIONS, params={"tier": "max"}).json()
    assert [row["label"] for row in admin_view["models"]] == ["시험 모델 하나", "시험 모델 둘"]
    assert admin_view["show_models"] is True and admin_view["models"][1]["ref"]
    assert _chat(client, text, {"model": admin_view["models"][1]["ref"], "depth": "deep", "input_chars": 120}).status_code == 200
    model_id, options, sent_text = state.b14_client.calls[-1]
    # 관리자는 입력 길이에 회원 상한이 걸리지 않으므로(input_length 규칙) 120은
    # 기본값과 같아져 None으로 정리된다. 모델 선택과 깊이는 그대로 적용된다.
    assert (model_id, options.depth, options.input_chars, sent_text) == (SECOND, "deep", None, text)


def test_grade_switch_and_owner_scoped_saved_choices_reset(scene):
    client, state, settings = scene
    # #9653: a member naming a lower tier gets the verified grade's policies
    # (the grade the turn applies), so the picker cannot show another
    # grade's depth default that the turn would discard or clamp silently.
    member_free = client.get(OPTIONS, params={"tier": "free"})
    assert member_free.json()["tier"] == "max"
    assert len(member_free.json()["models"]) == 2 and "시험 모델" not in member_free.text
    assert PRIMARY not in member_free.text and SECOND not in member_free.text
    # Grade switching itself is an administrator choice; the free toggle
    # still gates how many models that grade expands to.
    catalog = state.b14_model_choice_resolver
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER, canonical_session_id="session_fixture_admin"))
    assert len(client.get(OPTIONS, params={"tier": "free"}).json()["models"]) == 1
    catalog.toggles["free"] = True
    assert len(client.get(OPTIONS, params={"tier": "free"}).json()["models"]) == 2
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OTHER_OWNER, canonical_session_id="session_fixture_member"))

    query = {"tier": "max", "conversation_id": CID}
    view = client.get(OPTIONS, params=query)
    assert view.status_code == 200, view.text
    # #9569: 회원 세션은 모델 참조를 받지 못하므로 저장되는 선택도 모델 없이
    # 생각 깊이만이다. 관리자 세션에서만 모델 참조가 오간다.
    assert view.json()["models"][1]["ref"] is None
    selection = {"depth": "deep"}
    write = client.put(OPTIONS, params=query, json=selection, headers={"Origin": ORIGIN})
    assert write.status_code == 200, write.text
    assert client.get(OPTIONS, params=query).json()["selection"]["depth"] == "deep"
    # #9653: the no-conversation selection carries the concrete default.
    assert client.get(OPTIONS, params={"tier": "max"}).json()["selection"]["depth"] == "normal"

    settings_row = catalog.rows[SECOND]["conversation_policy"]
    settings_row["max"] = _policy(allowed_depths=["normal"], input_max=100)
    narrowed = client.get(OPTIONS, params=query).json()
    # #9569: 회원 선택은 기본 모델(첫 행) 기준으로 정규화되므로, 둘째 모델의
    # 정책이 좁아지더라도 첫 행 깊이는 그대로다. 좁힘은 둘째 행 선택지에 보인다.
    assert narrowed["selection"]["depth"] == "deep"
    assert narrowed["models"][1]["depth_choices"] == ["normal"]

    catalog.rows[SECOND]["b14_enabled"] = False
    disabled = client.get(OPTIONS, params=query).json()
    assert len(disabled["models"]) == 1 and disabled["selection"]["model"] is None
    assert client.put(OPTIONS, params=query, json=selection, headers={"Origin": "https://foreign.invalid"}).status_code == 403
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER, canonical_session_id="session_fixture_admin"))
    assert client.get(OPTIONS, params=query).status_code == 404
    # 관리자 세션은 원본 모델 이름을 받는다. 둘째 모델은 비활성화된 상태라
    # 목록에 하나만 남고, 그 이름·참조가 그대로 간다. 모델이 하나뿐이라
    # choose_model이 꺼지면 이름도 비어 있는 기존 계약을 따른다.
    catalog.rows[SECOND]["b14_enabled"] = True
    admin_view = client.get(OPTIONS, params={"tier": "max"})
    assert admin_view.status_code == 200, admin_view.text
    admin_models = admin_view.json()["models"]
    assert [row["label"] for row in admin_models] == ["시험 모델 하나", "시험 모델 둘"]
    assert admin_view.json()["show_models"] is True and admin_models[0]["ref"]


def test_admin_uses_the_model_limit_without_a_member_length_cap(scene):
    client, state, settings = scene
    reply = _chat(client, "x" * 400, tier="admin")
    assert reply.status_code == 403
    client.cookies.set(SESSION_COOKIE, create_session_token(settings, OWNER, canonical_session_id="session_fixture_admin"))
    assert _chat(client, "x" * 8500, {"input_chars": 85}, tier="admin").status_code == 200
    sent = state.b14_client.calls[-1]
    assert sent[1].administrator and sent[1].input_chars is None and len(sent[2]) == 8500
    assert _chat(client, "x" * 8500, tier="max").status_code == 200
    assert state.b14_client.calls[-1][1].administrator


def test_stream_and_engine_intake_reject_before_dispatch(scene):
    client, state, _settings = scene
    from app.orchestration_bridge import B62EngineOrchestrationBridge
    from app.orchestration_routes import install_orchestration_routes

    install_orchestration_routes(client.app, B62EngineOrchestrationBridge(client=object(), store=object()))
    for route in ("/api/chat/stream", "/api/orchestration"):
        response = _chat(client, "가" * 81, {"input_chars": 5000}, route=route)
        assert response.status_code == 422, (route, response.text)
        assert response.json()["error"]["code"] == "input_too_long"
    assert not state.b14_client.calls
