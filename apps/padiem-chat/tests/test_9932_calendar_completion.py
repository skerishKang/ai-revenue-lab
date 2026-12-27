"""#9932: schedule-card check marks persist as completed_at on the item itself."""
from __future__ import annotations

from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

import app.calendar_routes as routes
from app.calendar_store import InMemoryCalendarStore


def _client(monkeypatch):
    async def workspace(_request, uid):
        # One shared workspace, two owners (#2952): ownership is what the
        # completion endpoint must enforce, not workspace separation.
        return "workspace_shared"

    monkeypatch.setattr(routes, "_require_owner", lambda request: request.headers.get("x-test-owner"))
    monkeypatch.setattr(routes, "_resolve_memory_workspace", workspace)
    app = Starlette(routes=[
        Route("/api/calendar/appointments", routes.calendar_appointments_create, methods=["POST"]),
        Route("/api/calendar/appointments/{appointment_id}", routes.calendar_appointment_manage, methods=["PUT", "DELETE"]),
        Route("/api/calendar/appointments/{appointment_id}/completion", routes.calendar_appointment_completion, methods=["POST"]),
        Route("/api/calendar/work-logs", routes.calendar_work_logs_create, methods=["POST"]),
        Route("/api/calendar/work-logs/{log_id}", routes.calendar_work_log_manage, methods=["PUT", "DELETE"]),
        Route("/api/calendar/work-logs/{log_id}/completion", routes.calendar_work_log_completion, methods=["POST"]),
    ])
    app.state.calendar_store = InMemoryCalendarStore()
    return TestClient(app)


def _appointment(client, headers):
    created = client.post("/api/calendar/appointments", json={
        "appointment_type": "date_only", "title": "Visit", "date": "2026-10-23",
    }, headers=headers)
    assert created.status_code == 201, created.text
    body = created.json()["appointment"]
    assert body["completed_at"] is None
    return body["calendar_item_id"].removeprefix("item_apt_"), body


def test_appointment_completion_roundtrip_and_put_preserves(monkeypatch):
    client = _client(monkeypatch)
    owner = {"x-test-owner": "alice"}
    ref, _ = _appointment(client, owner)
    path = f"/api/calendar/appointments/{ref}/completion"

    done = client.post(path, json={"completed": True}, headers=owner)
    assert done.status_code == 200, done.text
    assert done.json()["appointment"]["completed_at"]

    edited = client.put(f"/api/calendar/appointments/{ref}", json={"title": "Revised"}, headers=owner)
    assert edited.status_code == 200, edited.text
    assert edited.json()["appointment"]["completed_at"] == done.json()["appointment"]["completed_at"]

    cleared = client.post(path, json={"completed": False}, headers=owner)
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["appointment"]["completed_at"] is None


def test_work_log_completion_roundtrip(monkeypatch):
    client = _client(monkeypatch)
    owner = {"x-test-owner": "alice"}
    created = client.post("/api/calendar/work-logs", json={
        "title": "Daily record", "date": "2026-10-24", "content": "Original",
    }, headers=owner)
    assert created.status_code == 201, created.text
    assert created.json()["work_log"]["completed_at"] is None
    ref = created.json()["work_log"]["calendar_item_id"].removeprefix("item_log_")
    path = f"/api/calendar/work-logs/{ref}/completion"

    done = client.post(path, json={"completed": True}, headers=owner)
    assert done.status_code == 200, done.text
    assert done.json()["work_log"]["completed_at"]

    edited = client.put(f"/api/calendar/work-logs/{ref}", json={"title": "Edited"}, headers=owner)
    assert edited.json()["work_log"]["completed_at"] == done.json()["work_log"]["completed_at"]


def test_completion_scope_and_validation(monkeypatch):
    client = _client(monkeypatch)
    owner = {"x-test-owner": "alice"}
    foreign = {"x-test-owner": "bob"}
    ref, _ = _appointment(client, owner)
    path = f"/api/calendar/appointments/{ref}/completion"

    assert client.post(path, json={"completed": True}, headers=foreign).status_code == 403
    assert client.post(path, json={"completed": True}).status_code == 401
    assert client.post("/api/calendar/appointments/unknown/completion", json={"completed": True}, headers=owner).status_code == 404
    assert client.post(path, json={"completed": "yes"}, headers=owner).status_code == 400
    assert client.post(path, json={"completed": 1}, headers=owner).status_code == 400
    assert client.post(path, json={}, headers=owner).status_code == 400


def test_schedule_guide_carries_item_id_instruction():
    from padiem_ai_core.dispatch_preinstruction import MAIL_CARD_GUIDE

    assert '"card": "schedule"' in MAIL_CARD_GUIDE
    assert "appointment:" in MAIL_CARD_GUIDE
    assert "work_log:" in MAIL_CARD_GUIDE
    assert "모르면 글자만 쓰세요" in MAIL_CARD_GUIDE
