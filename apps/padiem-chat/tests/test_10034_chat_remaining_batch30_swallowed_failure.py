"""#10034 chat batch 30: swallowed failures keep their answer and log kind/place.
Each handler records one line with its module event and the stage named below.
No test asserts a standard-library file or line number; the place is only checked
to be the raising fake.
"""
from __future__ import annotations
import inspect
import json
import logging
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile
import pytest
from app import (
    account_skill_revision as asr,
    apps_ai as aai,
    auth_ui_limits as aul,
    b14_client as b14,
    calendar_projection as cp,
    calendar_session_authority as csa,
    central_model_final_dispatch_guard as cfdg,
    central_model_pre_dispatch_advice as cmpa,
    chat_pc_exclusion as cpe,
    connector_android_read_routes as car,
    connector_dependents_routes as cdr,
    connector_ticket_routes as ctkr,
    connector_txt_read_routes as ctr,
    document_convert_page_image as dcpi,
    document_convert_scan as dcs,
    local_p01_engine as lp01,
    model_admin_ext_routes as maer,
    model_admin_provider_register as mapr,
    ops_pc_self_heal as opsh,
    owner_model_preview_routes as ompr,
    persona_key_routes as pkr,
    same_origin_guard as sog,
    service_binding_response as sbr,
    voice_stt_rpc as vsr,
    workspace_storage as ws,
)
from app.config import Settings
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, broken_sync, only_entry, request_stub, returns,
    returns_value,
)
pytestmark = pytest.mark.asyncio
def _logger_name(module):
    for name in ("_LOG", "log", "logger", "_STT_RPC_LOG"):
        logger = getattr(module, name, None)
        if isinstance(logger, logging.Logger):
            return logger.name
    raise AssertionError(f"no logger on {module.__name__}")
async def _log(caplog, module, stage, call, *, exception="RuntimeError"):
    log = _logger_name(module)
    event = module.__name__.rsplit(".", 1)[-1]
    with caplog.at_level(logging.WARNING, logger=log):
        result = call()
        if inspect.isawaitable(result):
            result = await result
    entry = only_entry(caplog, log, event=event, stage=stage, exception=exception)
    return result, entry
async def _log_raises(caplog, module, stage, call, exc_type,
                      *, exception="RuntimeError"):
    log = _logger_name(module)
    event = module.__name__.rsplit(".", 1)[-1]
    with caplog.at_level(logging.WARNING, logger=log):
        with pytest.raises(exc_type):
            result = call()
            if inspect.isawaitable(result):
                await result
    entry = only_entry(caplog, log, event=event, stage=stage, exception=exception)
    return entry
def _code(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    return response.status_code, (error.get("code") if isinstance(error, dict) else error)
def _req(**kwargs):
    kwargs.setdefault("state", SimpleNamespace())
    return request_stub(**kwargs)
def _scan_run(*, bucket=None, ledger=None):
    run = object.__new__(dcs._ScanRun)
    run.user_id = USER
    run.item = SimpleNamespace(id="item1")
    run.job = SimpleNamespace(id="job1")
    run.plan = SimpleNamespace(page_count=1)
    run.scan_pages = (SimpleNamespace(number=1),)
    run.markdown_key = "doc/job1/item1.md"
    run.reader = SimpleNamespace(read_page=lambda image: SimpleNamespace(markdown="x"))
    run.base_markdown = ""
    run.daily_limit = None
    run.now = lambda: datetime.now(timezone.utc)
    run.rows = {1: SimpleNamespace(page_number=1, markdown_key="m1",
                                   status="read", read=True,
                                   public_dict=lambda: {})}
    run.replacements = {}
    run.bucket = bucket
    run.ledger = ledger
    return run
async def test_scan_finish_refresh_job_failure_logs(caplog):
    run = _scan_run(
        bucket=SimpleNamespace(put=returns(None), delete=returns(None)),
        ledger=SimpleNamespace(complete_item=returns(None), refresh_job=broken))
    result, _ = await _log(caplog, dcs, "refresh_job",
                           lambda: run.finish(failed=False, error_code=None))
    assert result["status"] == dcs.JOB_STATUS_REVIEWED
async def test_scan_finish_page_markdown_cleanup_failure_logs(caplog):
    run = _scan_run(
        bucket=SimpleNamespace(put=returns(None), delete=broken),
        ledger=SimpleNamespace(complete_item=returns(None), refresh_job=returns(None)))
    result, _ = await _log(caplog, dcs, "page_markdown_cleanup",
                           lambda: run.finish(failed=False, error_code=None))
    assert result["status"] == dcs.JOB_STATUS_REVIEWED
async def test_scan_read_one_image_cleanup_failure_logs(caplog):
    row = SimpleNamespace(page_number=1, attempts=0)
    run = _scan_run(
        bucket=SimpleNamespace(put=returns(None), delete=broken),
        ledger=SimpleNamespace(complete_scan_page=returns("row")))
    run.reader = SimpleNamespace(read_page=lambda image: SimpleNamespace(
        status=dcs.READ_STATUS_OK, markdown="m", error_code=None,
        attempts=1, prompt_tokens=0, reasoning_tokens=0,
        completion_tokens=0, seconds=0))
    page = SimpleNamespace(number=1, image_jpeg=b"img")
    result, _ = await _log(caplog, dcs, "page_image_cleanup",
                           lambda: run.read_one(page, row))
    assert result == "row"
async def test_calendar_claw_run_projection_failure_logs(caplog):
    calendar_store = SimpleNamespace(
        list_work_logs=returns([]), list_appointments=returns([]))
    history_store = SimpleNamespace(
        list_recent_claw_runs=returns([{"created_at": "bad"}]))
    result, _ = await _log(
        caplog, cp, "claw_run_projection",
        lambda: cp.build_range_projection(
            f"owner:{USER}", datetime(2026, 12, 1).date(),
            datetime(2026, 12, 2).date(), "UTC",
            calendar_store=calendar_store, history_store=history_store,
            user_id=USER), exception="CalendarContractError")
    assert result["items"] == []
async def test_calendar_automation_projection_failure_logs(caplog):
    class _BrokenScheduled:
        @property
        def scheduled_time(self):
            raise RuntimeError(BODY)
    calendar_store = SimpleNamespace(
        list_work_logs=returns([]), list_appointments=returns([]))
    automation_store = SimpleNamespace(list_runs=returns([_BrokenScheduled()]))
    result, _ = await _log(
        caplog, cp, "automation_run_projection",
        lambda: cp.build_range_projection(
            "ws1", datetime(2026, 12, 1).date(), datetime(2026, 12, 2).date(),
            "UTC", calendar_store=calendar_store, automation_store=automation_store))
    assert result["items"] == []
async def test_chat_pc_exclusion_model_lookup_failure_logs(monkeypatch, caplog):
    import app.chat_pc_drive as drive
    monkeypatch.setattr(drive, "chat_pc_route_declares_tools", returns(False))
    request = _req(state=SimpleNamespace(
        b14_model_choice_resolver=SimpleNamespace(list_registered_models=broken)))
    result, _ = await _log(
        caplog, cpe, "registered_model_lookup",
        lambda: cpe.pc_tool_omission_reason(request, uid=USER, model_id="m"))
    assert result == "model_without_tools"
async def test_chat_pc_exclusion_pc_context_failure_logs(monkeypatch, caplog):
    import app.chat_pc_drive as drive
    monkeypatch.setattr(drive, "chat_pc_route_declares_tools", returns(True))
    monkeypatch.setattr(drive, "_resolve_chat_owner", broken)
    result, _ = await _log(
        caplog, cpe, "pc_work_context",
        lambda: cpe.pc_tool_omission_reason(_req(), uid=USER, model_id="m"))
    assert result == "pc_not_verified"
async def test_account_skill_revision_usage_record_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(asr, "auth_ready", lambda request: True)
    monkeypatch.setattr(asr, "current_user_id", lambda request: USER)
    monkeypatch.setattr(
        asr, "AccountSkillStore",
        lambda db: SimpleNamespace(
            _statement=lambda *a, **k: SimpleNamespace(run=broken_sync)))
    request = _req(state=SimpleNamespace(
        account_data_db=object(), settings=object(), history_store=object()))
    result, _ = await _log(
        caplog, asr, "usage_record",
        lambda: asr.record_used_skill(
            request, {"id": "skl1", "version": 1}, "run1", "fix"))
    assert result is None
class _CloseFailsStream:
    def __aiter__(self):
        async def gen():
            if False:
                yield None
        return gen()
    async def aclose(self):
        raise RuntimeError(BODY)
async def test_apps_ai_stream_close_failure_logs(caplog):
    service = object.__new__(aai.AppsAIService)
    stream = SimpleNamespace(events=_CloseFailsStream())
    async def collect():
        return [frame async for frame in service._stream_frames(
            stream, SimpleNamespace(name="chat"), {}, 0, 0.0)]
    result, _ = await _log(caplog, aai, "stream_close", collect)
    assert len(result) == 1
async def test_auth_ui_limits_verified_limits_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(aul, "verified_pc_tool_limits", broken)
    result, _ = await _log(caplog, aul, "verified_limits",
                           lambda: aul.verified_ui_limits(_req(), USER))
    assert set(result) == set(aul._project(aul.MEMBER_LIMITS))
async def test_calendar_session_authority_profile_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(csa, "auth_ready", lambda request: True)
    request = _req(state=SimpleNamespace(
        history_store=SimpleNamespace(get_user=broken)))
    result, _ = await _log(
        caplog, csa, "user_profile_read",
        lambda: csa.resolve_calendar_session(
            request, path=csa.CALENDAR_PATH_STATUS, user_id=USER))
    assert result.reason == csa.CALENDAR_SESSION_UNAVAILABLE
async def test_document_convert_page_image_object_read_failure_logs(monkeypatch, caplog):
    item = SimpleNamespace(page_count=1, original_key="orig")
    monkeypatch.setattr(dcpi, "_resolve_item", returns((USER, None, object(), item, None, None)))
    monkeypatch.setattr(dcpi, "_enter_gate", returns(True))
    monkeypatch.setattr(dcpi, "_gate", lambda: SimpleNamespace(release=lambda: None))
    monkeypatch.setattr(dcpi, "_r2_call", broken)
    request = _req(path_params={"page_no": "1"})
    response, _ = await _log(caplog, dcpi, "original_object_read",
                             lambda: dcpi.convert_item_original_page(request))
    assert response.status_code == 503
async def test_voice_stt_rpc_transport_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(vsr, "_consume_service_id", returns(True))
    monkeypatch.setattr(vsr, "read_bounded_request_body", returns(b"{}"))
    monkeypatch.setattr(vsr, "_verify_service_proof",
                        lambda **kw: {"service_id": "svc", "at": 1,
                                      "payload": {"op": "live_token",
                                                  "productId": "p",
                                                  "sessionId": "s"}})
    transport = SimpleNamespace(live_token=broken)
    request = _req(headers={"content-type": "application/json"}, body=b"{}",
                   state=SimpleNamespace(
                       settings=SimpleNamespace(voice_rpc_secret="s" * 40),
                       history_store=SimpleNamespace(consume_service_id=returns(True)),
                       voice_stt_transport=transport))
    request.url = SimpleNamespace(path=vsr.VOICE_RPC_PATH)
    response, _ = await _log(caplog, vsr, "voice_stt_transport",
                             lambda: vsr.voice_stt_rpc(request))
    assert _code(response) == (502, "voice_stt_failed")
CANONICAL_USER = "usr_" + "a" * 32
def _selection(user=CANONICAL_USER, product="chat", tier="PRO",
               model="test-provider/model-a"):
    return cmpa.VerifiedProductModelSelection(
        canonical_user_id=user, workspace_id=cmpa.GLOBAL_WORKSPACE,
        product_id=product, tier=tier, exact_model_id=model,
        authority_ref="canonical-product-session")
async def test_final_dispatch_guard_session_read_failure_logs(caplog):
    guard = cfdg.FinalDispatchGuard(
        selection=_selection(), current_session_reader=broken,
        store=object(), b14_catalog_source=object(), authorized_revision=1)
    decision, _ = await _log(caplog, cfdg, "session_read", guard.authorize)
    assert decision.reason == "missing_session_authority"
async def test_final_dispatch_guard_evaluation_failure_logs(monkeypatch, caplog):
    session = cfdg.DispatchSessionContext(
        canonical_user_id=CANONICAL_USER, workspace_id=cmpa.GLOBAL_WORKSPACE,
        product_id="chat", member_tier="PRO", product_capability_verified=True)
    monkeypatch.setattr(cfdg, "inspect_pre_dispatch_policy", broken)
    guard = cfdg.FinalDispatchGuard(
        selection=_selection(), current_session_reader=returns(session),
        store=object(), b14_catalog_source=object(), authorized_revision=1)
    decision, _ = await _log(caplog, cfdg, "dispatch_evaluation", guard.authorize)
    assert decision.reason == "final_dispatch_guard_unavailable"
async def test_final_dispatch_guard_request_body_read_failure_logs(caplog):
    result, _ = await _log(
        caplog, cfdg, "request_body_read",
        lambda: cfdg._request_payload(SimpleNamespace(aread=broken)))
    assert result is None
async def test_final_dispatch_guard_request_body_json_failure_logs(caplog):
    result, _ = await _log(
        caplog, cfdg, "request_body_json",
        lambda: cfdg._request_payload(
            SimpleNamespace(aread=returns(b"{not json"))),
        exception="JSONDecodeError")
    assert result is None
async def test_persona_key_issue_rollback_failure_logs(monkeypatch, caplog):
    async def confirmation_fails(*args, **kwargs):
        raise pkr.PersonaEmailConfirmationError("unconfirmed")
    store = SimpleNamespace(is_canonical_google_account=returns(False), revoke=broken)
    monkeypatch.setattr(pkr, "_central_admin", returns(None))
    monkeypatch.setattr(pkr, "current_user_id", lambda request: USER)
    monkeypatch.setattr(pkr, "_store", lambda request: store)
    monkeypatch.setattr(pkr, "_json_body", returns({"account_id": "acct"}))
    monkeypatch.setattr(pkr, "issue_persona_key",
                        returns(({"id": "row1", "account_id": "acct"}, "rawkey")))
    monkeypatch.setattr(pkr, "confirm_persona_key_email", confirmation_fails)
    response, _ = await _log(caplog, pkr, "key_revoke_rollback",
                             lambda: pkr.admin_persona_keys_issue(_req()))
    assert _code(response) == (503, "persona_key_rollback_failed")
async def test_persona_key_list_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(list_all=broken)
    monkeypatch.setattr(pkr, "_central_admin", returns(None))
    monkeypatch.setattr(pkr, "_store", lambda request: store)
    response, _ = await _log(caplog, pkr, "key_list",
                             lambda: pkr.admin_persona_keys_list(_req()))
    assert _code(response) == (503, "persona_key_unavailable")
async def test_persona_key_revoke_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(revoke=broken)
    monkeypatch.setattr(pkr, "_central_admin", returns(None))
    monkeypatch.setattr(pkr, "_store", lambda request: store)
    request = _req(path_params={"key_id": "pkey_" + "a" * 32})
    response, _ = await _log(caplog, pkr, "key_revoke",
                             lambda: pkr.admin_persona_keys_revoke(request))
    assert _code(response) == (503, "persona_key_unavailable")
async def test_model_admin_provider_register_company_failure_logs(monkeypatch, caplog):
    import contextlib
    monkeypatch.setattr(mapr, "use_source_limits",
                        lambda limits: contextlib.nullcontext())
    monkeypatch.setattr(mapr, "_catalog_limits", lambda request: None)
    monkeypatch.setattr(mapr, "current_user_id", lambda request: USER)
    request = _req(state=SimpleNamespace(
        b14_model_ops_source=SimpleNamespace(call=broken)))
    response, _ = await _log(caplog, mapr, "provider_register_call",
                             lambda: mapr._company(request, {}))
    assert _code(response) == (502, "b14_model_ops_unavailable")
async def test_model_admin_provider_register_personal_save_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(mapr, "current_user_id", lambda request: USER)
    monkeypatch.setattr(mapr, "validate_custom_api_key", lambda value: "synthetic-key")
    monkeypatch.setattr(mapr, "request_custom_client", returns(object()))
    monkeypatch.setattr(mapr, "detect_byok", returns({
        "verified": True, "provider": "new-provider", "endpoint": None}))
    store = SimpleNamespace(save=broken)
    request = _req(state=SimpleNamespace(custom_credential_store=store))
    response, _ = await _log(
        caplog, mapr, "personal_byok_save",
        lambda: mapr._personal(request, {"provider": {}, "api_key": "synthetic"}))
    assert _code(response) == (503, "personal_byok_save_failed")
async def test_central_pre_dispatch_advice_policy_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cmpa, "KeptLedgerRead", broken_sync)
    store = SimpleNamespace(snapshot=broken)
    catalog = SimpleNamespace(list_registered_models=returns([]),
                              list_selectable_models=returns([]))
    result, _ = await _log(
        caplog, cmpa, "policy_evaluation",
        lambda: cmpa.inspect_pre_dispatch_policy(
            selection=_selection(), store=store, b14_catalog_source=catalog,
            product_capability_verified=True))
    assert result.reason == "model_policy_evaluation_unavailable"
async def test_model_admin_ext_dispatch_failure_logs(monkeypatch, caplog):
    import contextlib
    monkeypatch.setattr(maer, "_central_admin", returns(None))
    monkeypatch.setattr(maer, "use_source_limits",
                        lambda limits: contextlib.nullcontext())
    monkeypatch.setattr(maer, "_catalog_limits", lambda request: None)
    request = _req(state=SimpleNamespace(
        b14_model_ops_source=SimpleNamespace(call=broken)))
    response, _ = await _log(
        caplog, maer, "model_admin_dispatch",
        lambda: maer._dispatch(request, maer.REGISTRY_PATH, method="GET"))
    assert _code(response) == (502, "b14_model_ops_unavailable")
async def test_ops_pc_self_heal_body_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(opsh, "authorized", lambda kind, key: True)
    monkeypatch.setattr(opsh, "read_bounded_request_body", broken)
    response, _ = await _log(caplog, opsh, "self_heal_body",
                             lambda: opsh.report_self_heal(_req(headers={})))
    assert response.status_code == 400
async def test_owner_model_preview_catalog_failure_logs(monkeypatch, caplog):
    import app.auth_routes as auth_routes
    monkeypatch.setattr(auth_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(auth_routes, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ompr, "selected_admin_denial", returns(None))
    monkeypatch.setattr(ompr, "_model_roster", broken)
    request = _req(query_params={"tier": "admin"}, state=SimpleNamespace(
        b14_model_choice_resolver=SimpleNamespace(
            list_selectable_models=returns([]))))
    response, _ = await _log(caplog, ompr, "model_catalog",
                             lambda: ompr.claw_verified_model_choices(request))
    assert response.status_code == 503
def _workbook():
    out = BytesIO()
    with ZipFile(out, "w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        archive.writestr("xl/workbook.xml", '<?xml version="1.0"?><workbook/>')
        archive.writestr("xl/worksheets/sheet1.xml", "<worksheet><sheetData/></worksheet>")
    return out.getvalue()
async def test_workspace_storage_docx_cleanup_failure_logs(caplog):
    store = ws.WorkspaceDocumentStore(
        SimpleNamespace(insert=broken),
        SimpleNamespace(put=returns(None), delete=broken_sync))
    await _log_raises(
        caplog, ws, "docx_cleanup",
        lambda: store.put_generated_docx(
            tenant_id="tenant1", user_id=USER, filename="doc.docx", body=b"abc"),
        ws.WorkspaceStorageError)
async def test_workspace_storage_web_xlsx_cleanup_failure_logs(caplog):
    store = ws.WorkspaceDocumentStore(
        SimpleNamespace(insert=broken),
        SimpleNamespace(put=returns(None), delete=broken_sync))
    await _log_raises(
        caplog, ws, "web_xlsx_cleanup",
        lambda: store.put_web_xlsx(
            tenant_id="tenant1", owner_id=USER, workspace_id="ws1",
            filename="book.xlsx", body=_workbook()),
        ws.WorkspaceStorageError)
async def test_service_binding_cancel_reader_failure_logs(caplog):
    result, _ = await _log(
        caplog, sbr, "cancel_reader",
        lambda: sbr._cancel_reader(SimpleNamespace(cancel=broken)))
    assert result is None
async def test_service_binding_release_reader_failure_logs(caplog):
    result, _ = await _log(
        caplog, sbr, "release_reader",
        lambda: sbr._release_reader(SimpleNamespace(releaseLock=broken_sync)))
    assert result is None
async def test_same_origin_guard_header_failure_logs(caplog):
    result, _ = await _log(
        caplog, sog, "origin_header",
        lambda: sog._header(SimpleNamespace(get=broken_sync), b"origin"))
    assert result is None
def _txt_wire():
    return {"device_id": "dev1", "root_ref": "root1",
            "path_relative": "a.txt", "run_id": "run1", "confirmed": True}
def _txt_identity():
    return SimpleNamespace(
        resolve_connector_enrollment_consent_for_device=lambda **kw: None,
        resolve_connector_workspace=lambda **kw: None)
async def test_txt_device_profiles_failure_logs(caplog):
    source = ctr.BrokerTxtReadSource(SimpleNamespace(
        owner_device_binding=returns({}), enqueue_txt_read_command=returns({}),
        installed_txt_execution_profile=returns("x"),
        android_saf_profiles=broken))
    result, _ = await _log(
        caplog, ctr, "device_profiles",
        lambda: source.android_device_ids(account_ref="acct1", workspace_ref="ws1"))
    assert result == set()
async def test_txt_source_binding_failure_logs(monkeypatch, caplog):
    import app.control_plane_broker_pairing_client as pairing_client
    import app.worker_config as worker_config
    monkeypatch.setattr(worker_config, "binding_value", lambda env, name: "binding")
    monkeypatch.setattr(pairing_client, "CloudflareCanonicalBrokerPairingClient",
                        broken_sync)
    result, _ = await _log(caplog, ctr, "source_binding",
                           lambda: ctr.build_connector_txt_read_source(object()))
    assert result is None
async def test_txt_android_device_ids_failure_logs(caplog):
    source = SimpleNamespace(android_device_ids=broken)
    result, _ = await _log(
        caplog, ctr, "device_ids",
        lambda: ctr._android_device_ids(
            source, account_ref="acct1", workspace_ref="ws1"))
    assert result == set()
async def test_txt_request_body_failure_logs(caplog):
    request = _req(headers={"content-type": "application/json"})
    request.body = broken
    response, _ = await _log(caplog, ctr, "request_body",
                             lambda: ctr.connector_txt_read_request(request))
    assert _code(response) == (400, "txt_read_invalid_body")
async def test_txt_choose_device_profile_failure_logs(monkeypatch, caplog):
    broker = SimpleNamespace(
        owner_device_directory=returns({
            "available": True,
            "devices": [{
                "binding": {"account_ref": "acct1", "workspace_ref": "ws1",
                            "device_id": "dev1"},
                "platform": "windows", "canonical_state": "paired_offline",
            }],
        }),
        resolve_device_binding=returns({"binding_ref": "bind1"}),
        installed_txt_execution_profile=broken)
    request = _req(state=SimpleNamespace(
        control_plane_identity_authority=SimpleNamespace(
            resolve_connector_owner_scope=lambda **kw: None),
        connector_txt_read_source=broker))
    monkeypatch.setattr(ctr, "_verified_owner_request",
                        returns((SimpleNamespace(session_id="sess"), None)))
    monkeypatch.setattr(ctr, "mode_connector_read", returns({
        "account_ref": "acct1", "workspace_ref": "ws1"}))
    (device, response), _ = await _log(
        caplog, ctr, "execution_profile",
        lambda: ctr.choose_verified_txt_device(request))
    assert device is None and _code(response) == (503, "txt_read_execution_profile_unavailable")
def _txt_dispatch_request(*, source=None, history=None):
    state = SimpleNamespace(
        connector_txt_read_source=source or SimpleNamespace(configured=True),
        control_plane_identity_authority=_txt_identity(),
        history_store=history or SimpleNamespace(
            get_claw_run=returns({}), record_local_task_correlation=returns(None)))
    return _req(state=state)
def _txt_dispatch_base(monkeypatch, *, memory=None):
    monkeypatch.setattr(ctr, "_verified_owner_request",
                        returns((SimpleNamespace(session_id="sess"), None)))
    monkeypatch.setattr(ctr, "current_user_id", lambda request: USER)
    if memory is not None:
        monkeypatch.setattr(ctr, "_resolve_memory_workspace", memory)
async def test_txt_dispatch_workspace_lookup_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=broken)
    request = _txt_dispatch_request()
    response, _ = await _log(
        caplog, ctr, "workspace_lookup",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_workspace_unavailable")
async def test_txt_dispatch_consent_lookup_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    monkeypatch.setattr(ctr, "mode_connector_read", broken)
    request = _txt_dispatch_request()
    response, _ = await _log(
        caplog, ctr, "consent_lookup",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (403, "txt_read_consent_required")
async def test_txt_dispatch_workspace_consent_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    async def reader(*args, **kwargs):
        if kwargs.get("session_id") and args[1] == "consent":
            return {"device_id": "dev1", "account_ref": "acct1",
                    "workspace_ref": "ws_conn", "consent_id": "c1"}
        raise RuntimeError(BODY)
    monkeypatch.setattr(ctr, "mode_connector_read", reader)
    request = _txt_dispatch_request()
    response, _ = await _log(
        caplog, ctr, "workspace_consent",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_unconfigured")
async def test_txt_dispatch_broker_device_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    _txt_mode_ok(monkeypatch)
    source = SimpleNamespace(configured=True, resolve_device_binding=broken)
    request = _txt_dispatch_request(source=source)
    response, _ = await _log(
        caplog, ctr, "broker_device",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_broker_unavailable")
async def test_txt_dispatch_run_lookup_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    _txt_mode_ok(monkeypatch)
    source = SimpleNamespace(configured=True, resolve_device_binding=returns({
        "binding_ref": "bind1", "credential_generation": 1}))
    history = SimpleNamespace(get_claw_run=broken,
                              record_local_task_correlation=returns(None))
    request = _txt_dispatch_request(source=source, history=history)
    response, _ = await _log(
        caplog, ctr, "run_lookup",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_run_unavailable")
def _txt_mode_ok(monkeypatch):
    async def reader(*args, **kwargs):
        if args[1] == "consent":
            return {"device_id": "dev1", "account_ref": "acct1",
                    "workspace_ref": "ws_conn", "consent_id": "c1"}
        return "ws_conn"
    monkeypatch.setattr(ctr, "mode_connector_read", reader)
def _txt_run_row():
    return {"run_id": "run1", "workspace_id": "ws1", "conversation_id": "conv1"}
async def test_txt_dispatch_execution_profile_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    _txt_mode_ok(monkeypatch)
    source = SimpleNamespace(
        configured=True,
        resolve_device_binding=returns({
            "binding_ref": "bind1", "credential_generation": 1}),
        installed_txt_execution_profile=broken)
    history = SimpleNamespace(get_claw_run=returns(_txt_run_row()),
                              record_local_task_correlation=returns(None))
    request = _txt_dispatch_request(source=source, history=history)
    response, _ = await _log(
        caplog, ctr, "execution_profile_lookup",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_execution_profile_unavailable")
def _txt_mint_patches(monkeypatch):
    monkeypatch.setattr(ctr, "OwnerTxtApprovalProof", lambda **kw: object())
    monkeypatch.setattr(ctr, "mint_txt_read_receipt", lambda **kw: {
        "enqueue": {"command_id": "cmd1", "request_fingerprint": "fp1"},
        "material": {"request_id": "req1"},
        "tool_request_ref": "tool1",
    })
    monkeypatch.setattr(ctr, "command_owner_scope",
                        returns(("acct1", "ws_conn", None)))
    monkeypatch.setattr(ctr, "final_link_denial", returns(None))
async def test_txt_dispatch_command_enqueue_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    _txt_mode_ok(monkeypatch)
    _txt_mint_patches(monkeypatch)
    source = SimpleNamespace(
        configured=True,
        resolve_device_binding=returns({
            "binding_ref": "bind1", "credential_generation": 1}),
        installed_txt_execution_profile=returns(r"C:\Agent\agent.exe"),
        enqueue_txt_read_command=broken)
    history = SimpleNamespace(get_claw_run=returns(_txt_run_row()),
                              record_local_task_correlation=returns(None))
    request = _txt_dispatch_request(source=source, history=history)
    response, _ = await _log(
        caplog, ctr, "command_enqueue",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_broker_unavailable")
async def test_txt_dispatch_correlation_failure_logs(monkeypatch, caplog):
    _txt_dispatch_base(monkeypatch, memory=returns("ws1"))
    _txt_mode_ok(monkeypatch)
    _txt_mint_patches(monkeypatch)
    source = SimpleNamespace(
        configured=True,
        resolve_device_binding=returns({
            "binding_ref": "bind1", "credential_generation": 1}),
        installed_txt_execution_profile=returns(r"C:\Agent\agent.exe"),
        enqueue_txt_read_command=returns({
            "command_id": "cmd1", "revision_ref": "rev1"}))
    history = SimpleNamespace(get_claw_run=returns(_txt_run_row()),
                              record_local_task_correlation=broken)
    request = _txt_dispatch_request(source=source, history=history)
    response, _ = await _log(
        caplog, ctr, "correlation_record",
        lambda: ctr.dispatch_verified_txt_read(request, _txt_wire()))
    assert _code(response) == (503, "txt_read_correlation_unavailable")
def _android_profile():
    return {
        "profile_ref": car.ANDROID_TXT_PROFILE_REF, "platform": "android",
        "capabilities": list(car._CAPABILITIES), "read_suffix": ".txt",
        "folders": [{"root_ref": "root1", "display_name": "Root"}],
    }
def _android_source(**overrides):
    values = dict(
        configured=True,
        resolve_device_binding=returns({
            "binding_ref": "bind1", "credential_generation": 1}),
        resolve_android_saf_profile=returns(_android_profile()))
    values.update(overrides)
    return SimpleNamespace(**values)
def _android_identity():
    return SimpleNamespace(
        resolve_connector_enrollment_consent_for_device=lambda **kw: None,
        resolve_connector_workspace=lambda **kw: None)
def _android_scope_request(*, source=None, history=None):
    state = SimpleNamespace(
        connector_txt_read_source=source or _android_source(),
        control_plane_identity_authority=_android_identity(),
        history_store=history or SimpleNamespace(
            get_claw_run=returns({}), record_local_task_correlation=returns(None)))
    return _req(state=state)
def _android_base(monkeypatch, *, memory=None):
    monkeypatch.setattr(car, "_verified_owner_request",
                        returns((SimpleNamespace(session_id="sess"), None)))
    monkeypatch.setattr(car, "current_user_id", lambda request: USER)
    if memory is not None:
        monkeypatch.setattr(car, "_resolve_memory_workspace", memory)
def _android_mode_ok(monkeypatch):
    async def reader(*args, **kwargs):
        if args[1] == "consent":
            return {"device_id": "dev1", "account_ref": "acct1",
                    "workspace_ref": "ws_conn", "consent_id": "c1",
                    "withdrawn_at": None}
        return "ws_conn"
    monkeypatch.setattr(car, "mode_connector_read", reader)
async def test_android_workspace_lookup_failure_logs(monkeypatch, caplog):
    _android_base(monkeypatch, memory=broken)
    (_, response), _ = await _log(
        caplog, car, "workspace_lookup",
        lambda: car._resolve_android_scope(_req(), device_id="dev1"))
    assert _code(response) == (503, "android_read_workspace_unavailable")
async def test_android_consent_lookup_failure_logs(monkeypatch, caplog):
    _android_base(monkeypatch, memory=returns("ws1"))
    monkeypatch.setattr(car, "mode_connector_read", broken)
    (_, response), _ = await _log(
        caplog, car, "consent_lookup",
        lambda: car._resolve_android_scope(
            _android_scope_request(), device_id="dev1"))
    assert _code(response) == (403, "android_read_consent_required")
async def test_android_workspace_consent_failure_logs(monkeypatch, caplog):
    _android_base(monkeypatch, memory=returns("ws1"))
    async def reader(*args, **kwargs):
        if args[1] == "consent":
            return {"device_id": "dev1", "account_ref": "acct1",
                    "workspace_ref": "ws_conn", "consent_id": "c1",
                    "withdrawn_at": None}
        raise RuntimeError(BODY)
    monkeypatch.setattr(car, "mode_connector_read", reader)
    (_, response), _ = await _log(
        caplog, car, "workspace_consent",
        lambda: car._resolve_android_scope(
            _android_scope_request(), device_id="dev1"))
    assert _code(response) == (503, "android_read_unconfigured")
async def test_android_broker_device_failure_logs(monkeypatch, caplog):
    _android_base(monkeypatch, memory=returns("ws1"))
    _android_mode_ok(monkeypatch)
    source = _android_source(resolve_device_binding=broken)
    (_, response), _ = await _log(
        caplog, car, "broker_device",
        lambda: car._resolve_android_scope(
            _android_scope_request(source=source), device_id="dev1"))
    assert _code(response) == (503, "android_read_broker_unavailable")
async def test_android_execution_profile_failure_logs(monkeypatch, caplog):
    _android_base(monkeypatch, memory=returns("ws1"))
    _android_mode_ok(monkeypatch)
    source = _android_source(resolve_android_saf_profile=broken)
    (_, response), _ = await _log(
        caplog, car, "execution_profile",
        lambda: car._resolve_android_scope(
            _android_scope_request(source=source), device_id="dev1"))
    assert _code(response) == (503, "android_read_broker_unavailable")
def _android_wire():
    return {"device_id": "dev1", "root_ref": "root1",
            "path_relative": "a.txt", "run_id": "run1", "confirmed": True}
def _android_body_request(**state):
    return _req(
        headers={"content-type": "application/json"},
        body=json.dumps(_android_wire()).encode(),
        state=SimpleNamespace(**state))
def _android_run_scope(**overrides):
    scope = {
        "uid": USER, "workspace_id": "ws1", "session": object(),
        "account_ref": "acct1", "connector_workspace_ref": "ws_conn",
        "consent_id": "c1",
        "device": {"binding_ref": "bind1", "credential_generation": 1},
        "profile": {"folders": [{"root_ref": "root1", "display_name": "Root"}]},
        "source": _android_source(),
    }
    scope.update(overrides)
    return scope
async def test_android_request_body_failure_logs(caplog):
    request = _req(headers={"content-type": "application/json"})
    request.body = broken
    response, _ = await _log(
        caplog, car, "request_body",
        lambda: car.connector_android_read_request(request))
    assert _code(response) == (400, "android_read_invalid_body")
async def test_android_run_lookup_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(car, "_resolve_android_scope",
                        returns((_android_run_scope(), None)))
    history = SimpleNamespace(get_claw_run=broken,
                              record_local_task_correlation=returns(None))
    request = _android_body_request(history_store=history)
    response, _ = await _log(
        caplog, car, "run_lookup",
        lambda: car.connector_android_read_request(request))
    assert _code(response) == (503, "android_read_run_unavailable")
def _android_mint_patches(monkeypatch):
    monkeypatch.setattr(car, "AndroidOwnerTxtApprovalProof", lambda **kw: object())
    monkeypatch.setattr(car, "mint_android_txt_read_receipt", lambda **kw: {
        "enqueue": {"command_id": "cmd1", "request_fingerprint": "fp1"},
        "material": {"request_id": "req1"},
        "tool_request_ref": "tool1",
    })
    monkeypatch.setattr(car, "command_owner_scope",
                        returns(("acct1", "ws_conn", None)))
    monkeypatch.setattr(car, "final_link_denial", returns(None))
def _android_run_row():
    return {"run_id": "run1", "workspace_id": "ws1", "conversation_id": "conv1"}
async def test_android_command_enqueue_failure_logs(monkeypatch, caplog):
    source = _android_source(enqueue_txt_read_command=broken)
    monkeypatch.setattr(car, "_resolve_android_scope",
                        returns((_android_run_scope(source=source), None)))
    _android_mint_patches(monkeypatch)
    history = SimpleNamespace(get_claw_run=returns(_android_run_row()),
                              record_local_task_correlation=returns(None))
    request = _android_body_request(history_store=history)
    response, _ = await _log(
        caplog, car, "command_enqueue",
        lambda: car.connector_android_read_request(request))
    assert _code(response) == (503, "android_read_broker_unavailable")
async def test_android_correlation_failure_logs(monkeypatch, caplog):
    source = _android_source(enqueue_txt_read_command=returns({
        "command_id": "cmd1", "revision_ref": "rev1"}))
    monkeypatch.setattr(car, "_resolve_android_scope",
                        returns((_android_run_scope(source=source), None)))
    _android_mint_patches(monkeypatch)
    history = SimpleNamespace(get_claw_run=returns(_android_run_row()),
                              record_local_task_correlation=broken)
    request = _android_body_request(history_store=history)
    response, _ = await _log(
        caplog, car, "correlation_record",
        lambda: car.connector_android_read_request(request))
    assert _code(response) == (503, "android_read_correlation_unavailable")
async def test_connector_dependents_automation_scan_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cdr, "_canonical_identity", returns(("tenant1", "subj1")))
    request = _req(state=SimpleNamespace(
        claw_automation_store=SimpleNamespace(list_rules=broken_sync)))
    result, _ = await _log(caplog, cdr, "automation_scan",
                           lambda: cdr._automations(request))
    assert result == cdr._unavailable_kind()
async def test_connector_dependents_project_scan_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(cdr, "current_user_id", lambda request: USER)
    history = SimpleNamespace(list_projects_page=returns(([], None)))
    shadow = SimpleNamespace(load_projection=broken)
    request = _req(state=SimpleNamespace(
        history_store=history, identity_shadow_store=shadow,
        control_plane_identity_authority=object(),
        drive_case_folder_engine_client=object()))
    result, _ = await _log(caplog, cdr, "project_scan",
                           lambda: cdr._projects(request, "google-drive"))
    assert result == cdr._unavailable_kind()
async def test_connector_dependents_bounded_lookup_failure_logs(caplog):
    result, _ = await _log(caplog, cdr, "bounded_lookup",
                           lambda: cdr._bounded(broken()))
    assert result == cdr._unavailable_kind()
async def test_connector_ticket_connect_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ctkr, "expected_browser_origin", lambda settings: "https://chat.test")
    monkeypatch.setattr(ctkr, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ctkr, "_closed_body", returns({"connector_id": "gmail"}))
    request = _req(headers={"origin": "https://chat.test"}, state=SimpleNamespace(
        settings=SimpleNamespace(),
        history_store=SimpleNamespace(get_user=returns({"id": USER})),
        control_plane_identity_authority=object(),
        identity_shadow_store=SimpleNamespace(load_projection=broken)))
    response, _ = await _log(caplog, ctkr, "connect_ticket",
                             lambda: ctkr.google_connector_ticket(request))
    assert _code(response) == (503, "connector_ticket_unavailable")
async def test_b14_parameter_probe_failure_logs(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "padiem_ai_core.b14_execution",
                        SimpleNamespace(B14ChatRequest=broken_sync))
    result, _ = await _log(caplog, b14, "parameter_probe",
                           lambda: b14._native_model_parameter_contract_present())
    assert result is False
async def test_b14_record_ai_error_failure_logs(monkeypatch, caplog):
    client = object.__new__(b14.B14Client)
    client.ai_error_recorder = broken
    monkeypatch.setattr(b14, "classify_ai_error", lambda *args: "misc")
    fake = SimpleNamespace(code="x", upstream_status_code=500, diagnostic_class=None)
    result, _ = await _log(caplog, b14, "usage_record",
                           lambda: client._record_ai_error(fake))
    assert result is None
def _b14_client():
    settings = Settings(runtime_mode="b14", b14_base_url="https://b14.internal")
    return b14.B14Client(settings,
                         dispatch_wall_clock=lambda: datetime.now(timezone.utc))
async def test_b14_stream_close_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(b14, "B14StreamingClient", lambda *args, **kwargs: object())
    monkeypatch.setattr(b14, "StreamingExecutionRuntime",
                        lambda **kwargs: SimpleNamespace(
                            stream=lambda request: _CloseFailsStream()))
    monkeypatch.setattr(b14, "_observed_b14_transport",
                        lambda transport, refusal: transport)
    client = _b14_client()
    async def collect():
        return [event async for event in client._stream_core(object())]
    await _log(caplog, b14, "stream_close", collect)
async def test_b14_preview_stream_close_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(b14, "get_task_mode", lambda: SimpleNamespace(name="chat"))
    monkeypatch.setattr(b14, "_execution_request", lambda *a, **k: object())
    client = _b14_client()
    client._stream_core = lambda *a, **k: _CloseFailsStream()
    async def collect():
        return [event async for event in client.stream_text_preview(
            [], model="test-provider/model-a")]
    await _log(caplog, b14, "preview_stream_close", collect)
async def test_b14_auto_stream_close_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(b14, "get_task_mode", lambda: SimpleNamespace(name="chat"))
    monkeypatch.setattr(b14, "_execution_request", lambda *a, **k: object())
    monkeypatch.setattr(b14, "_request_product_tier", lambda profile: "free")
    monkeypatch.setattr(b14, "_resolve_b62_policy", lambda *a, **k: SimpleNamespace(
        messages=[], profile=SimpleNamespace(product_id="chat"),
        model_id="test-provider/model-a", model_selected=True))
    client = _b14_client()
    client._stream_core = lambda *a, **k: _CloseFailsStream()
    async def collect():
        return [event async for event in client.stream_text_auto([])]
    await _log(caplog, b14, "auto_stream_close", collect)
def _lp01_config():
    return SimpleNamespace(origin="https://engine.test", caller_id="caller1",
                           credential="credential1")
async def test_local_p01_engine_client_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(lp01, "LocalEngineHttpTransport", lambda *a, **k: object())
    monkeypatch.setattr(lp01, "PadiemAiEngineClient", broken_sync)
    result, _ = await _log(
        caplog, lp01, "engine_client_compose",
        lambda: lp01._engine_client(_lp01_config(), client=None, app_id="chat"))
    assert result == (None, lp01.P01_DIAG_COMPOSITION_UNAVAILABLE)
async def test_local_p01_lanes_compose_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(lp01, "local_p01_engine_config_from_env",
                        lambda env: (_lp01_config(), None))
    monkeypatch.setattr(lp01, "_engine_client", lambda *a, **k: (object(), None))
    monkeypatch.setattr(lp01, "compose_p01_lanes", broken_sync)
    result, _ = await _log(caplog, lp01, "p01_lanes_compose",
                           lambda: lp01.build_local_p01_lanes(object()))
    assert result == (None, None, lp01.P01_DIAG_COMPOSITION_UNAVAILABLE)
@pytest.mark.parametrize("builder, stage", [
    (lp01.build_local_calendar_read_activation_client,
     "calendar_read_activation_compose"),
    (lp01.build_local_calendar_read_state_client,
     "calendar_read_state_compose"),
    (lp01.build_local_connector_tool_client, "connector_tool_compose"),
])
async def test_local_p01_client_compose_failure_logs(monkeypatch, caplog,
                                                      builder, stage):
    monkeypatch.setattr(lp01, "local_p01_engine_config_from_env",
                        lambda env: (_lp01_config(), None))
    monkeypatch.setattr(lp01, "LocalEngineFetchBinding", broken_sync)
    result, _ = await _log(caplog, lp01, stage, lambda: builder(object()))
    assert result == (None, lp01.P01_DIAG_COMPOSITION_UNAVAILABLE)
REPO_ROOT = Path(__file__).resolve().parents[3]
PILOT_PRELUDE = """
import asyncio, json, logging, sys
from pathlib import Path
from types import SimpleNamespace
root = Path(r"%s")
for p in ("apps/padiem-chat", "apps/korean-ai-code-agent/src",
          "packages/padiem-ai-core", "packages/padiem-control-plane",
          "apps/padiem-ai-engine/clients/python"):
    sys.path.insert(0, str(root / p))
sys.path.insert(0, str(root / "apps" / "korean-ai-platform"))
BODY = "synthetic-private-failure-marker"
records = []
class Capture(logging.Handler):
    def emit(self, record):
        records.append(record.getMessage())
def trap(name):
    log = logging.getLogger(name)
    log.setLevel(logging.WARNING)
    log.addHandler(Capture())
async def broken(*args, **kwargs):
    raise RuntimeError(BODY)
def check():
    assert len(records) == 1, records
    entry = json.loads(records[0])
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "%s", "%s", "RuntimeError"), entry
    assert BODY not in records[0]
""" % (str(REPO_ROOT), "%s", "%s")
def _run_pilot(logger_name, event, stage, body):
    prelude = PILOT_PRELUDE % (event, stage)
    script = prelude + f"""
trap({logger_name!r})
async def main():
{textwrap.indent(textwrap.dedent(body).strip(), "    ")}
    check()
asyncio.run(main())
"""
    done = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
async def test_pilot_scan_read_body_failure_logs():
    _run_pilot("app.pilot.scan_read_routes", "scan_read_routes",
               "request_body", """
import app.pilot.scan_read_routes as mod
mod.scan_read_enabled = lambda: True
from app.pilot import gateway
gateway._read_json_body = broken
response = await mod.pilot_scan_read(SimpleNamespace())
assert response.status_code == 400
""")
async def test_pilot_scout_draft_failure_logs():
    _run_pilot("app.pilot.scout_draft_routes", "scout_draft_routes",
               "draft_call", """
import app.pilot.scout_draft_routes as mod
async def secret(name):
    return "synthetic-secret"
async def read_json(request):
    return {}
mod._secret = secret
mod._read_json = read_json
state = SimpleNamespace(scout_draft_service=SimpleNamespace(draft=broken))
request = SimpleNamespace(
    headers={"x-padiem-app-id": "lovetree", "x-padiem-app-key": "synthetic-secret"},
    app=SimpleNamespace(state=state))
response = await mod.scout_draft(request)
assert response.status_code == 503
""")
async def test_pilot_lovetree_progress_queue_failure_logs():
    _run_pilot("korean-ai-platform.pilot.lovetree-assistant",
               "lovetree_assistant_routes", "progress_queue", """
import app.pilot.lovetree_assistant_routes as mod
import asyncio
reporter = {}
mod.set_progress_reporter = lambda fn: reporter.setdefault("fn", fn)
mod.reset_progress_reporter = lambda token: None
class BrokenQueue:
    def put_nowait(self, item):
        raise RuntimeError(BODY)
    def empty(self):
        return True
    async def get(self):
        await asyncio.sleep(3600)
asyncio.Queue = BrokenQueue
async def assist(body):
    reporter["fn"]({"stage": "x"})
    return {"text": "ok", "status": "ok", "rank": 1, "elapsed_ms": 1,
            "proposals": [], "next_action": None}
service = SimpleNamespace(assist=assist)
chunks = [chunk async for chunk in mod._stream_answer(
    service, {"mode": "ask", "screen_context": []})]
assert chunks
""")
