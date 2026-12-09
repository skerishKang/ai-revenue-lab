"""#9653: shown depth == sent depth == server-applied depth == re-shown depth.

The picker derives its shown value from the conversation-options GET, the
turn carries conversation_options, the server normalizes and stores the
selection, and a later GET re-reads it. Each hop must agree on one concrete
depth. A depth the effective grade does not allow is clamped by the server,
and the stored selection (hence the re-shown value) carries the clamped
value instead of a null that each layer re-derived differently.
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
CID = "chat_" + "d" * 32


def _policy(**change):
    # max/admin default to deep; free defaults to normal and allows only it.
    return {"depth_supported": True, "depth_default": "deep",
            "allowed_depths": ["off", "normal", "deep"],
            "input_default": 80, "input_max": 140, **change}


def _free_policy(**change):
    return {"depth_supported": True, "depth_default": "normal",
            "allowed_depths": ["normal"],
            "input_default": 80, "input_max": 140, **change}


class Catalog:
    def __init__(self):
        self.rows = {
            model_id: {
                "model_id": model_id, "name": label, "visible_tiers": ["max", "free"],
                "b14_enabled": True, "owner_excluded": False,
                "conversation_policy": {
                    "free": _free_policy(), "max": _policy(), "admin": _policy(),
                },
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
        "VALUES (?,?,?,?,?,?)", (CID, OTHER_OWNER, "시험 대화", "2026-12-09", "2026-12-09", "b62-chat"),
    )
    settings = Settings.from_values(
        runtime_mode="mock", auth_mode="password", public_base_url=ORIGIN,
        session_secret="test-depth-match-session-signing-key",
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
        yield client, app.state
    db.close()


def _chat(client, text, selection=None, *, tier="max", cid=None):
    payload = {"tier": tier, "messages": [{"role": "user", "content": text}]}
    if selection is not None:
        payload["conversation_options"] = selection
    if cid is not None:
        payload["conversation_id"] = cid
    return client.post("/api/chat", json=payload, headers={"Origin": ORIGIN})


def test_new_chat_shown_default_is_sent_and_applied(scene):
    client, state = scene
    view = client.get(OPTIONS, params={"tier": "max"}).json()
    # The picker shows selection.depth (concrete), falling back to the first
    # row's depth_default; both must name the same depth here.
    assert view["selection"]["depth"] == "deep"
    assert view["models"][0]["depth_default"] == "deep"
    # Untouched send: the client posts the GET selection as-is.
    assert _chat(client, "기본 깊이로 보냅니다.", view["selection"]).status_code == 200
    assert state.b14_client.calls[-1][1].depth == "deep"
    # No selection at all: the server default is the same concrete depth.
    assert _chat(client, "선택 없이 보냅니다.").status_code == 200
    assert state.b14_client.calls[-1][1].depth == "deep"


def test_grade_clamp_is_stored_and_reread_as_the_shown_value(scene):
    client, state = scene
    state.b14_model_choice_resolver.rows[PRIMARY]["conversation_policy"]["max"] = _policy(
        depth_default="normal", allowed_depths=["normal"],
    )
    query = {"tier": "max", "conversation_id": CID}
    write = client.put(OPTIONS, params=query, json={"depth": "deep"}, headers={"Origin": ORIGIN})
    assert write.status_code == 200, write.text
    # The disallowed pick is clamped by the server and the stored (hence
    # re-shown) value is the clamped concrete depth, never a silent null.
    assert write.json()["selection"]["depth"] == "normal"
    assert client.get(OPTIONS, params=query).json()["selection"]["depth"] == "normal"
    assert _chat(client, "허용되지 않는 깊이로 보냅니다.", {"depth": "deep"}, cid=CID).status_code == 200
    assert state.b14_client.calls[-1][1].depth == "normal"


def test_picked_lower_tier_display_uses_effective_grade_and_pick_survives(scene):
    client, state = scene
    # The member's verified grade is max. Naming free must not surface the
    # free row's different default in the picker.
    view = client.get(OPTIONS, params={"tier": "free"}).json()
    assert view["tier"] == "max"
    assert view["selection"]["depth"] == "deep"
    assert view["models"][0]["depth_default"] == "deep"
    # An explicit pick carried under a different tier name is honored when
    # the effective grade allows it, instead of being discarded wholesale
    # on tier mismatch. Turn routing for a lower picked tier is unchanged.
    assert _chat(client, "다른 등급 이름으로 고릅니다.", {"tier": "free", "depth": "deep"}).status_code == 200
    assert state.b14_client.calls[-1][1].depth == "deep"
    # When the effective grade disallows it, the server clamps concretely.
    state.b14_model_choice_resolver.rows[PRIMARY]["conversation_policy"]["max"] = _policy(
        depth_default="normal", allowed_depths=["normal"],
    )
    assert _chat(client, "다른 등급 이름으로 다시 고릅니다.", {"tier": "free", "depth": "deep"}).status_code == 200
    assert state.b14_client.calls[-1][1].depth == "normal"
