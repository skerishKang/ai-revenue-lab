"""Manual registration must not retry a possibly committed dispatch."""
import asyncio
import pytest
from starlette.responses import JSONResponse
from contextlib import asynccontextmanager
from types import SimpleNamespace

from app import oracle_mesh_dispatch as dispatch
from app import pc_helper_registration_routes as routes
from app.pc_helper_registration import SOURCE_SHA256, RETRYABLE_FAILURES
from _support.maintenance_host_fixture import rig, DEVICE, UID, LINK, NOW, SUB, TENANT


def run_attempt(rig, monkeypatch, *, fail_create=False, fail_link=False, fail_stage=None):
    app, queue, history, flags, _, _ = rig
    session = SimpleNamespace(session_id="session-fixture", tenant_id=TENANT,
                              subject=SimpleNamespace(subject_id=SUB))
    target = {"node_ref": DEVICE, "device_id": DEVICE, "link_id": LINK["link_id"]}

    @asynccontextmanager
    async def owner(app, uid):
        yield session

    async def allowed(*args, **kwargs):
        return True

    async def resolve(*args, **kwargs):
        return target, None

    async def stage(request, *, uid, workspace_id, note):
        if fail_stage == "exception":
            raise RuntimeError("stage failed")
        if fail_stage == "response":
            return JSONResponse({"error": "stage refused"}, status_code=503)
        history.runs["run-fixture"] = {"run_id": "run-fixture", "workspace_id": workspace_id,
                                        "conversation_id": "conversation-fixture"}
        return ("run-fixture", "conversation-fixture")

    link_checks = []

    async def link_denial(*args, **kwargs):
        link_checks.append(True)
        return (403, "oracle_mesh_command_unverified") if fail_link else None

    monkeypatch.setattr(routes, "maintenance_owner_context", owner)
    monkeypatch.setattr(routes, "_pc_system_mode_allowed", allowed)
    monkeypatch.setattr(routes, "_dispatch_target", resolve)
    monkeypatch.setattr(routes, "_stage_run", stage)
    monkeypatch.setattr(dispatch, "final_link_denial", link_denial)
    history.failed = fail_create
    request = SimpleNamespace(app=app)
    result = asyncio.run(routes._execute(request, owner=(session, UID, "workspace-fixture"),
        device=DEVICE, link=LINK, plan={"action": "refresh", "reason": "source_changed"}, now=NOW))
    assert link_checks == ([] if fail_stage else [True])
    return result, queue.registration[(DEVICE, SOURCE_SHA256)], history.rows


def test_committed_queue_write_with_lost_response_is_not_retryable(rig, monkeypatch):
    result, receipt, rows = run_attempt(rig, monkeypatch, fail_create=True)
    assert len(rows) == 1
    assert result == {"action": "failed", "reason": "dispatch_unconfirmed"}
    assert receipt["reason"] == "dispatch_unconfirmed"
    assert receipt["reason"] not in RETRYABLE_FAILURES


def test_final_link_refusal_before_write_is_retryable(rig, monkeypatch):
    result, receipt, rows = run_attempt(rig, monkeypatch, fail_link=True)
    assert rows == []
    assert result == {"action": "failed", "reason": "dispatch_refused"}
    assert receipt["reason"] == "dispatch_refused"
    assert receipt["reason"] in RETRYABLE_FAILURES


@pytest.mark.parametrize("fail_stage", ["exception", "response"])
def test_stage_failure_before_write_is_retryable(rig, monkeypatch, fail_stage):
    result, receipt, rows = run_attempt(rig, monkeypatch, fail_stage=fail_stage)
    assert rows == []
    assert result == {"action": "failed", "reason": "dispatch_refused"}
    assert receipt["reason"] == "dispatch_refused"
    assert receipt["reason"] in RETRYABLE_FAILURES
