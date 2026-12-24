"""The production deploy gate asks /api/chat/stream as a guest; the app must give the answer it waits for."""
from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import re

from starlette.testclient import TestClient

from app import chat_routes
from app.app_factory import create_app
from app.config import Settings

GATE = Path(__file__).resolve().parents[3] / ".github/workflows/b62-production-code-deploy-gate.yml"
ORIGIN = "https://chat.padiem.net"


def _sent() -> dict:
    step = GATE.read_text(encoding="utf-8").split('chat_diag="', 1)[1].split("CHAT_STREAM_PREDISPATCH_GUEST_POST=PASS", 1)[0]
    assert "/api/chat/stream" in step and 'test "${chat_diag_status}" = "401"' in step
    assert '.error.code == "login_required"' in step
    return json.loads(re.search(r"-d '([^']+)'", step)[1])


def _ask():
    class Model:
        calls = 0

        def __getattr__(self, name):
            type(self).calls += 1
            raise AssertionError("a guest reached the model: " + name)

    settings = dataclasses.replace(Settings(public_base_url=ORIGIN), runtime_mode="live")
    app = create_app(settings)
    app.state.b14_client = Model()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post("/api/chat/stream", json=_sent(), headers={"Origin": ORIGIN})
    assert Model.calls == 0
    return response


def test_a_guest_is_refused_with_exactly_the_answer_the_gate_waits_for():
    response = _ask()
    assert response.status_code == 401
    body = response.json()
    assert set(body) == {"error"} and set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == "login_required"


def test_without_the_sign_in_check_the_gate_fails_and_still_calls_no_model(monkeypatch):
    # The route goes on as if somebody had signed in; the administrator tier stops it.
    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "0" * 32)
    response = _ask()
    assert response.status_code in (403, 503)
    assert response.json()["error"]["code"] != "login_required"
