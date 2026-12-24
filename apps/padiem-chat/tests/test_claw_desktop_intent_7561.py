"""#7561 — a screen step the model chooses is held to the checks of the owner's own sentence."""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from app import oracle_mesh_read_return_routes as routes          # noqa: E402

import test_4139_mesh_desktop as desktop                           # noqa: E402


# ── a step the model chooses never starts input on its own ─────────────────

SECRET = "s" * 32


class QueueClient:
    """The one declared store door the Chat side is allowed to use."""

    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.calls: list[tuple[str, dict]] = []

    async def call(self, method, **arguments):
        self.calls.append((method, arguments))
        if self.fail:
            raise RuntimeError("queue unreachable")
        return True


class RunHistory(desktop.History):
    def __init__(self, action):
        super().__init__()
        self.action = action

    async def get_claw_run(self, user_id, run_id):
        row = await super().get_claw_run(user_id, run_id)
        return None if row is None else {**row, "action": self.action}


def _loop_step(action, payload):
    state = desktop._state()
    desktop._attach_engine_identity(state)
    state.claw_engine_desktop_secret = SECRET
    state.history_store = RunHistory(action)
    state.queue_client = QueueClient()
    request = desktop.Request({**payload, "subject_id": "sub_verified",
                               "run_id": desktop.RUN, "device_id": None,
                               "call_ref": "desktop-step-1"}, state)
    timestamp = str(int(time.time()))
    request.headers["X-Claw-Engine-Time"] = timestamp
    request.headers["X-Claw-Engine-Proof"] = hmac.new(
        SECRET.encode(), timestamp.encode() + b"." + request._data, hashlib.sha256,
    ).hexdigest()
    response = asyncio.run(routes.oracle_mesh_engine_desktop_call(request))
    return response, state


@pytest.mark.parametrize("payload", [
    {"desktop_op": "desktop:type", "desktop_text": "hello"},
    {"desktop_op": "desktop:keys\nenter"},
    {"desktop_op": "desktop:click\n960,540"},
])
def test_model_input_in_a_screen_view_run_is_refused(payload):
    # The owner only asked to see the screen; the model cannot start input.
    response, state = _loop_step("txt_read", payload)
    assert response.status_code == 403, response.body
    assert json.loads(response.body)["error"]["code"] == "desktop_input_not_requested"
    assert state.history_store.rows == {} and state.queue_client.calls == []


def test_model_capture_in_a_screen_view_run_still_runs():
    response, state = _loop_step("txt_read", {"desktop_op": "desktop:capture"})
    assert response.status_code == 200, response.body
    assert len(state.history_store.rows) == 1


@pytest.mark.parametrize("text,code", [
    ("내 비밀번호는 abcd1234", "desktop_exception_needs_owner"),
    ("rm -rf 삭제", "desktop_exception_needs_owner"),
    ("첫째 줄\n둘째 줄", "desktop_value_needs_confirmation"),
    ("가" * 201, "desktop_value_needs_confirmation"),
])
def test_model_typed_value_gets_the_owner_sentence_checks(text, code):
    response, state = _loop_step("desktop_task",
                                 {"desktop_op": "desktop:type", "desktop_text": text})
    assert response.status_code == 403, response.body
    assert json.loads(response.body)["error"]["code"] == code
    assert state.history_store.rows == {} and state.queue_client.calls == []


def test_model_input_inside_the_owner_desktop_task_still_runs():
    response, state = _loop_step("desktop_task",
                                 {"desktop_op": "desktop:type", "desktop_text": "hello"})
    assert response.status_code == 200, response.body
    assert [call[1]["text"] for call in state.queue_client.calls] == ["hello"]
