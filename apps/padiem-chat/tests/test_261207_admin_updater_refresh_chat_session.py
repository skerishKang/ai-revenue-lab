"""#9528: 관리자 '업데이터 갱신 실행'은 Broker 등록 구성 없이 Chat 관리자 세션으로 동작한다.

운영 Chat 호스트에는 커넥터 소유자 등록 구성(`connector_owner_enrollment`)이 없어
`connector_enrollment_browser_csrf` 포트도 없다. 이 시험은 그 구성 그대로 앱을 세우고,
관리자 화면의 다른 쓰기와 같은 same-origin CSRF 가드 + Chat 관리자 세션 + 서버가 아는
소유자 세션(`maintenance_owner_context`)만으로 실행이 디스패치 1건을 만드는지 본다.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
from starlette.responses import JSONResponse

from app import pc_helper_registration_routes as routes
from app.auth import SESSION_COOKIE, create_session_token
from app.config import Settings
from app.d1_sqlite import SqliteD1
from app.main import create_app
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_helper_registration import SOURCE_SHA256, registration_command
from _support.ops_audit_helpers import OTHER, OWNER, database

ORIGIN = "https://chat.example.test"
CROSS_SITE_ORIGIN = "https://evil.example.test"
SUPPRESS_ORIGIN_HEADER = "X-Test-No-Origin"
SECRET = "issue-9528-admin-updater-refresh-session-secret-000000"
ADMIN = OWNER
PC = "node//admin-managed-pc"
UNMANAGED_PC = "node//not-in-admin-links"
LINK = "link-admin-managed"
TENANT = "tenant-fixture"
OLD = "b" * 64
READY = {
    "task_present": True, "install_dir_present": True, "pipe_open": True,
    "interactive_session": True, "helper_build": OLD[:12], "helper_sha256": OLD,
    "helper_status_present": True, "updater_source_present": True,
    "updater_source_sha256": OLD, "updater_task_present": True,
}


def _settings() -> Settings:
    return Settings.from_values(
        runtime_mode="mock",
        auth_mode="google",
        public_base_url=ORIGIN,
        google_client_id="unit-test-client.apps.googleusercontent.com",
        google_client_secret="unit-test-secret",
        session_secret=SECRET,
        session_max_age_seconds=3600,
    )


class _AuthReadyStore:
    async def get_user(self, user_id: str):
        return None

    async def list_projects(self, user_id: str):
        return []


class _AdminOnly:
    async def is_global_model_admin(self, *, user_id: str) -> bool:
        return user_id == ADMIN


class _Pairing:
    """The administrator's own links only; the second PC is not one of them."""

    async def list_active_device_ids(self):
        return [PC, UNMANAGED_PC]

    async def list_helper_update_preferences(self, *, user_id: str):
        assert user_id == ADMIN
        return [{"link_id": LINK, "mesh_node_id": PC}]


def _session():
    return SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                           subject=SimpleNamespace(subject_id="subject-fixture"))


def _owner_context(opened, *, fail=False, session=None):
    @asynccontextmanager
    async def owner(app, uid):
        assert uid == ADMIN
        opened.append(uid)
        if fail:
            raise ValueError("maintenance_owner_unresolved")
        yield session if session is not None else _session()

    return owner


async def _app_with_store():
    db, _ = database(full=True)
    store = D1MeshDeviceDriveStore(SqliteD1(db))
    received = datetime.now(timezone.utc)
    await store.upsert_helper_ready(device_id=PC, state=READY, received_at=received)
    await store.upsert_helper_ready(device_id=UNMANAGED_PC, state=READY, received_at=received)
    app = create_app(
        settings=_settings(),
        history_store=_AuthReadyStore(),
        central_model_admin_authorizer=_AdminOnly(),
    )
    # Production has no connector owner enrollment composition, so this is the
    # exact port `_verified_owner_request` used to require and fail on.
    assert getattr(app.state, "connector_enrollment_browser_csrf", None) is None
    app.state.pc_device_pairing_store = _Pairing()
    app.state.mesh_device_drive_store = store
    return db, app


async def _post(app, body, *, user=ADMIN, headers=None):
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN)
    client.cookies.set(
        SESSION_COOKIE,
        create_session_token(_settings(), user, canonical_session_id=None),
        domain="chat.example.test",
    )
    async with client:
        return await client.post(routes.PATH, json=body, headers=headers or {})


def _wire_success(monkeypatch, *, opened, dispatches, session):
    async def workspace(request, uid, value):
        assert uid == ADMIN and value is session
        return TENANT

    async def allowed(request, *, uid, device_id):
        assert uid == ADMIN
        return device_id == PC

    async def target(request, *, session, uid, link, owner_ref=None):
        assert uid == ADMIN and session is not None
        return {"node_ref": link["mesh_node_id"], "device_id": link["mesh_node_id"],
                "link_id": link["link_id"]}, None

    async def stage(request, *, uid, workspace_id, note):
        assert uid == ADMIN and workspace_id == TENANT
        return ("run-fixture", "conversation-fixture")

    async def dispatch(request, **kwargs):
        dispatches.append(kwargs)
        return JSONResponse({"dispatch": {"dispatch_id": "dsp_fixture",
                                          "device_id": kwargs["wire"]["device_id"],
                                          "user_mode": False}})

    monkeypatch.setattr(routes, "maintenance_owner_context",
                        _owner_context(opened, session=session))
    monkeypatch.setattr(routes, "_dispatch_workspace_id", workspace)
    monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
    monkeypatch.setattr(routes, "_dispatch_target", target)
    monkeypatch.setattr(routes, "_stage_run", stage)
    monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)


def test_execution_succeeds_without_broker_enrollment_and_makes_one_dispatch(monkeypatch):
    async def go():
        db, app = await _app_with_store()
        opened, dispatches, session = [], [], _session()
        try:
            _wire_success(monkeypatch, opened=opened, dispatches=dispatches, session=session)
            response = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["ok"] is True and body["dry_run"] is False
            assert [(row["device_id"], row["action"]) for row in body["devices"]] == [
                (PC, "queued"), (UNMANAGED_PC, "reinstall_required")]
            # The administrator's own server-known owner session was opened once
            # for the write; the unmanaged PC never reached the dispatcher.
            assert opened == [ADMIN]
            assert len(dispatches) == 1
            sent = dispatches[0]
            assert sent["command"] == registration_command()
            assert sent["user_mode"] is False and sent["ttl_seconds"] == 300
            assert sent["wire"] == {"run_id": "run-fixture", "device_id": PC, "confirmed": True}
            assert sent["trusted_owner"] == (session, ADMIN, TENANT)
            assert sent["files_target"]["node_ref"] == PC
        finally:
            db.close()

    asyncio.run(go())


def test_a_pc_that_loses_the_managed_mark_before_execution_is_not_dispatched(monkeypatch):
    """The plan and the write each ask whether this is a managed PC."""

    async def go():
        db, app = await _app_with_store()
        opened, dispatches, session = [], [], _session()
        asked = []
        try:
            async def workspace(request, uid, value):
                return TENANT

            async def allowed(request, *, uid, device_id):
                asked.append(device_id)
                # The plan sees the mark once; the write's own recheck does not.
                return device_id == PC and asked.count(device_id) == 1

            async def target(request, **kwargs):
                raise AssertionError("an unmanaged PC must never resolve a target")

            async def dispatch(request, **kwargs):
                dispatches.append(kwargs)
                raise AssertionError("an unmanaged PC must never dispatch")

            monkeypatch.setattr(routes, "maintenance_owner_context",
                                _owner_context(opened, session=session))
            monkeypatch.setattr(routes, "_dispatch_workspace_id", workspace)
            monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
            monkeypatch.setattr(routes, "_dispatch_target", target)
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            response = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert response.status_code == 200, response.text
            body = response.json()
            # #9531 후속: 실행 단계의 거절은 설치 판정이 아니다. 이 PC의 상태는
            # 미리 보기와 같은 "갱신 대상"이고, 보내지 못한 이유만 실패로 남는다.
            assert [(row["device_id"], row["action"], row["reason"]) for row in body["devices"]] == [
                (PC, "failed", "system_denied"),
                (UNMANAGED_PC, "reinstall_required", "system_denied")]
            assert dispatches == []
        finally:
            db.close()

    asyncio.run(go())


def test_missing_or_foreign_origin_is_refused_before_any_owner_session(monkeypatch):
    async def go():
        db, app = await _app_with_store()
        opened, dispatches = [], []
        try:
            async def dispatch(request, **kwargs):
                dispatches.append(kwargs)
                raise AssertionError("a cross-origin request must never dispatch")

            monkeypatch.setattr(routes, "maintenance_owner_context", _owner_context(opened))
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            missing = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256},
                                  headers={SUPPRESS_ORIGIN_HEADER: "1"})
            foreign = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256},
                                  headers={"Origin": CROSS_SITE_ORIGIN})
            for response in (missing, foreign):
                assert response.status_code == 403
                assert response.json()["error"]["code"] == "origin_rejected"
            assert opened == [] and dispatches == []
        finally:
            db.close()

    asyncio.run(go())


def test_a_non_admin_chat_session_is_refused(monkeypatch):
    async def go():
        db, app = await _app_with_store()
        opened, dispatches = [], []
        try:
            async def dispatch(request, **kwargs):
                dispatches.append(kwargs)
                raise AssertionError("a non-admin must never dispatch")

            monkeypatch.setattr(routes, "maintenance_owner_context", _owner_context(opened))
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            response = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256},
                                   user=OTHER)
            assert response.status_code == 403
            assert response.json()["error"]["code"] == "global_model_admin_forbidden"
            assert opened == [] and dispatches == []
        finally:
            db.close()

    asyncio.run(go())


def test_preview_still_needs_no_owner_session_and_sends_nothing(monkeypatch):
    async def go():
        db, app = await _app_with_store()
        opened, dispatches = [], []
        try:
            @asynccontextmanager
            async def owner(app, uid):
                opened.append(uid)
                raise AssertionError("a preview must not open an owner session")

            async def dispatch(request, **kwargs):
                dispatches.append(kwargs)
                raise AssertionError("a preview must not dispatch")

            async def allowed(request, *, uid, device_id):
                return device_id == PC

            monkeypatch.setattr(routes, "maintenance_owner_context", owner)
            monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            response = await _post(app, {"dry_run": True})
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["ok"] is True and body["dry_run"] is True
            assert {(row["device_id"], row["action"], row["reason"]) for row in body["devices"]} == {
                (PC, "refresh", "source_changed"),
                (UNMANAGED_PC, "reinstall_required", "system_denied")}
            assert opened == [] and dispatches == []
        finally:
            db.close()

    asyncio.run(go())


def test_an_unresolved_owner_session_refuses_the_write(monkeypatch):
    async def go():
        db, app = await _app_with_store()
        opened, dispatches = [], []
        try:
            async def dispatch(request, **kwargs):
                dispatches.append(kwargs)
                raise AssertionError("an unresolved owner must never dispatch")

            monkeypatch.setattr(routes, "maintenance_owner_context",
                                _owner_context(opened, fail=True))
            monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
            response = await _post(app, {"dry_run": False, "source_sha256": SOURCE_SHA256})
            assert response.status_code == 401
            assert response.json()["error"] == "canonical_session_required"
            assert opened == [ADMIN] and dispatches == []
        finally:
            db.close()

    asyncio.run(go())
