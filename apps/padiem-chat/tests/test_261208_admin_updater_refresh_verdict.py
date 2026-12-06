"""#9531/#9528 후속: 미리 보기와 실행이 같은 보고에서 같은 판정을 낸다.

운영 보고(도우미·업데이터는 있고 업데이터 소스만 옛 고정 값)를 그대로 넣으면
`plan_registration` 은 `refresh/source_changed`(관리자 화면 "갱신 대상 · 새 소스 확인")를
낸다. 그런데 실행 단계는 디스패치 전제(관리 표시·Mesh 대상)가 실패하면 *상태 판정*을
`reinstall_required` 로 덮어써, 미리 보기와 반대 결론을 보여 주었다. 이 시험은

* 그 보고가 "재설치 필요" 조건 어디에도 걸리지 않는다는 것,
* 미리 보기(`dry_run`)와 실행(`dry_run` 아님)이 같은 상태 판정(갱신 대상)을 쓰고 실행은
  디스패치 결과(queued)나 실패 이유만 덧붙인다는 것,
* 실행 전제 실패가 설치 판정으로 되돌아가는 변형을 잡는다는 것,
* #9496 자가 복구 판정도 같은 보고에서 "재설치 필요"가 아니라 결함/대기라는 것

을 실제 SQLite 저장소와 같은 판정 함수로 확인한다.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.responses import JSONResponse

from app import pc_helper_evidence
from app import pc_helper_registration_routes as routes
from app.d1_sqlite import SqliteD1
from app.mesh_device_drive_store import D1MeshDeviceDriveStore
from app.pc_helper_registration import SOURCE_SHA256, plan_registration
from app.pc_updater_self_heal import evidence, project_view
from _support.ops_audit_helpers import database

PC = "node//admin-managed-pc"
LINK = "link-admin-managed"
UID = "user-fixture"
NOW = datetime(2026, 12, 6, 18, 0, tzinfo=timezone.utc)
#: The production report: the helper and the updater are installed, and only the
#: updater source is the old pinned value.
OLD_SOURCE = "dc7336512079" + "0" * 52
REPORT = {
    "helper_build": OLD_SOURCE[:12],
    "helper_version": "0.3.0-rc6",
    "helper_sha256": OLD_SOURCE,
    "task_present": True,
    "install_dir_present": True,
    "pipe_open": True,
    "interactive_session": True,
    "helper_status_present": True,
    "updater_task_present": True,
    "updater_source_present": True,
    "updater_source_sha256": OLD_SOURCE,
    "update_result": "current",
    "auto_update": True,
    # The PC's SYSTEM job runner is not installed; it takes SYSTEM commands over Mesh.
    "system_helper_present": False,
}


def _row(state=None, received_at=NOW):
    return {"device_id": PC, "state": {**REPORT, **(state or {})},
            "received_at": received_at.isoformat().replace("+00:00", "Z")}


def test_the_production_report_is_a_refresh_not_a_reinstall():
    answer = plan_registration(_row(), system_allowed=True, now=NOW)
    assert (answer["action"], answer["reason"]) == ("refresh", "source_changed")
    # The facts the report carries already say there is something to refresh,
    # so no install verdict can be justified from them.
    assert REPORT["helper_status_present"] is True and REPORT["helper_sha256"]
    assert REPORT["updater_task_present"] is True
    assert REPORT["updater_source_sha256"] != SOURCE_SHA256


def test_every_condition_that_can_still_say_reinstall_or_install():
    """"재설치 필요"(system_denied)와 "신규 설치 대상"(install)의 전체 조건.

    The production report satisfies none of them.
    """
    assert plan_registration(_row(), system_allowed=False, now=NOW) == {
        "action": "reinstall_required", "reason": "system_denied"}
    assert plan_registration(_row({"helper_status_present": False}), system_allowed=True, now=NOW) == {
        "action": "install", "reason": "status_missing"}
    assert plan_registration(_row({"helper_sha256": None}), system_allowed=True, now=NOW) == {
        "action": "install", "reason": "release_unknown"}


class _Pairing:
    async def list_active_device_ids(self):
        return [PC]

    async def list_helper_update_preferences(self, *, user_id):
        assert user_id == UID
        return [{"link_id": LINK, "mesh_node_id": PC}]


def _request(store):
    app = SimpleNamespace(state=SimpleNamespace(
        pc_device_pairing_store=_Pairing(), mesh_device_drive_store=store,
        pc_maintenance_store=None))
    return SimpleNamespace(app=app)


def _wire(monkeypatch, calls, *, denial=None, allowed=True):
    async def ensure(state, devices, *, wait=True):
        return None

    async def system_allowed(request, *, uid, device_id):
        assert uid == UID and device_id == PC
        return allowed

    async def target(request, *, session, uid, link, owner_ref=None):
        assert owner_ref == UID
        if denial is not None:
            return None, denial
        return {"node_ref": link["mesh_node_id"], "device_id": link["mesh_node_id"],
                "link_id": link["link_id"]}, None

    async def stage(request, *, uid, workspace_id, note):
        return ("run-fixture", "conversation-fixture")

    async def dispatch(request, **kwargs):
        calls.append(kwargs)
        return JSONResponse({"dispatch": {"dispatch_id": "dsp_fixture",
                                          "device_id": kwargs["wire"]["device_id"],
                                          "user_mode": False}})

    monkeypatch.setattr(pc_helper_evidence, "ensure_helper_reports", ensure)
    monkeypatch.setattr(routes, "_pc_system_mode_allowed", system_allowed)
    monkeypatch.setattr(routes, "_dispatch_target", target)
    monkeypatch.setattr(routes, "_stage_run", stage)
    monkeypatch.setattr(routes, "dispatch_oracle_mesh_command_intent", dispatch)
    monkeypatch.setattr(routes, "_now", lambda: NOW)


async def _rows(monkeypatch, *, denial=None, allowed=True):
    db, _ = database(full=True)
    try:
        store = D1MeshDeviceDriveStore(SqliteD1(db))
        await store.upsert_helper_ready(device_id=PC, state=REPORT, received_at=NOW)
        request = _request(store)
        calls = []
        _wire(monkeypatch, calls, denial=denial, allowed=allowed)
        preview = json.loads((await routes._refresh_rows(
            request, uid=UID, dry=True, owner=None)).body)
        executed = json.loads((await routes._refresh_rows(
            request, uid=UID, dry=False, owner=("session-fixture", UID, "workspace"))).body)
        return preview["devices"][0], executed["devices"][0], calls
    finally:
        db.close()


def test_preview_and_execution_agree_on_the_same_report(monkeypatch):
    async def go():
        preview, executed, calls = await _rows(monkeypatch)
        assert (preview["action"], preview["reason"]) == ("refresh", "source_changed")
        assert executed["action"] == "queued", executed
        assert executed["action"] not in {"install", "reinstall_required"}
        assert len(calls) == 1 and calls[0]["user_mode"] is False
        # The PC kept its one state verdict; only the attempt's outcome was added.

    asyncio.run(go())


def test_a_dispatch_target_refusal_is_a_failure_not_a_reinstall(monkeypatch):
    async def go():
        preview, executed, calls = await _rows(monkeypatch, denial=JSONResponse({"error": "x"}, 403))
        assert preview["action"] == "refresh"
        assert (executed["action"], executed["reason"]) == ("failed", "dispatch_denied")
        assert executed["action"] != "reinstall_required"
        assert calls == []

    asyncio.run(go())


def test_a_lost_managed_mark_at_execution_is_a_failure_not_a_reinstall(monkeypatch):
    """The plan saw the mark; the write's own recheck does not. Still not an install verdict."""

    async def go():
        calls = []
        db, _ = database(full=True)
        try:
            store = D1MeshDeviceDriveStore(SqliteD1(db))
            await store.upsert_helper_ready(device_id=PC, state=REPORT, received_at=NOW)
            _wire(monkeypatch, calls, allowed=True)
            asked = []

            async def system_allowed(request, *, uid, device_id):
                asked.append(device_id)
                return len(asked) == 1

            monkeypatch.setattr(routes, "_pc_system_mode_allowed", system_allowed)
            executed = json.loads((await routes._refresh_rows(
                _request(store), uid=UID, dry=False,
                owner=("session-fixture", UID, "workspace"))).body)["devices"][0]
            assert (executed["action"], executed["reason"]) == ("failed", "system_denied")
            assert calls == []
        finally:
            db.close()

    asyncio.run(go())


def test_reverting_execution_to_its_own_install_verdict_is_caught(monkeypatch):
    """변이: 실행이 다시 자기 판정(reinstall_required)을 내면 미리 보기와 갈라진다."""

    async def go():
        async def old_execute(request, *, owner, device, link, plan, now):
            return {"action": "reinstall_required", "reason": "system_denied"}

        monkeypatch.setattr(routes, "_execute", old_execute)
        with pytest.raises(AssertionError):
            preview, executed, _ = await _rows(monkeypatch)
            assert preview["action"] == "refresh"
            assert executed["action"] == "queued", executed

    asyncio.run(go())


def test_the_self_heal_verdict_sees_a_defect_and_waits_rather_than_reinstall():
    observed = _row()
    assert evidence(observed, PC) == "defect"
    assert project_view([], observed, PC) == {"action": "pending", "reason": "self_heal_pending"}
    # Only a report that says the helper is not installed makes it a reinstall here.
    assert evidence(_row({"helper_status_present": False}), PC) == "not_installed"
