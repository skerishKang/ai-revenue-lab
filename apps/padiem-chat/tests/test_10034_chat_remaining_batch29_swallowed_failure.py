"""#10034 chat batch 29: swallowed failures keep their answer and log kind/place.

Each handler records one line with its module event and the stage named below.
No test asserts a standard-library file or line number; the place is only checked
to be the raising fake.
"""
from __future__ import annotations

import inspect
import json
import logging
import sys
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app import account_model_selection_routes as ams
from app import account_skill_routes as ask
from app import android_device_phone_enrollment_routes as adp
from app import auth_shadow_verify as asv
from app import central_model_control_routes as cmc
from app import central_model_policy_write_routes as cmpw
from app import chat_attachment_links as cal
from app import chat_pc_session as cps
from app import claw_artifact_preview_routes as cap
from app import claw_automation_rule_create_routes as arc
from app import claw_automation_rule_enabled_routes as are
from app import claw_automation_rules_routes as arr
from app import claw_connector_enrollment_routes as cer
from app import claw_conversation_artifact_adopt_routes as caa
from app import claw_conversation_artifact_routes as car
from app import claw_durable_drive_artifact_routes as cda
from app import claw_local_access_routes as cla
from app import claw_local_connect_routes as clc
from app import claw_local_task_result_routes as clr
from app import claw_memory_suggestion_routes as cms
from app import claw_office_chooser_routes as coc
from app import claw_office_preview_routes as cop
from app import claw_telegram_delivery_routes as ctd
from app import conversation_model_options as cmo
from app import desktop_conversation_routes as dcr
from app import desktop_typed_text as dtt
from app import grounding as grounding
from app import lovetree_auth_routes as lar
from app import meeting_drive_upload_routes as mdu
from app import mesh_device_helper_ready_routes as mhr
from app import pc_delegation_routes as pdr
from app import pc_device_pairing_routes as pdp
from app import pc_helper_registration_routes as phr
from app import pc_helper_update_routes as phu
from app import pc_helper_version_routes as phv
from app import pc_work_metrics_routes as pwm
from app import util_excel_routes as uer
from app import voice_relay as vr
from app import voice_stt_routes as vsr
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, broken_sync, only_entry, request_stub, returns, returns_value,
)

pytestmark = pytest.mark.asyncio

async def _log(caplog, module, stage, call, *, exception="RuntimeError"):
    log = module._LOG.name
    event = module.__name__.rsplit(".", 1)[-1]
    with caplog.at_level(logging.WARNING, logger=log):
        result = call()
        if inspect.isawaitable(result):
            result = await result
    entry = only_entry(caplog, log, event=event, stage=stage, exception=exception)
    return result, entry

async def _pair(status, body):
    return (status, body)

def _req(**kwargs):
    kwargs.setdefault("state", SimpleNamespace())
    return request_stub(**kwargs)

def _code(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    return response.status_code, (error.get("code") if isinstance(error, dict) else error)

async def test_account_model_selection_load_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ams, "current_user_id", lambda request: USER)
    request = _req(state=SimpleNamespace(
        account_model_selection_store=SimpleNamespace(load=broken)))
    await _log(caplog, ams, "selection_load", lambda: ams.account_model_selection_get(request))

async def test_account_model_selection_tiers_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ams, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ams, "allowed_tiers", broken)
    request = _req(state=SimpleNamespace(
        account_model_selection_store=SimpleNamespace(load=returns({"tier": "free"}))))
    await _log(caplog, ams, "selection_tiers", lambda: ams.account_model_selection_get(request))

async def test_account_model_selection_save_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ams, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ams, "selected_grade_denial", returns(None))
    request = _req(
        method="POST", headers={"content-type": "application/json"},
        body=b'{"tier": "free"}',
        state=SimpleNamespace(
            account_model_selection_store=SimpleNamespace(save=broken)))
    await _log(caplog, ams, "selection_save",
               lambda: ams.account_model_selection_put(request))

async def test_claw_rule_create_session_failure_logs(monkeypatch, caplog):
    import app.b54_canonical_session as b54
    monkeypatch.setattr(b54, "resolve_current_b54_canonical_session", broken)
    await _log(caplog, arc, "canonical_session",
               lambda: arc._current_b54_session(_req()))

def _arc_ready(monkeypatch, *, save_rule=None, target_failure=False):
    context = SimpleNamespace(
        tenant_id="t", canonical_subject_id="s", auth_session=object())
    monkeypatch.setattr(arc, "resolve_automation_owner_mutation_context",
                        returns((context, None)))
    body = {key: "value" for key in arc.EXPECTED_BODY_KEYS}
    monkeypatch.setattr(arc, "_read_bounded_json", returns((body, None)))
    if target_failure:
        monkeypatch.setattr(arc, "resolve_automation_execution_revision", broken_sync)
    else:
        monkeypatch.setattr(arc, "resolve_automation_execution_revision",
                            lambda authority: None)
        monkeypatch.setattr(arc, "compose_canonical_automation_execution_intent",
                            lambda **kwargs: object())
        import app.calendar_contracts as calendar_contracts
        import app.claw_automation_rule_authority as authority
        monkeypatch.setattr(arc, "ClawScheduleExpression", lambda **kwargs: object())
        monkeypatch.setattr(arc, "ClawAutomationTarget", lambda value: value)
        monkeypatch.setattr(arc, "ClawAutomationOutputType", lambda value: value)
        monkeypatch.setattr(calendar_contracts, "validate_timezone", lambda value: None)
        monkeypatch.setattr(authority, "create_canonical_automation_rule",
                            lambda **kwargs: object())
    return _req(state=SimpleNamespace(
        claw_automation_execution_target_authority=object(),
        claw_automation_store=SimpleNamespace(save_rule=save_rule or broken_sync)))

async def test_claw_rule_create_target_failure_logs(monkeypatch, caplog):
    request = _arc_ready(monkeypatch, target_failure=True)
    await _log(caplog, arc, "execution_target",
               lambda: arc.claw_automation_rule_create(request))

async def test_claw_rule_create_save_failure_logs(monkeypatch, caplog):
    request = _arc_ready(monkeypatch)
    await _log(caplog, arc, "rule_save",
               lambda: arc.claw_automation_rule_create(request))

async def test_claw_rule_enabled_mutable_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(are, "classify_rule_background_authority", broken_sync)
    result, _ = await _log(caplog, are, "rule_mutable",
                           lambda: are._is_mutable(SimpleNamespace()))
    # #10034: classification failure is unknown (route answers 503), never False.
    assert result is None

def _are_ready(monkeypatch, store, *, enabled=False):
    context = SimpleNamespace(tenant_id="t")
    monkeypatch.setattr(are, "_safe_id", lambda *args: None)
    monkeypatch.setattr(are, "resolve_automation_owner_mutation_context",
                        returns((context, None)))
    monkeypatch.setattr(are, "read_enabled_flag", returns((enabled, None)))
    monkeypatch.setattr(are, "_automation_store", lambda request: store)
    monkeypatch.setattr(are, "_is_mutable", lambda rule: True)
    return _req(path_params={"rule_id": "rule_1"})

async def test_claw_rule_enabled_read_failure_logs(monkeypatch, caplog):
    request = _are_ready(monkeypatch, SimpleNamespace(get_rule=broken_sync))
    await _log(caplog, are, "rule_read",
               lambda: are.claw_automation_rule_set_enabled(request))

async def test_claw_rule_enabled_save_failure_logs(monkeypatch, caplog):
    rule_type = type("Rule", (), {})
    monkeypatch.setattr(are, "ClawAutomationRule", rule_type)
    store = SimpleNamespace(get_rule=returns(rule_type()),
                            set_rule_enabled=broken_sync)
    request = _are_ready(monkeypatch, store)
    await _log(caplog, are, "rule_save",
               lambda: are.claw_automation_rule_set_enabled(request))

async def test_enrollment_owner_request_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cer, "auth_ready", lambda request: True)
    monkeypatch.setattr(cer, "current_user_id", lambda request: USER)
    monkeypatch.setattr(cer, "resolve_current_b54_canonical_session", broken)
    request = _req(state=SimpleNamespace(
        connector_enrollment_browser_csrf=SimpleNamespace(verify=lambda request: True)))
    result, _ = await _log(caplog, cer, "owner_request",
                           lambda: cer._verified_owner_request(request))
    assert result[0] is None and _code(result[1])[0] == 503

async def test_enrollment_consent_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cer, "auth_ready", lambda request: True)
    monkeypatch.setattr(cer, "current_user_id", lambda request: USER)
    monkeypatch.setattr(cer, "resolve_current_b54_canonical_session", broken)
    request = _req(state=SimpleNamespace(
        connector_enrollment_async_host=SimpleNamespace(issue=lambda **kw: None),
        connector_enrollment_browser_csrf=SimpleNamespace(verify=lambda request: True)))
    await _log(caplog, cer, "enrollment_consent",
               lambda: cer.connector_enrollment_issue(request))

async def test_enrollment_redeem_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cer, "_payload", returns(
        {"challenge_id": "c", "device_id": "dev_1", "proof_ref": "pairing-proof:" + "a" * 64}))
    monkeypatch.setattr(cer, "_SAFE_PROOF", SimpleNamespace(fullmatch=lambda value: True))
    request = _req(state=SimpleNamespace(
        connector_enrollment_async_host=SimpleNamespace(redeem=broken),
        connector_enrollment_device_gateway=SimpleNamespace(verify=lambda request: True)))
    await _log(caplog, cer, "enrollment_redeem",
               lambda: cer.connector_enrollment_redeem(request))

ART = "doc_" + "b" * 32
INTEG = "c" * 64
CHAT = "chat_" + "d" * 32

def _adopt_request(monkeypatch, store, *, state=None, digest=INTEG):
    monkeypatch.setattr(caa, "_authority", returns((store, USER, "ws")))
    body = json.dumps({"artifact_id": ART, "integrity_ref": digest}).encode()
    return _req(method="POST", path_params={"conversation_id": CHAT},
                headers={"content-type": "application/json"}, body=body,
                state=SimpleNamespace(**(state or {})))

async def test_artifact_adopt_index_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace()
    request = _adopt_request(monkeypatch, store, state={
        "history_store": SimpleNamespace(get_owner_conversation_artifact=broken)})
    await _log(caplog, caa, "artifact_index",
               lambda: caa.claw_conversation_artifact_adopt(request))

async def test_artifact_adopt_bytes_failure_logs(monkeypatch, caplog):
    import hashlib
    payload = b"PK\x03\x04data"
    digest = hashlib.sha256(payload).hexdigest()
    row = {"artifact_id": ART, "conversation_id": CHAT, "workspace_ref": "ws",
           "integrity_ref": digest, "location_kind": "r2_bucket",
           "media_type": caa.XLSX_MEDIA_TYPE, "size_bytes": len(payload),
           "filename": "a.xlsx"}
    store = SimpleNamespace(get_for_tenant=broken)
    request = _adopt_request(monkeypatch, store, state={
        "history_store": SimpleNamespace(
            get_owner_conversation_artifact=returns(row))}, digest=digest)
    await _log(caplog, caa, "artifact_bytes",
               lambda: caa.claw_conversation_artifact_adopt(request))

async def test_artifact_adopt_write_failure_logs(monkeypatch, caplog):
    import hashlib
    payload = b"PK\x03\x04data"
    digest = hashlib.sha256(payload).hexdigest()
    row = {"artifact_id": ART, "conversation_id": CHAT, "workspace_ref": "ws",
           "integrity_ref": digest, "location_kind": "r2_bucket",
           "media_type": caa.XLSX_MEDIA_TYPE, "size_bytes": len(payload),
           "filename": "a.xlsx"}
    metadata = SimpleNamespace(document_id=ART, tenant_id="ws")
    store = SimpleNamespace(get_for_tenant=returns((metadata, payload)),
                            put_web_xlsx=broken)
    request = _adopt_request(monkeypatch, store, state={
        "history_store": SimpleNamespace(
            get_owner_conversation_artifact=returns(row))}, digest=digest)
    await _log(caplog, caa, "artifact_adopt",
               lambda: caa.claw_conversation_artifact_adopt(request))

def _chooser(monkeypatch, source, **state):
    monkeypatch.setattr(coc, "auth_ready", lambda request: True)
    monkeypatch.setattr(coc, "current_user_id", lambda request: USER)
    return _req(query_params={"run_id": "run_1"},
                state=SimpleNamespace(claw_office_chooser_source=source, **state))

async def test_office_chooser_candidates_failure_logs(monkeypatch, caplog):
    source = SimpleNamespace(configured=True, candidates=broken_sync)
    request = _chooser(monkeypatch, source)
    await _log(caplog, coc, "candidates", lambda: coc.candidates(request))

async def test_office_chooser_select_failure_logs(monkeypatch, caplog):
    source = SimpleNamespace(configured=True, select=broken_sync)
    body = json.dumps({"run_id": "run_1", "candidate_ref": "a" * 64}).encode()
    request = _req(method="POST", headers={"content-type": "application/json"},
                   body=body, state=SimpleNamespace(claw_office_chooser_source=source))
    monkeypatch.setattr(coc, "auth_ready", lambda request: True)
    monkeypatch.setattr(coc, "current_user_id", lambda request: USER)
    await _log(caplog, coc, "select_candidate", lambda: coc.select_candidate(request))

async def test_office_chooser_handoff_failure_logs(monkeypatch, caplog):
    result = {"run_id": "run_1", "candidate_ref": "a" * 64,
              "approval_required": True, "status": "awaiting_approval",
              "engine_run_id": "engine_1"}
    source = SimpleNamespace(configured=True, select=returns(result))
    monkeypatch.setattr(coc, "auth_ready", lambda request: True)
    monkeypatch.setattr(coc, "current_user_id", lambda request: USER)
    monkeypatch.setattr(coc, "_resolve_memory_workspace", returns("ws"))
    body = json.dumps({"run_id": "run_1", "candidate_ref": "a" * 64}).encode()
    request = _req(method="POST", headers={"content-type": "application/json"},
                   body=body, state=SimpleNamespace(
                       claw_office_chooser_source=source,
                       history_store=SimpleNamespace(
                           load_claw_approval_handoff=broken_sync)))
    await _log(caplog, coc, "approval_handoff", lambda: coc.select_candidate(request))

def _telegram_seams(monkeypatch, *, history=None, builder=None, store=None):
    monkeypatch.setattr(ctd, "LineageArtifactRef", lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(ctd, "auth_ready", lambda request: True)
    monkeypatch.setattr(ctd, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ctd, "_resolve_canonical_tenant", returns("ws"))
    return _req(path_params={"conversation_id": CHAT, "artifact_id": "artifact_1"},
                state=SimpleNamespace(
                    claw_telegram_artifact_delivery=SimpleNamespace(deliver=lambda **kw: None),
                    claw_artifact_delivery_receipt_store=store or SimpleNamespace(
                        reserve=returns(None), complete=returns(None)),
                    claw_telegram_delivery_request_builder=builder or (lambda **kw: None),
                    history_store=history or SimpleNamespace(
                        get_owner_conversation_artifact=returns(None))))

async def test_telegram_artifact_scope_failure_logs(monkeypatch, caplog):
    request = _telegram_seams(monkeypatch, history=SimpleNamespace(
        get_owner_conversation_artifact=broken))
    await _log(caplog, ctd, "artifact_scope",
               lambda: ctd.claw_telegram_artifact_delivery(request))

async def test_telegram_send_approval_failure_logs(monkeypatch, caplog):
    row = {"media_type": ctd._PDF, "integrity_ref": "ref", "source_run_ref": "run"}
    request = _telegram_seams(monkeypatch, builder=broken_sync, history=SimpleNamespace(
        get_owner_conversation_artifact=returns(row)))
    await _log(caplog, ctd, "send_approval",
               lambda: ctd.claw_telegram_artifact_delivery(request))

async def test_telegram_receipt_failure_logs(monkeypatch, caplog):
    row = {"media_type": ctd._PDF, "integrity_ref": "ref", "source_run_ref": "run"}
    class Req:
        delivery_kind = SimpleNamespace(value="file")
        delivery_intent_id = "i"
        attempt_ref = "a"
    monkeypatch.setattr(ctd, "ArtifactDeliveryExecutionRequest", Req)
    monkeypatch.setattr(ctd, "LineageArtifactRef", lambda **kw: SimpleNamespace(**kw))
    request = _telegram_seams(monkeypatch, builder=lambda **kw: Req(),
                              store=SimpleNamespace(reserve=broken, complete=returns(None)),
                              history=SimpleNamespace(get_owner_conversation_artifact=returns(row)))
    await _log(caplog, ctd, "delivery_receipt",
               lambda: ctd.claw_telegram_artifact_delivery(request))

async def test_conversation_options_prepare_load_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmo, "_resolve_effective_grade", returns("free"))
    monkeypatch.setattr(cmo, "load_grade_options", broken)
    request = _req(state=SimpleNamespace(history_store=object()))
    await _log(caplog, cmo, "prepare_turn_load",
               lambda: cmo.prepare_conversation_turn(request, USER, {}, "text", None))

async def test_conversation_options_prepare_save_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmo, "_resolve_effective_grade", returns("free"))
    monkeypatch.setattr(cmo, "load_grade_options", returns(SimpleNamespace(
        selection=lambda saved: (None, {"tier": "free", "model": "new"}))))
    monkeypatch.setattr(cmo, "_stored_choice",
                        returns({"tier": "free", "model": "old"}))
    monkeypatch.setattr(cmo, "save_conversation_options", broken)
    request = _req(state=SimpleNamespace(history_store=object()))
    await _log(caplog, cmo, "prepare_turn_save",
               lambda: cmo.prepare_conversation_turn(request, USER, {}, "text", None))

async def test_conversation_options_endpoint_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmo, "auth_ready", lambda request: True)
    monkeypatch.setattr(cmo, "current_user_id", lambda request: USER)
    monkeypatch.setattr(cmo, "selected_grade_denial", returns(None))
    monkeypatch.setattr(cmo, "_resolve_effective_grade", returns("free"))
    monkeypatch.setattr(cmo, "load_grade_options", broken)
    request = _req(query_params={"tier": "free"})
    await _log(caplog, cmo, "options_endpoint",
               lambda: cmo.conversation_options_endpoint(request))

async def test_pc_helper_version_manifest_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(phv, "helper_manifest", lambda state: {"version": "1"})
    monkeypatch.setattr(phv, "device_offer", broken)
    request = _req(state=SimpleNamespace(), headers={})
    await _log(caplog, phv, "helper_version_manifest",
               lambda: phv.pc_helper_version(request))

async def test_pc_helper_version_rollout_failure_logs(monkeypatch, caplog):
    body = {"action": "initialize", "percent": 10, "revision": 0, "target_sha256": "x"}
    monkeypatch.setattr(phv, "_central_admin", returns(None))
    monkeypatch.setattr(phv, "_body", returns(body))
    monkeypatch.setattr(phv, "load_plan", broken)
    await _log(caplog, phv, "admin_change_rollout",
               lambda: phv.admin_change_rollout(_req(state=SimpleNamespace())))

async def test_pc_helper_version_versions_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(phv, "_central_admin", returns(None))
    state = SimpleNamespace(pc_device_pairing_store=SimpleNamespace(
        list_active_device_ids=broken), mesh_device_drive_store=object())
    await _log(caplog, phv, "admin_pc_versions",
               lambda: phv.admin_ops_pc_versions(_req(state=state)))

async def test_voice_canonical_session_failure_logs(monkeypatch, caplog):
    from app import auth_routes
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    request = _req(state=SimpleNamespace(
        control_plane_identity_authority=SimpleNamespace(
            resolve_current_auth_session=broken)))
    request.url = SimpleNamespace(path=vsr.IDENTITY_PATH)
    with caplog.at_level(logging.WARNING, logger=vsr._LOG.name):
        with pytest.raises(vsr._SessionLookupUnavailable):
            await vsr._canonical_session(request)
    only_entry(caplog, vsr._LOG.name, event="voice_stt_routes",
               stage="canonical_session", exception="RuntimeError")

def _voice_request(module_call, transport, headers, body=b""):
    async def session(request):
        return SimpleNamespace(auth_session=SimpleNamespace(product_id="b62", session_id="sess"))
    return session

async def test_voice_transcribe_read_failure_logs(monkeypatch, caplog):
    async def session(request):
        return SimpleNamespace(auth_session=SimpleNamespace(product_id="b62", session_id="sess"))
    monkeypatch.setattr(vsr, "_canonical_session", session)
    monkeypatch.setattr(vsr, "read_bounded_binary_upload", returns(b"audio"))
    request = _req(headers={"content-type": "application/octet-stream",
                            "x-padiem-audio-type": "audio/webm"},
                   state=SimpleNamespace(voice_stt_transport=SimpleNamespace(
                       transcribe=returns((502, b"not-json")))))
    await _log(caplog, vsr, "transcribe_read_body",
               lambda: vsr.voice_transcribe(request), exception="JSONDecodeError")

async def test_voice_live_read_failure_logs(monkeypatch, caplog):
    async def session(request):
        return SimpleNamespace(auth_session=SimpleNamespace(product_id="b62", session_id="sess"))
    monkeypatch.setattr(vsr, "_canonical_session", session)
    transport = SimpleNamespace()
    setattr(transport, "live_" + "token", lambda **kwargs: _pair(502, b"bad-body"))
    request = _req(headers={"content-type": "application/json"},
                   state=SimpleNamespace(voice_stt_transport=transport))
    await _log(caplog, vsr, "live_token_read_body",
               lambda: vsr.voice_live_token(request), exception="JSONDecodeError")

def _drive_request(monkeypatch, **state):
    monkeypatch.setattr(cda, "auth_ready", lambda request: True)
    monkeypatch.setattr(cda, "current_user_id", lambda request: USER)
    monkeypatch.setattr(cda, "_resolve_canonical_tenant", returns("ws"))
    return _req(path_params={"conversation_id": CHAT, "artifact_id": "artifact_1"},
                state=SimpleNamespace(**state))

async def test_durable_drive_artifact_index_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(verify_owner_conversation_artifacts=broken,
                            get_owner_conversation_artifact=returns(None))
    request = _drive_request(monkeypatch, history_store=store)
    await _log(caplog, cda, "artifact_index",
               lambda: cda._deliver(request, preview=False))

async def test_durable_drive_read_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(verify_owner_conversation_artifacts=returns(True),
                            get_owner_conversation_artifact=returns({"artifact_id": "artifact_1"}))
    class Row:
        artifact_id = "artifact_1"
        workspace_ref = "ws"
        media_type = cda._PDF
        durable_location = SimpleNamespace(location_kind="google_drive")
        size_bytes = 10
        integrity_ref = "x"
    class Bounded:
        record = Row()
    monkeypatch.setattr(cda, "_bounded_rows", lambda rows: [Bounded()])
    request = _drive_request(
        monkeypatch, history_store=store,
        claw_drive_artifact_reader=SimpleNamespace(read_authorized_artifact=broken))
    await _log(caplog, cda, "drive_read",
               lambda: cda._deliver(request, preview=False))

def _connect_request(monkeypatch, port):
    monkeypatch.setattr(clc, "auth_ready", lambda request: True)
    monkeypatch.setattr(clc, "current_user_id", lambda request: USER)
    return _req(state=SimpleNamespace(claw_local_connect=port))

async def test_local_connect_body_failure_logs(monkeypatch, caplog):
    port = SimpleNamespace(configured=True, allowed_owner_ids={USER},
                           issue_pairing_challenge=broken_sync)
    request = _connect_request(monkeypatch, port)
    async def broken_body():
        raise RuntimeError(BODY)
    request.body = broken_body
    await _log(caplog, clc, "connect_body", lambda: clc.claw_local_connect(request))

async def test_local_connect_mint_failure_logs(monkeypatch, caplog):
    port = SimpleNamespace(configured=True, allowed_owner_ids={USER},
                           issue_pairing_challenge=broken_sync)
    request = _connect_request(monkeypatch, port)
    await _log(caplog, clc, "connect_mint", lambda: clc.claw_local_connect(request))

async def test_desktop_authenticate_failure_logs(monkeypatch, caplog):
    headers = {dcr.DEVICE_SESSION_ID_HEADER: "sess_1",
               dcr.DEVICE_SESSION_BINDING_REF_HEADER: "bind_1",
               dcr.DEVICE_SESSION_CREDENTIAL_HEADER: "QUJD"}
    request = _req(headers=headers, state=SimpleNamespace(
        desktop_device_session_authority=SimpleNamespace(
            configured=True, authenticate_device_session=broken)))
    await _log(caplog, dcr, "authenticate_request",
               lambda: dcr._authenticate_request(request))

async def test_desktop_conversations_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(dcr, "_authenticate_request", returns(("acct", None)))
    request = _req(state=SimpleNamespace(history_store=SimpleNamespace(
        list_conversations=broken)))
    await _log(caplog, dcr, "conversation_list",
               lambda: dcr.desktop_conversations(request))

async def test_desktop_conversation_detail_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(dcr, "_authenticate_request", returns(("acct", None)))
    request = _req(path_params={"conversation_id": CHAT}, state=SimpleNamespace(
        history_store=SimpleNamespace(get_conversation=broken)))
    await _log(caplog, dcr, "conversation_detail",
               lambda: dcr.desktop_conversation_detail(request))

def _helper_ready_request(monkeypatch, pairing, store):
    monkeypatch.setattr(mhr, "_channel_source", lambda request: object())
    monkeypatch.setattr(mhr, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(mhr, "_read_body", returns(
        {"device_id": "pc_" + "a" * 32, "helper": {}}))
    monkeypatch.setattr(mhr, "validate_helper_ready", lambda wire: {})
    return _req(state=SimpleNamespace(
        pc_device_pairing_store=pairing, mesh_device_drive_store=store))

async def test_mesh_helper_ready_failure_logs(monkeypatch, caplog):
    pairing = SimpleNamespace(device_scope=broken)
    request = _helper_ready_request(monkeypatch, pairing,
                                    SimpleNamespace(upsert_helper_ready=returns(True)))
    await _log(caplog, mhr, "helper_ready_report",
               lambda: mhr.mesh_device_helper_ready_report(request))

async def test_mesh_helper_seed_failure_logs(caplog):
    pairing = SimpleNamespace(seed_reported_share_candidates=broken)
    result, _ = await _log(caplog, mhr, "seed_reported_shares",
                           lambda: mhr._seed_reported_shares(
                               pairing, {"device_id": "pc_1"},
                               {"share_candidates": [{"path": "C:/a"}]},
                               datetime.now(timezone.utc)))
    assert result is None

async def test_pc_registration_receipt_failure_logs(caplog):
    request = _req(state=SimpleNamespace(history_store=SimpleNamespace(
        get_oracle_mesh_dispatch_for_owner=broken)))
    await _log(caplog, phr, "receipt_view",
               lambda: phr._receipt_view(request, {"actor_user_id": USER, "dispatch_id": "d1"}))

async def test_pc_registration_refresh_failure_logs(caplog):
    state = SimpleNamespace(
        pc_device_pairing_store=SimpleNamespace(list_active_device_ids=broken),
        mesh_device_drive_store=object())
    await _log(caplog, phr, "refresh_rows",
               lambda: phr._refresh_rows(_req(state=state), uid=USER, dry=True, owner=None))

async def test_pc_update_list_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(phu, "current_user_id", lambda request: USER)
    state = SimpleNamespace(pc_device_pairing_store=SimpleNamespace(
        list_helper_update_preferences=broken))
    await _log(caplog, phu, "list_updates",
               lambda: phu.list_updates(_req(state=state)))

async def test_pc_update_change_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(phu, "current_user_id", lambda request: USER)
    monkeypatch.setattr(phu, "_body", returns({"action": "update"}))
    state = SimpleNamespace(pc_device_pairing_store=SimpleNamespace(
        list_helper_update_preferences=broken))
    request = _req(path_params={"link_id": "l1"}, state=state)
    await _log(caplog, phu, "change_update",
               lambda: phu.change_update(request))

async def test_pc_work_metrics_report_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(pwm, "_verified", lambda *args: True)
    monkeypatch.setattr(pwm, "record_turn", broken)
    request = _req(headers={"content-type": "application/json",
                            pwm.PROOF_TIME_HEADER: "0"}, body=b"{}",
                   state=SimpleNamespace(account_data_db=object()))
    await _log(caplog, pwm, "report_metrics",
               lambda: pwm._report(request, "secret"))

async def test_pc_work_metrics_recent_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(pwm, "_central_admin", returns(None))
    monkeypatch.setattr(pwm, "parse_query", lambda query: ({}, 5))
    monkeypatch.setattr(pwm, "recent_turns", broken)
    request = _req(query_params={}, state=SimpleNamespace(account_data_db=object()))
    await _log(caplog, pwm, "recent_turns",
               lambda: pwm.recent_pc_work_turns(request))

async def test_util_excel_grade_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(uer, "verified_member_grade", broken)
    result, _ = await _log(caplog, uer, "grade_for_caps",
                           lambda: uer._grade_for_caps(_req(), USER))
    # #10034 B1: an unknown/unreadable grade is unavailable, never free.
    assert result.status_code == 503
    assert json.loads(result.body) == {"error": {
        "code": "member_grade_unavailable",
        "message": "잠시 후 다시 시도해 주세요",
    }}

class _Spool:
    async def __aenter__(self):
        return SimpleNamespace(read=lambda: b"xlsx")

    async def __aexit__(self, *args):
        return False

async def test_util_excel_review_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(uer, "auth_ready", lambda request: True)
    monkeypatch.setattr(uer, "current_user_id", lambda request: USER)
    monkeypatch.setattr(uer, "verified_pc_tool_limits", broken)
    monkeypatch.setattr(uer, "record_for_request", returns(None))
    monkeypatch.setattr(uer, "open_bounded_spooled_request", lambda *args, **kw: _Spool())
    monkeypatch.setattr(uer, "read_xlsx_table", broken_sync)
    request = _req(headers={"content-type": "application/octet-stream",
                            "x-padiem-media-type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            "x-padiem-filename": "a.xlsx"},
                   state=SimpleNamespace(settings=None, usage_gate_enforced=False))
    await _log(caplog, uer, "excel_review", lambda: uer.util_excel_review(request))

async def test_skill_route_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ask, "_authority", broken)
    await _log(caplog, ask, "skill_route", lambda: ask._route(_req(), ask._create))

async def test_android_disconnect_failure_logs(monkeypatch, caplog):
    from app import auth_routes, b54_canonical_session
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(adp, "_phone_completion",
                        lambda request: SimpleNamespace(disconnect=broken))
    monkeypatch.setattr(adp, "expected_browser_origins", lambda settings: {"https://x"})
    monkeypatch.setattr(b54_canonical_session, "resolve_current_b54_canonical_session", broken)
    request = _req(headers={"origin": "https://x"}, state=SimpleNamespace(settings=object()))
    await _log(caplog, adp, "enrollment_disconnect",
               lambda: adp.android_enrollment_disconnect(request))

async def test_attachment_claimed_failure_logs(caplog):
    binding = SimpleNamespace(prepare=broken_sync)
    result, _ = await _log(caplog, cal, "attachment_claimed",
                           lambda: cal.attachment_claimed(binding, USER, "file_" + "a" * 32))
    # #10222: a persistent read failure fails closed after one retry.
    assert result is True

async def test_chat_pc_session_card_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cps, "_transport_enabled", lambda request: True)
    monkeypatch.setattr(cps, "_owner", broken)
    await _log(caplog, cps, "session_card_request",
               lambda: cps.session_card_request(_req(state=SimpleNamespace())))

async def test_artifact_preview_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cap, "_resolve_canonical_owner", returns(("u", "t")))
    monkeypatch.setattr(cap, "_owns_generated_document", returns(True))
    request = _req(path_params={"document_id": "doc_" + "a" * 32}, state=SimpleNamespace(
        workspace_document_store=SimpleNamespace(get_for_tenant=broken)))
    await _log(caplog, cap, "artifact_inline_preview",
               lambda: cap.claw_artifact_inline_preview(request))

async def test_automation_rules_list_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(arr, "_require_owner", lambda request: USER)
    monkeypatch.setattr(arr, "_resolve_tenant_or_read_failure", returns(("t", None)))
    request = _req(state=SimpleNamespace(
        claw_automation_store=SimpleNamespace(list_rules=broken_sync)))
    await _log(caplog, arr, "rules_list", lambda: arr.claw_automation_rules(request))

async def test_artifact_followup_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(car, "auth_ready", lambda request: True)
    monkeypatch.setattr(car, "current_user_id", lambda request: USER)
    monkeypatch.setattr(car, "_resolve_canonical_tenant", returns("ws"))
    request = _req(path_params={"conversation_id": CHAT}, query_params={},
                   state=SimpleNamespace(history_store=SimpleNamespace(
                       verify_owner_conversation_artifacts=broken,
                       list_owner_conversation_artifacts=returns([]))))
    await _log(caplog, car, "artifact_followup",
               lambda: car.claw_conversation_artifact_followup(request))

async def test_local_access_directory_failure_logs(monkeypatch, caplog):
    import app.claw_device_directory_routes as cddr
    import app.claw_memory_routes as cmr
    monkeypatch.setattr(cla, "auth_ready", lambda request: True)
    monkeypatch.setattr(cla, "current_user_id", lambda request: USER)
    monkeypatch.setattr(cmr, "_resolve_memory_workspace", returns("ws"))
    monkeypatch.setattr(cddr, "_read_device_directory", broken)
    source = SimpleNamespace(configured=True, project_local_access=returns(None))
    request = _req(query_params={"conversationId": "conv_1"},
                   state=SimpleNamespace(claw_local_access_source=source))
    await _log(caplog, cla, "local_access_directory",
               lambda: cla.claw_local_access(request))

async def test_local_runner_result_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(clr, "auth_ready", lambda request: True)
    monkeypatch.setattr(clr, "current_user_id", lambda request: USER)
    request = _req(path_params={"run_id": "run_1"}, state=SimpleNamespace(
        local_task_result_source=SimpleNamespace(
            configured=True, project_local_runner_result=broken)))
    await _log(caplog, clr, "local_runner_result",
               lambda: clr.local_runner_result(request))

async def test_memory_suggestion_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cms, "_resolve_memory_workspace", broken)
    request = _req(state=SimpleNamespace(account_data_db=object(), history_store=object()))
    await _log(caplog, cms, "memory_suggestion_view",
               lambda: cms.memory_suggestion_view(request, USER))

async def test_office_preview_failure_logs(caplog):
    response, _ = await _log(caplog, cop, "office_preview",
                             lambda: cop._staged(broken, owner_id=USER,
                                                 run_id="run_1", kind="pdf"))
    assert response.status_code == 404

async def test_typed_text_deposit_failure_logs(caplog):
    result, _ = await _log(caplog, dtt, "deposit_typed_text",
                           lambda: dtt.deposit_typed_text(SimpleNamespace(call=broken), "hi"))
    assert result is None

async def test_grounding_usage_record_failure_logs(caplog):
    adapter = grounding._CoreWebProviderAdapter(object(), usage_recorder=broken)
    await _log(caplog, grounding, "usage_record",
               lambda: adapter._record_usage("web_search"))

async def test_lovetree_handoff_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(lar, "_store", lambda request: SimpleNamespace(create=broken))
    monkeypatch.setattr(lar, "_settings", lambda request: object())
    monkeypatch.setattr(lar, "is_lovetree_login_request", lambda value: True)
    monkeypatch.setattr(lar, "allowed_return_origin", lambda value: "http://localhost:8788")
    request = _req(query_params={"state": "s", "return_origin": "http://localhost:8788"})
    await _log(caplog, lar, "lovetree_handoff_start",
               lambda: lar.lovetree_handoff_start(request))

async def test_meeting_drive_upload_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(mdu, "auth_ready", lambda request: True)
    monkeypatch.setattr(mdu, "current_user_id", lambda request: USER)
    monkeypatch.setattr(mdu, "expected_browser_origin", lambda settings: "https://x")
    monkeypatch.setattr(mdu, "verified_pc_tool_limits", returns(SimpleNamespace()))
    monkeypatch.setattr(mdu, "for_pc_limits", lambda verified: SimpleNamespace(
        meeting_drive_audio_bytes=None, meeting_drive_text_bytes=None))
    request = _req(headers={"origin": "https://x",
                            "content-type": "application/json"},
                   body=json.dumps({"mime_type": "audio/webm", "byte_size": 10}).encode(),
                   state=SimpleNamespace(
                       settings=object(),
                       history_store=SimpleNamespace(get_user=broken),
                       identity_shadow_store=object(),
                       control_plane_identity_authority=object(),
                       meeting_drive_upload_session_port=object()))
    await _log(caplog, mdu, "meeting_drive_upload_session",
               lambda: mdu.meeting_drive_upload_session(request))

async def test_pc_delegation_save_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(pdr, "current_user_id", lambda request: USER)
    monkeypatch.setattr(pdr, "validate_stored_pc_delegation", lambda data: data)
    request = _req(headers={"content-type": "application/json"}, body=b"{}",
                   state=SimpleNamespace(
                       pc_delegation_store=SimpleNamespace(save=broken)))
    await _log(caplog, pdr, "delegation_save",
               lambda: pdr.pc_delegation_put(request))

async def test_pairing_install_helper_pair_failure_logs(monkeypatch, caplog):
    import app.pc_helper_rollout as rollout
    monkeypatch.setattr(pdp, "user_helper_config", lambda url, sha: ("u", "s"))
    monkeypatch.setattr(phv, "helper_manifest", lambda state: {"version": "1"})
    monkeypatch.setattr(rollout, "device_offer", broken)
    result, _ = await _log(caplog, pdp, "install_helper_pair",
                           lambda: pdp._install_helper_pair(SimpleNamespace()))
    assert result is None

class _RelaySocket:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def recv(self):
        raise RuntimeError(BODY)

    async def close(self):
        return None

async def test_voice_relay_recv_failure_logs(monkeypatch, caplog):
    async def connect(url):
        return _RelaySocket()
    monkeypatch.setitem(sys.modules, "websockets", SimpleNamespace(connect=connect))
    connector = vr.SettingsRelayConnector(origin="wss://relay.example")
    link = await connector.open(token="t", session={})
    result, _ = await _log(caplog, vr, "relay_recv", lambda: link.recv())
    assert result is None

class _RelayWs:
    def __init__(self, *, link, close_error=False):
        self.app = SimpleNamespace(state=SimpleNamespace(
            settings=None,
            voice_relay_connector=SimpleNamespace(open=returns(link))))
        self.headers = {"origin": "https://x"}
        self.closed = None
        self.close_error = close_error

    async def accept(self):
        return None

    async def close(self, code=None):
        if self.close_error:
            raise RuntimeError(BODY)

    async def iter_text(self):
        if False:
            yield ""

    async def send_text(self, data):
        return None

def _relay_link(*, close_error=False):
    async def send(data):
        return None

    async def recv():
        return None

    async def close():
        if close_error:
            raise RuntimeError(BODY)

    return SimpleNamespace(send=send, recv=recv, close=close)

async def test_voice_relay_link_close_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(vr, "expected_browser_origins", lambda settings: {"https://x"})
    monkeypatch.setattr(vr, "_mint_server_side", returns(("tok", {"model": None})))
    ws = _RelayWs(link=_relay_link(close_error=True))
    await _log(caplog, vr, "relay_link_close",
               lambda: vr.voice_relay_ws(ws, session_resolver=returns(SimpleNamespace())))

async def test_voice_relay_ws_close_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(vr, "expected_browser_origins", lambda settings: {"https://x"})
    monkeypatch.setattr(vr, "_mint_server_side", returns(("tok", {"model": None})))
    ws = _RelayWs(link=_relay_link(), close_error=True)
    await _log(caplog, vr, "relay_ws_close",
               lambda: vr.voice_relay_ws(ws, session_resolver=returns(SimpleNamespace())))

async def test_central_admin_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmc, "auth_ready", lambda request: True)
    monkeypatch.setattr(cmc, "current_user_id", lambda request: USER)
    request = _req(state=SimpleNamespace(
        central_model_admin_authorizer=SimpleNamespace(
            is_global_model_admin=broken_sync)))
    await _log(caplog, cmc, "central_admin", lambda: cmc._central_admin(request))

async def test_central_catalog_failure_logs(caplog):
    request = _req(state=SimpleNamespace(
        b14_model_choice_resolver=SimpleNamespace(list_selectable_models=broken_sync)))
    result, _ = await _log(caplog, cmc, "catalog", lambda: cmc._catalog(request))
    assert result is None

async def test_central_registered_catalog_failure_logs(caplog):
    request = _req(state=SimpleNamespace(
        b14_model_choice_resolver=SimpleNamespace(list_registered_models=broken_sync)))
    result, _ = await _log(caplog, cmc, "registered_catalog",
                           lambda: cmc._registered_catalog(request))
    assert result is None

async def test_central_admin_snapshot_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmc, "_central_admin", returns(None))
    monkeypatch.setattr(cmc, "_catalog", returns([{"model_id": "p/m", "name": "Model"}]))
    request = _req(query_params={}, state=SimpleNamespace(
        central_model_policy_store=None,
        b66_member_admin_store=SimpleNamespace(model_policy=broken_sync)))
    request.state = SimpleNamespace(catalog_limits=None)
    await _log(caplog, cmc, "admin_snapshot",
               lambda: cmc.central_model_admin_snapshot(request))

def _policy_request(body, **state):
    return _req(headers={"content-type": "application/json"},
                body=json.dumps(body).encode(), state=SimpleNamespace(**state))

async def test_policy_change_preview_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmpw, "_authorized", returns(None))
    monkeypatch.setattr(cmpw, "_body", returns({
        "model_id": "p/m", "targets": [
            {"product_id": "central", "tier": "FREE", "action": "allow"}]}))
    monkeypatch.setattr(cmpw, "_grant", broken_sync)
    request = _policy_request({}, central_model_policy_write_key=b"k" * 32)
    await _log(caplog, cmpw, "change_preview",
               lambda: cmpw.central_model_change_preview(request))

async def test_policy_rollback_preview_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmpw, "_authorized", returns(None))
    monkeypatch.setattr(cmpw, "_body", returns({"target_revision": 1}))
    monkeypatch.setattr(cmpw, "_grant", broken_sync)
    await _log(caplog, cmpw, "rollback_preview",
               lambda: cmpw.central_model_rollback_preview(_policy_request({})))

async def test_policy_change_apply_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmpw, "_authorized", returns(None))
    monkeypatch.setattr(cmpw, "_body", returns({"confirmation_receipt": "r"}))
    monkeypatch.setattr(cmpw, "_grant", broken_sync)
    await _log(caplog, cmpw, "change_apply",
               lambda: cmpw.central_model_change_apply(_policy_request({})))

async def test_policy_change_audit_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmpw, "_authorized", returns(None))
    request = _req(query_params={}, state=SimpleNamespace(
        central_model_policy_store=SimpleNamespace(audit=broken)))
    await _log(caplog, cmpw, "change_audit",
               lambda: cmpw.central_model_change_audit(request))

def _raising_print(*args, **kwargs):
    raise RuntimeError(BODY)

async def test_shadow_record_denylist_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(asv, "_denylist_clock", broken_sync)
    await _log(caplog, asv, "record_denylist",
               lambda: asv.record_denylist("sid", "acct"))

async def test_shadow_record_denylist_cookie_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(asv, "_get_shadow_verifier",
                        lambda: SimpleNamespace(verify=broken_sync))
    cookies = SimpleNamespace(get=lambda name: "token")
    await _log(caplog, asv, "record_denylist_cookie",
               lambda: asv.record_denylist_from_access_cookie(cookies))

async def test_shadow_cached_kids_failure_logs(caplog):
    verifier = SimpleNamespace(clock=broken_sync)
    result, _ = await _log(caplog, asv, "cached_kids",
                           lambda: asv._cached_kids(verifier))
    assert result is None

async def test_shadow_prewarm_retry_loop_failure_logs(monkeypatch, caplog):
    import builtins
    monkeypatch.setattr(asv, "time", SimpleNamespace(sleep=lambda delay: None))
    monkeypatch.setattr(asv, "_prewarm_once", broken_sync)
    monkeypatch.setattr(builtins, "print", _raising_print)
    await _log(caplog, asv, "prewarm_retry_loop",
               lambda: asv._prewarm_retry_loop(2, 0))

async def test_shadow_prewarm_failure_logs(monkeypatch, caplog):
    import builtins
    monkeypatch.setattr(asv, "shadow_enabled", lambda: True)
    monkeypatch.setattr(asv, "_prewarm_once", broken_sync)
    monkeypatch.setattr(builtins, "print", _raising_print)
    await _log(caplog, asv, "prewarm_shadow_verifier",
               lambda: asv.prewarm_shadow_verifier())

async def test_shadow_cookie_headers_failure_logs(caplog):
    scope = SimpleNamespace(get=lambda key: (_ for _ in ()).throw(RuntimeError(BODY)))
    result, _ = await _log(caplog, asv, "cookie_headers",
                           lambda: asv._cookie(scope, "padiem_session"))
    assert result is None

async def test_shadow_cookie_decode_failure_logs(caplog):
    scope = {"headers": [(1, b"x")]}
    result, _ = await _log(caplog, asv, "cookie_decode",
                           lambda: asv._cookie(scope, "padiem_session"),
                           exception="AttributeError")
    assert result is None

async def test_shadow_shared_user_scope_failure_logs(caplog):
    scope = SimpleNamespace(get=lambda key: (_ for _ in ()).throw(RuntimeError(BODY)))
    result, _ = await _log(caplog, asv, "shared_user_scope",
                           lambda: asv._shared_user_from_scope(scope))
    assert result is None

async def test_shadow_compare_fallback_failure_logs(monkeypatch, caplog):
    import builtins
    monkeypatch.setattr(asv, "shadow_enabled", lambda: True)
    monkeypatch.setattr(asv, "_run_shadow_compare", broken_sync)
    monkeypatch.setattr(builtins, "print", _raising_print)
    await _log(caplog, asv, "shadow_compare_fallback",
               lambda: asv.run_shadow_compare(None, None))
