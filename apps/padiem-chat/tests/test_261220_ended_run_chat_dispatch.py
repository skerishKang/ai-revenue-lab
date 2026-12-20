"""An ended conversation run creates no PC dispatch (task 11 A).

The routes are called directly with the production authority wiring and a fake
store that only counts creations. A second double returns the closed row a
store produces when the run ends between the route's check and the save.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from app import oracle_mesh_dispatch as mesh_dispatch
from app.pc_run_dispatch_guard import SKIPPED_TURN_ENDED, closed_dispatch_row
from _support import pc_read_dispatch as support

OWNER = support.OWNER
RUN = support.RUN
DEVICE = support.DEVICE
NODE = support.NODE
WORKSPACE = support.WORKSPACE
ACCOUNT = support.ACCOUNT
ROOT = support.ROOT
READ_CALL = support.READ_CALL


class CountingHistory(support._History):
    def __init__(self):
        super().__init__()
        self.created = 0

    async def create_oracle_mesh_dispatch(self, **fields):
        self.created += 1
        return await super().create_oracle_mesh_dispatch(**fields)


class ClosedRaceHistory(CountingHistory):
    async def create_oracle_mesh_dispatch(self, **fields):
        self.created += 1
        return closed_dispatch_row(fields, background=fields.get("background") is True)


class _Request:
    def __init__(self, state):
        self.app = SimpleNamespace(state=state)


def _state(monkeypatch, history):
    state = support._state(monkeypatch, history)
    session = SimpleNamespace(session_id="sess-5015", tenant_id=WORKSPACE)

    async def verified(request):
        return session, None

    monkeypatch.setattr(mesh_dispatch, "_verified_owner_request", verified)
    monkeypatch.setattr(mesh_dispatch, "current_user_id", lambda request: OWNER)
    return state


def _body(response):
    return response.status_code, json.loads(response.body)


def _command(state, *, command="hostname.exe"):
    return asyncio.run(mesh_dispatch.dispatch_oracle_mesh_command_intent(
        _Request(state), command=command,
        wire={"run_id": RUN, "device_id": DEVICE, "confirmed": True},
    ))


def _file_read(state):
    return asyncio.run(mesh_dispatch.dispatch_oracle_mesh_file_read_intent(
        _Request(state),
        wire={"run_id": RUN, "device_id": DEVICE, "confirmed": True},
        trusted_owner=(SimpleNamespace(session_id="sess-5015", tenant_id=WORKSPACE), OWNER, WORKSPACE),
        tool_call_ref=READ_CALL, target={"node_ref": NODE, "device_id": DEVICE},
        root=ROOT, relative="meshcentral-padiem-trial.txt",
    ))


def _read(state):
    async def consent(*, session_id, device_id):
        return None

    state.control_plane_identity_authority.resolve_connector_enrollment_consent_for_device = consent
    return asyncio.run(mesh_dispatch.dispatch_oracle_mesh_read_intent(
        _Request(state),
        {"run_id": RUN, "device_id": DEVICE, "root_ref": "meshcentral_private_trial",
         "path_relative": "meshcentral-padiem-trial.txt", "confirmed": True},
    ))


def _desktop(state):
    return asyncio.run(mesh_dispatch.dispatch_oracle_mesh_desktop_intent(
        _Request(state), desktop_op="desktop:capture",
        wire={"run_id": RUN, "device_id": DEVICE, "confirmed": True},
        trusted_owner=(SimpleNamespace(session_id="sess-5015", tenant_id=WORKSPACE), OWNER, WORKSPACE),
    ))


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled", "timed_out"])
def test_an_ended_run_creates_no_command_dispatch_and_answers_closed(monkeypatch, status):
    history = CountingHistory()
    history.run_rows[RUN]["status"] = status
    state = _state(monkeypatch, history)
    code, body = _body(_command(state))
    assert code == 200, body
    assert body["ok"] is True
    dispatch = body["dispatch"]
    assert dispatch["run_id"] == RUN and dispatch["kind"] == "command"
    assert dispatch["state"] == "failed" and dispatch["termination"] == SKIPPED_TURN_ENDED
    assert dispatch["device_id"] == DEVICE and dispatch["user_mode"] is False
    assert history.created == 0 and history.rows == {}


def test_an_ended_run_creates_no_file_read_and_answers_closed(monkeypatch):
    history = CountingHistory()
    history.run_rows[RUN]["status"] = "completed"
    state = _state(monkeypatch, history)
    code, body = _body(_file_read(state))
    assert code == 200, body
    dispatch = body["dispatch"]
    assert dispatch["kind"] == "read" and dispatch["device_id"] == DEVICE
    assert dispatch["state"] == "failed" and dispatch["termination"] == SKIPPED_TURN_ENDED
    assert history.created == 0 and history.rows == {}


def test_an_ended_run_creates_no_desktop_dispatch_and_a_stopped_run_keeps_409(monkeypatch):
    history = CountingHistory()
    history.run_rows[RUN]["status"] = "failed"
    state = _state(monkeypatch, history)
    code, body = _body(_desktop(state))
    assert code == 200, body
    dispatch = body["dispatch"]
    assert dispatch["kind"] == "desktop"
    assert dispatch["state"] == "failed" and dispatch["termination"] == SKIPPED_TURN_ENDED
    assert history.created == 0 and history.rows == {}

    history.run_rows[RUN]["status"] = "cancelled"
    code, body = _body(_desktop(state))
    assert code == 409 and body["error"]["code"] == "oracle_mesh_run_stopped"
    assert history.created == 0 and history.rows == {}


def test_an_ended_run_creates_no_read_dispatch_and_answers_closed(monkeypatch):
    history = CountingHistory()
    history.run_rows[RUN]["status"] = "timed_out"
    state = _state(monkeypatch, history)
    code, body = _body(_read(state))
    assert code == 200, body
    dispatch = body["dispatch"]
    assert dispatch["kind"] == "read" and dispatch["device_id"] == DEVICE
    assert dispatch["state"] == "failed" and dispatch["termination"] == SKIPPED_TURN_ENDED
    assert history.created == 0 and history.rows == {}


@pytest.mark.parametrize("lane", ["command", "file_read", "desktop", "read"])
def test_a_live_run_still_creates_its_dispatch(monkeypatch, lane):
    history = CountingHistory()
    state = _state(monkeypatch, history)
    response = {"command": _command, "file_read": _file_read,
                "desktop": _desktop, "read": _read}[lane](state)
    code, body = _body(response)
    assert code == 200, body
    assert body["dispatch"]["state"] == "pending"
    assert "termination" not in body["dispatch"]
    assert history.created == 1 and len(history.rows) == 1


def test_a_store_race_that_closes_the_row_answers_closed_in_the_route(monkeypatch):
    history = ClosedRaceHistory()
    state = _state(monkeypatch, history)
    code, body = _body(_command(state))
    assert code == 200, body
    assert body["dispatch"]["state"] == "failed"
    assert body["dispatch"]["termination"] == SKIPPED_TURN_ENDED
    assert history.created == 1 and history.rows == {}
