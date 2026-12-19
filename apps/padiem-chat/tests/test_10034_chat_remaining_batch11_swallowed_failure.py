"""#10034 chat batch 11: swallowed failures at ten more risky sites log kind and place.

Every site keeps its answer (a refusal stays a refusal, a missing target stays a missing
target). For every site the failure path leaves exactly one log line with the exception
kind and place, and the normal path leaves none.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from app import calendar_routes
from app import claw_meeting_routes
from app import claw_pc_browser_routes
from app import conversation_routes
from app import history_store_core
from app import oracle_mesh_read_return_routes as mesh
from app import pc_device_pairing_routes
from app import pc_work_context
from app import persona_key_routes
from app import project_file_routes
from app import saved_output_routes
from padiem_ai_core.pc_tool_limits import limits_for_admin
from _support.swallowed_failure_evidence import (
    BODY,
    USER,
    assert_silent,
    broken,
    only_entry,
    request_stub,
    returns,
    returns_value,
)

DEVICE = "node//memberpc@Dd2cdFixture"


def _answer(response):
    """(status, first nested error code) of a JSON response."""
    payload = json.loads(response.body)
    error = payload.get("error")
    code = error.get("code") if isinstance(error, dict) else error
    return response.status_code, code


# --- 1. history_store_core.StoreCore._history_tier_limits ----------------------------

def _tier_limits(verifier):
    fake = SimpleNamespace(_verified_pc_limits_for_owner=verifier)
    return asyncio.run(history_store_core.StoreCore._history_tier_limits(fake, USER))


def test_history_tier_limits_failure_logs_and_stays_member(caplog):
    log = history_store_core._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        limits = _tier_limits(broken)
    assert limits is history_store_core.MEMBER_LIMITS
    entry = only_entry(
        caplog, log, event="history_store_core", stage="history_tier_limits")
    assert entry["at"].endswith(":broken")


def test_history_tier_limits_success_is_silent(caplog):
    log = history_store_core._LOG.name
    verified = limits_for_admin(False)
    with caplog.at_level(logging.WARNING, logger=log):
        limits = _tier_limits(returns(verified))
    assert limits == history_store_core.for_pc_limits(verified)
    assert_silent(caplog, log)


# --- 2. persona_key_routes.persona_key_login -----------------------------------------

def _persona_login(monkeypatch, store):
    key = "pak_" + "k" * 43
    monkeypatch.setattr(persona_key_routes, "auth_ready", returns_value(True))
    monkeypatch.setattr(persona_key_routes, "_store", returns_value(store))
    monkeypatch.setattr(persona_key_routes, "_json_body", returns({"key": key}))
    return asyncio.run(persona_key_routes.persona_key_login(request_stub(method="POST")))


def test_persona_key_login_failure_logs_and_answers_503(monkeypatch, caplog):
    log = persona_key_routes.log.name
    store = SimpleNamespace(find_live_by_key=broken)
    with caplog.at_level(logging.WARNING, logger=log):
        response = _persona_login(monkeypatch, store)
    assert _answer(response) == (503, "auth_storage_error")
    entry = only_entry(
        caplog, log, event="persona_key_routes", stage="persona_key_login")
    assert entry["at"].endswith(":broken")


def test_persona_key_login_unknown_key_is_silent(monkeypatch, caplog):
    log = persona_key_routes.log.name
    store = SimpleNamespace(find_live_by_key=returns(None))
    with caplog.at_level(logging.WARNING, logger=log):
        response = _persona_login(monkeypatch, store)
    assert _answer(response) == (401, "persona_key_invalid")
    assert_silent(caplog, log)


# --- 3. calendar_routes.calendar_appointment_permanent_delete ------------------------

def _delete_appointment(monkeypatch, get_trashed):
    store = SimpleNamespace(
        get_trashed_appointment=get_trashed, mark_appointment_purging=returns(True),
        unmark_appointment_purging=returns(True), purge_appointment=returns(True))
    monkeypatch.setattr(calendar_routes, "_require_owner", returns_value(USER))
    monkeypatch.setattr(calendar_routes, "_get_calendar_store", returns_value(store))
    monkeypatch.setattr(
        calendar_routes, "_resolve_memory_workspace", returns("ws_synthetic"))
    request = request_stub(
        method="DELETE", path_params={"appointment_id": "apt_synthetic"})
    return asyncio.run(calendar_routes.calendar_appointment_permanent_delete(request))


def test_appointment_permanent_delete_lookup_failure_logs(monkeypatch, caplog):
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_appointment(monkeypatch, broken)
    assert _answer(response) == (500, "appointment_mutation_failed")
    entry = only_entry(
        caplog, log, event="calendar_routes",
        stage="appointment_permanent_delete_get_trashed")
    assert entry["at"].endswith(":broken")


def test_appointment_permanent_delete_missing_is_silent(monkeypatch, caplog):
    log = calendar_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_appointment(monkeypatch, returns(None))
    assert _answer(response) == (404, "appointment_not_found")
    assert_silent(caplog, log)


# --- 4. claw_meeting_routes.claw_meeting_permanent_delete ----------------------------

def _delete_meeting(monkeypatch, get_trashed):
    store = SimpleNamespace(
        get_trashed=get_trashed, mark_meeting_purging=returns(None),
        purge_meeting=returns(False), unmark_meeting_purging=returns(None))
    monkeypatch.setattr(
        claw_meeting_routes, "_authority", returns((store, USER, "ws_synthetic")))
    request = request_stub(
        method="DELETE", path_params={"meeting_ref": "mtg_" + "0" * 32})
    return asyncio.run(claw_meeting_routes.claw_meeting_permanent_delete(request))


def test_meeting_permanent_delete_lookup_failure_logs(monkeypatch, caplog):
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_meeting(monkeypatch, broken)
    assert _answer(response) == (503, "meeting_records_unavailable")
    entry = only_entry(
        caplog, log, event="claw_meeting_routes",
        stage="meeting_permanent_delete_get_trashed")
    assert entry["at"].endswith(":broken")


def test_meeting_permanent_delete_missing_is_silent(monkeypatch, caplog):
    log = claw_meeting_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_meeting(monkeypatch, returns(None))
    assert _answer(response) == (404, "meeting_not_found")
    assert_silent(caplog, log)


# --- 5. conversation_routes.api_conversation_permanent_delete ------------------------

def _delete_conversation(monkeypatch, get_trashed):
    store = SimpleNamespace(
        get_trashed_conversation=get_trashed, mark_conversation_purging=returns(None),
        purge_conversation=returns(False), unmark_conversation_purging=returns(None))
    monkeypatch.setattr(
        conversation_routes, "_conversation_owner_and_id",
        returns((store, USER, "cnv_synthetic", None)))
    return asyncio.run(conversation_routes.api_conversation_permanent_delete(
        request_stub(method="DELETE")))


def test_conversation_permanent_delete_lookup_failure_logs(monkeypatch, caplog):
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_conversation(monkeypatch, broken)
    assert _answer(response) == (503, "history_unavailable")
    entry = only_entry(
        caplog, log, event="conversation_routes",
        stage="conversation_permanent_delete_get_trashed")
    assert entry["at"].endswith(":broken")


def test_conversation_permanent_delete_missing_is_silent(monkeypatch, caplog):
    log = conversation_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _delete_conversation(monkeypatch, returns(None))
    assert _answer(response) == (404, "not_found")
    assert_silent(caplog, log)


# --- 6. saved_output_routes.output_restore -------------------------------------------

def _restore_output(monkeypatch, restore):
    record = SimpleNamespace(purging_at=None, deleted_at="2026-01-01T00:00:00Z")
    store = SimpleNamespace(restore_output=restore)
    monkeypatch.setattr(saved_output_routes, "auth_ready", returns_value(True))
    monkeypatch.setattr(saved_output_routes, "current_user_id", returns_value(USER))
    monkeypatch.setattr(saved_output_routes, "validate_output_id", lambda value: value)
    monkeypatch.setattr(saved_output_routes, "_trashed_output", returns((store, record)))
    monkeypatch.setattr(
        saved_output_routes, "project_file_trash_expired", returns_value(False))
    request = request_stub(method="POST", path_params={"output_id": "out_synthetic"})
    return asyncio.run(saved_output_routes.output_restore(request))


def test_output_restore_failure_logs(monkeypatch, caplog):
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _restore_output(monkeypatch, broken)
    assert _answer(response) == (503, "saved_outputs_unavailable")
    entry = only_entry(
        caplog, log, event="saved_output_routes", stage="output_restore")
    assert entry["at"].endswith(":broken")


def test_output_restore_missing_is_silent(monkeypatch, caplog):
    log = saved_output_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _restore_output(monkeypatch, returns(False))
    assert _answer(response) == (404, "saved_output_not_found")
    assert_silent(caplog, log)


# --- 7. project_file_routes.project_file_restore -------------------------------------

def _restore_project_file(monkeypatch, trashed_record):
    monkeypatch.setattr(
        project_file_routes, "_identity", returns((USER, "prj_synthetic", None)))
    monkeypatch.setattr(project_file_routes, "validate_file_id", lambda value: value)
    monkeypatch.setattr(project_file_routes, "_trashed_record", trashed_record)
    request = request_stub(
        method="POST", path_params={"file_id": "fil_synthetic"},
        state=SimpleNamespace(project_file_store=object()))
    return asyncio.run(project_file_routes.project_file_restore(request))


def test_project_file_restore_failure_logs(monkeypatch, caplog):
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _restore_project_file(monkeypatch, broken)
    assert _answer(response) == (503, "project_files_unavailable")
    entry = only_entry(
        caplog, log, event="project_file_routes", stage="project_file_restore")
    assert entry["at"].endswith(":broken")


def test_project_file_restore_missing_is_silent(monkeypatch, caplog):
    log = project_file_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _restore_project_file(monkeypatch, returns(None))
    assert _answer(response) == (404, "project_file_not_found")
    assert_silent(caplog, log)


# --- 8. pc_work_context._resolve_execution_target ------------------------------------

def _execution_target(command_target):
    source = SimpleNamespace(
        configured=True, execution_mode="mesh", command_target=command_target)
    request = SimpleNamespace(app=SimpleNamespace(
        state=SimpleNamespace(oracle_mesh_return_source=source)))
    return asyncio.run(pc_work_context._resolve_execution_target(
        request, session_id=None, selected_device_id=None, account_ref="acct_synthetic"))


def _raising_target(**kwargs):
    raise RuntimeError(BODY)


def test_execution_target_failure_logs_and_stays_no_target(caplog):
    log = pc_work_context._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        target = _execution_target(_raising_target)
    assert target.status == "no_target"
    entry = only_entry(
        caplog, log, event="pc_work_context",
        stage="resolve_execution_target_command_target")
    assert entry["at"].endswith(":_raising_target")


def test_execution_target_success_is_silent(caplog):
    log = pc_work_context._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        target = _execution_target(returns_value({"device_id": DEVICE}))
    assert (target.status, target.device_id) == ("ready", DEVICE)
    assert_silent(caplog, log)


# --- 9. pc_device_pairing_routes.pc_pairing_claim ------------------------------------

def _claim(monkeypatch, locked):
    monkeypatch.setattr(pc_device_pairing_routes, "_store", returns_value(object()))
    monkeypatch.setattr(
        pc_device_pairing_routes, "_body",
        returns({"code": "synthetic-code", "mesh_node_id": DEVICE}))
    monkeypatch.setattr(pc_device_pairing_routes, "_claim_locked", locked)
    request = request_stub(method="POST", headers={"cf-connecting-ip": "203.0.113.7"})
    return asyncio.run(pc_device_pairing_routes.pc_pairing_claim(request))


def test_pairing_claim_meter_failure_logs_and_refuses(monkeypatch, caplog):
    log = pc_device_pairing_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _claim(monkeypatch, broken)
    status, code = _answer(response)
    assert status == 503 and code != "pc_pairing_claim_throttled"
    entry = only_entry(
        caplog, log, event="pc_device_pairing_routes", stage="pc_pairing_claim_locked")
    assert entry["at"].endswith(":broken")


def test_pairing_claim_locked_meter_is_silent(monkeypatch, caplog):
    log = pc_device_pairing_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _claim(monkeypatch, returns(True))
    assert _answer(response)[1] == "pc_pairing_claim_throttled"
    assert_silent(caplog, log)


# --- 10. claw_pc_browser_routes._browser_call ----------------------------------------

def _browser_call(monkeypatch, get_claw_run):
    raw = json.dumps({
        "subject_id": "sub_synthetic", "run_id": "run_synthetic",
        "mode": "context", "device_id": None}).encode()
    monkeypatch.setattr(mesh, "_verify_engine_proof", returns((raw, None)))
    monkeypatch.setattr(claw_pc_browser_routes, "_claim", returns_value(({"ops": []}, None)))
    monkeypatch.setattr(
        mesh, "_engine_pc_files_owner",
        returns((USER, SimpleNamespace(session_id="sess_synthetic"), None)))
    request = request_stub(
        method="POST", state=SimpleNamespace(
            history_store=SimpleNamespace(get_claw_run=get_claw_run)))
    return asyncio.run(claw_pc_browser_routes._browser_call(request, product="claw"))


def test_browser_call_run_scope_failure_logs(monkeypatch, caplog):
    log = claw_pc_browser_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _browser_call(monkeypatch, broken)
    assert _answer(response) == (503, "oracle_mesh_run_unavailable")
    entry = only_entry(
        caplog, log, event="claw_pc_browser_routes", stage="browser_call_run_scope")
    assert entry["at"].endswith(":broken")


def test_browser_call_unknown_run_is_silent(monkeypatch, caplog):
    log = claw_pc_browser_routes._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        response = _browser_call(monkeypatch, returns(None))
    assert _answer(response) == (404, "oracle_mesh_run_unavailable")
    assert_silent(caplog, log)
