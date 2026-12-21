"""#10034 chat batch 28: swallowed failures in seventeen modules log kind and place."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from types import SimpleNamespace

from app import (
    account_deletion as ad, android_auth_routes as aa, auth_routes as ar,
    auth_validation_cache as avc, byok_routes as bk, central_model_route_routes as cm,
    chat_failed_turn as ft, chat_pc_command as pc, claw_automation_rule_edit_routes as ae,
    claw_device_directory_routes as dd, claw_pc_browser_routes as br,
    drive_case_folder_routes as dc, drive_case_pdf_routes as dp, github_oauth_routes as gh,
    mcp_gateway_account_routes as mc, mesh_device_drive_routes as md,
    project_routes as pj, saved_output_routes as so,
)
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, broken_sync, only_entry, request_stub, returns, returns_value,
)

DEVICE = "pc_" + "a" * 32
WORKSPACE = "owner:" + USER
CHAT_ID = "chat_" + "a" * 32
PROJECT = "proj_" + "a" * 32
OUTPUT = "out_" + "a" * 32
MEMBER_EMAIL = "member@example.test"
MEMBER_SUBJECT = "shared:sub_" + "a" * 16

def _code(response):
    payload = json.loads(response.body)
    error = payload.get("error")
    return response.status_code, (error.get("code") if isinstance(error, dict) else error)

async def _logged(caplog, module, stage, call, *, exception="RuntimeError", code=None, status=None):
    """Run ``call`` and require exactly one warning line naming this module and stage."""
    log = module._LOG.name
    event = module.__name__.rsplit(".", 1)[-1]
    with caplog.at_level(logging.WARNING, logger=log):
        result = await call
    only_entry(caplog, log, event=event, stage=stage, exception=exception)
    if code is not None:
        assert _code(result) == code
    if status is not None:
        assert result.status_code == status
    return result

async def _logged_value(caplog, module, stage, call):
    """Same for a plain synchronous helper that returns a value."""
    log = module._LOG.name
    event = module.__name__.rsplit(".", 1)[-1]
    with caplog.at_level(logging.WARNING, logger=log):
        result = call()
    only_entry(caplog, log, event=event, stage=stage)
    return result

# --- claw_device_directory_routes ---

async def _quiet_scope(request, **kwargs):
    return SimpleNamespace(ready=False, status="owner_unavailable")

async def _quiet_target(request, **kwargs):
    return SimpleNamespace(ready=False, status="target_unavailable", device_id=None)

async def _directory_reading(monkeypatch, **state):
    monkeypatch.setattr(dd, "resolve_pc_connector_scope", _quiet_scope)
    monkeypatch.setattr(dd, "resolve_pc_mesh_target", _quiet_target)
    return request_stub(state=SimpleNamespace(**state))

async def _read_directory(request):
    return await dd._read_device_directory(request, uid=USER, workspace_id=WORKSPACE)

async def test_device_directory_broker_list_failure_logs(caplog):
    source = dd.BrokerDeviceDirectorySource(SimpleNamespace(device_directory=broken))
    value = await _logged(caplog, dd, "device_directory_broker_list",
                          source.list_devices(owner_id=USER, workspace_id=WORKSPACE, now=datetime.now(timezone.utc)))
    assert value is None

async def test_device_directory_canonical_state_failure_logs(monkeypatch, caplog):
    row = {"binding": {"device_id": DEVICE, "binding_ref": "b1", "account_ref": USER, "workspace_ref": WORKSPACE}}
    payload = {"ok": True, "available": True, "owner_scoped": True, "device_count": 1, "devices": [row]}
    source = dd.BrokerDeviceDirectorySource(SimpleNamespace(device_directory=returns(payload)))
    monkeypatch.setattr(dd.CanonicalClawLocalAccessTruthSource, "_canonical_state", staticmethod(broken_sync))
    value = await _logged(caplog, dd, "device_directory_canonical_state",
                          source.list_devices(owner_id=USER, workspace_id=WORKSPACE, now=datetime.now(timezone.utc)))
    assert value is None

async def test_device_directory_set_usage_failure_logs(caplog):
    source = dd.BrokerDeviceDirectorySource(
        SimpleNamespace(device_directory=returns({}), set_owner_usage=broken_sync))
    value = await _logged(caplog, dd, "device_directory_set_usage",
                          source.set_usage(owner_id=USER, workspace_id=WORKSPACE, paused=True))
    assert value is None

async def test_build_broker_device_directory_source_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(dd, "binding_value", returns_value(object()))
    monkeypatch.setattr(dd, "BrokerDeviceDirectorySource", broken_sync)
    assert await _logged_value(caplog, dd, "device_directory_source_build",
                               lambda: dd.build_broker_device_directory_source(object())) is None

async def test_device_directory_broker_read_failure_logs(monkeypatch, caplog):
    request = await _directory_reading(monkeypatch,
                                       claw_device_directory_source=SimpleNamespace(configured=True, list_devices=broken))
    response = await _logged(caplog, dd, "device_directory_broker_read", _read_directory(request))
    assert json.loads(response.body)["reason"] == "device_directory_read_failed"

async def test_device_directory_link_rows_failure_logs(monkeypatch, caplog):
    request = await _directory_reading(monkeypatch,
                                       claw_device_directory_source=SimpleNamespace(configured=True, list_devices=returns([])),
                                       pc_device_pairing_store=SimpleNamespace(links_for_owner=broken_sync))
    response = await _logged(caplog, dd, "device_directory_link_rows", _read_directory(request))
    assert json.loads(response.body)["devices"] == []

async def test_device_directory_presence_receipt_failure_logs(monkeypatch, caplog):
    async def ready_target(request, **kwargs):
        return SimpleNamespace(ready=True, status="ready", device_id=DEVICE)

    request = await _directory_reading(monkeypatch,
                                       claw_device_directory_source=SimpleNamespace(configured=True, list_devices=returns([])),
                                       mesh_device_presence_store=SimpleNamespace(load=broken_sync))
    monkeypatch.setattr(dd, "resolve_pc_mesh_target", ready_target)
    response = await _logged(caplog, dd, "device_directory_presence_receipt", _read_directory(request))
    assert json.loads(response.body)["devices"][0]["deviceId"] == DEVICE

async def test_drive_snapshot_stale_failure_logs(caplog):
    log = dd._LOG.name
    with caplog.at_level(logging.WARNING, logger=log):
        assert dd._drive_snapshot_stale({"received_at": "not-a-time"}) is True
    only_entry(caplog, log, event="claw_device_directory_routes",
               stage="device_directory_drive_snapshot_stale", exception="ValueError")

class _BrokenBodyRequest:
    headers = {"content-type": "application/json", "origin": "https://app.example"}
    query_params = {}
    app = SimpleNamespace(state=SimpleNamespace(settings=None))

    async def body(self):
        raise RuntimeError(BODY)

async def test_pc_select_body_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(dd, "expected_browser_origin", lambda settings: "https://app.example")
    await _logged(caplog, dd, "device_directory_pc_select_body", dd.claw_pc_select(_BrokenBodyRequest()),
                  code=(400, "pc_selection_invalid"))

# --- auth_routes ---

def _auth_request(payload, store, *, settings=None):
    request = request_stub(headers={"content-type": "application/json"}, body=json.dumps(payload).encode("utf-8"),
                           state=SimpleNamespace(settings=settings or SimpleNamespace(), history_store=store))
    request.cookies = {}
    return request

def _password_route_patches(monkeypatch):
    monkeypatch.setattr(ar, "password_auth_ready", lambda request: True)
    monkeypatch.setattr(ar, "auth_ready", lambda request: True)

def _password_change_patches(monkeypatch):
    _password_route_patches(monkeypatch)
    monkeypatch.setattr(ar, "current_user_id", lambda request: USER)

async def test_google_callback_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ar, "google_auth_ready", lambda request: True)
    monkeypatch.setattr(ar, "verify_oauth_state", lambda *args: True)
    state = SimpleNamespace(google_oauth=SimpleNamespace(exchange_code=broken), history_store=object(),
                            settings=SimpleNamespace())
    request = request_stub(query_params={"code": "abc"}, state=state)
    request.cookies = {}
    await _logged(caplog, ar, "google_callback", ar.google_callback(request), status=503)

async def test_identifier_failure_window_failure_logs(caplog):
    request = request_stub(state=SimpleNamespace(auth_abuse_gate=SimpleNamespace(record_failure_window=broken)),
                           headers={"cf-connecting-ip": "198.51.100.7"})
    window = await _logged(caplog, ar, "identifier_failure_window",
                           ar._identifier_failure_window(request, MEMBER_EMAIL))
    assert window == ar.UNAVAILABLE_WINDOW

def _credential_row():
    return SimpleNamespace(username=MEMBER_EMAIL, password_hash="«FREEPI_SECRET:SECRET_177»", failed_attempts=0,
                           locked_until=None, user=SimpleNamespace(id=USER, email=MEMBER_EMAIL))

async def test_password_login_reset_failures_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(find_password_credential=returns(_credential_row()), reset_password_failures=broken)
    request = _auth_request({"identifier": MEMBER_EMAIL, "password": "«FREEPI_SECRET:SECRET_178»"}, store)
    _password_route_patches(monkeypatch)
    monkeypatch.setattr(ar, "_email_login_moved", lambda request: None)
    monkeypatch.setattr(ar, "verify_password_async", returns(True))
    await _logged(caplog, ar, "password_login_reset_failures", ar.password_login(request),
                  code=(503, "auth_storage_error"))

async def test_password_change_credential_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(find_password_credential_by_user_id=broken)
    request = _auth_request({"current_password": "«FREEPI_SECRET:SECRET_178»", "new_password": "«FREEPI_SECRET:SECRET_179»"}, store)
    _password_change_patches(monkeypatch)
    await _logged(caplog, ar, "password_change_credential", ar.password_change(request),
                  code=(503, "auth_storage_error"))

async def test_password_change_revocation_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(find_password_credential_by_user_id=returns(_credential_row()))
    request = _auth_request({"current_password": "«FREEPI_SECRET:SECRET_178»", "new_password": "«FREEPI_SECRET:SECRET_179»"},
                            store, settings=SimpleNamespace(local_verify_enabled=True))
    _password_change_patches(monkeypatch)
    monkeypatch.setattr(ar, "verify_password_async", returns(True))
    monkeypatch.setattr(ar, "validate_password", lambda value, **kw: value)
    monkeypatch.setattr(ar, "hash_password_async", returns("new-hash"))
    monkeypatch.setattr(avc, "record_auth_revocation", broken)
    await _logged(caplog, ar, "password_change_revocation", ar.password_change(request),
                  code=(503, "session_revocation_failed"))

def _reset_request_patches(monkeypatch, service):
    _password_route_patches(monkeypatch)
    monkeypatch.setattr(ar, "_password_reset_service", lambda request: service)
    monkeypatch.setattr(ar, "_password_reset_delivery", lambda request: object())

async def test_password_reset_request_credential_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(find_password_credential=broken)
    request = _auth_request({"email": MEMBER_EMAIL}, store)
    _reset_request_patches(monkeypatch, SimpleNamespace(ready=True, check_request_allowed=returns(None)))
    await _logged(caplog, ar, "password_reset_request_credential", ar.password_reset_request(request),
                  code=(503, "auth_storage_error"))

async def test_password_reset_confirm_credential_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(find_password_credential_by_user_id=broken)
    request = _auth_request({"token": "«FREEPI_SECRET:SECRET_180»", "new_password": "«FREEPI_SECRET:SECRET_179»"}, store)
    service = SimpleNamespace(ready=True, peek=returns(SimpleNamespace(user_id=USER)), require_open=lambda peeked: None)
    _reset_request_patches(monkeypatch, service)
    await _logged(caplog, ar, "password_reset_confirm_credential", ar.password_reset_confirm(request),
                  code=(503, "auth_storage_error"))

# --- byok_routes ---

async def test_byok_owner_failure_logs(monkeypatch, caplog):
    request = request_stub(state=SimpleNamespace(history_store=SimpleNamespace(get_user=broken)))
    monkeypatch.setattr(bk, "auth_ready", lambda request: True)
    monkeypatch.setattr(bk, "current_user_id", lambda request: USER)
    assert await _logged(caplog, bk, "owner", bk._owner(request)) is None

async def test_byok_key_scope_admin_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(bk, "platform_authority_for", lambda request: SimpleNamespace(is_global_model_admin=broken))
    assert await _logged(caplog, bk, "key_scope_admin", bk.is_key_scope_admin(request_stub(), USER)) is False

def _byok_provider_request(store):
    return request_stub(query_params={"provider": "deepseek"},
                        state=SimpleNamespace(custom_credential_store=store))

async def test_byok_custom_credential_status_failure_logs(monkeypatch, caplog):
    request = request_stub(state=SimpleNamespace(custom_credential_store=SimpleNamespace(
        status=broken, trashed_status=returns([]))))
    monkeypatch.setattr(bk, "_owner", returns(USER))
    await _logged(caplog, bk, "custom_credential_status", bk.custom_credential_status(request),
                  code=(503, "custom_credential_unavailable"))

async def test_byok_custom_provider_models_credential_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(bk, "_owner", returns(USER))
    monkeypatch.setattr(bk, "request_custom_client", returns(object()))
    await _logged(caplog, bk, "custom_provider_models_credential",
                  bk.custom_provider_models(_byok_provider_request(SimpleNamespace(credential=broken))),
                  code=(503, "custom_credential_unavailable"))

async def test_byok_custom_provider_models_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(bk, "_owner", returns(USER))
    monkeypatch.setattr(bk, "request_custom_client", returns(SimpleNamespace(list_models=broken)))
    store = SimpleNamespace(credential=returns(("key", "https://provider.example")))
    await _logged(caplog, bk, "custom_provider_models", bk.custom_provider_models(_byok_provider_request(store)),
                  code=(502, "custom_model_list_failed"))

async def test_byok_custom_credential_test_credential_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(bk, "_owner", returns(USER))
    monkeypatch.setattr(bk, "_enforce_probe_limit", returns(None))
    monkeypatch.setattr(bk, "request_custom_client", returns(object()))
    await _logged(caplog, bk, "custom_credential_test_credential",
                  bk.custom_credential_test(_byok_provider_request(SimpleNamespace(credential=broken))),
                  code=(503, "custom_credential_unavailable"))

async def test_byok_custom_credential_test_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(bk, "_owner", returns(USER))
    monkeypatch.setattr(bk, "_enforce_probe_limit", returns(None))
    monkeypatch.setattr(bk, "request_custom_client", returns(SimpleNamespace(test_connection=broken)))
    store = SimpleNamespace(credential=returns(("key", "https://provider.example")))
    await _logged(caplog, bk, "custom_credential_test", bk.custom_credential_test(_byok_provider_request(store)),
                  code=(502, "custom_connection_test_failed"))

# --- drive_case_folder_routes ---

def _folder_context(monkeypatch, **state):
    monkeypatch.setattr(dc, "auth_ready", lambda request: True)
    monkeypatch.setattr(dc, "current_user_id", lambda request: USER)
    return request_stub(path_params={"project_id": PROJECT}, state=SimpleNamespace(**state))

def _folder_route(monkeypatch, **client_methods):
    monkeypatch.setattr(dc, "_resolve_context", returns((USER, PROJECT, "ws", SimpleNamespace(**client_methods), None)))

async def test_drive_folder_context_project_failure_logs(monkeypatch, caplog):
    request = _folder_context(monkeypatch, history_store=SimpleNamespace(get_project=broken))
    values = await _logged(caplog, dc, "resolve_context_project", dc._resolve_context(request))
    assert values[4].status_code == 503

async def test_drive_folder_context_shadow_failure_logs(monkeypatch, caplog):
    request = _folder_context(monkeypatch,
                              history_store=SimpleNamespace(get_project=returns(SimpleNamespace(id=PROJECT))),
                              identity_shadow_store=SimpleNamespace(load_projection=broken))
    values = await _logged(caplog, dc, "resolve_context_shadow", dc._resolve_context(request))
    assert values[4].status_code == 503

async def test_drive_folder_context_workspace_failure_logs(monkeypatch, caplog):
    request = _folder_context(
        monkeypatch,
        history_store=SimpleNamespace(get_project=returns(SimpleNamespace(id=PROJECT))),
        identity_shadow_store=SimpleNamespace(load_projection=returns(SimpleNamespace(auth_session_id="sess"))),
        control_plane_identity_authority=object())
    monkeypatch.setattr(dc, "mode_connector_read", broken)
    values = await _logged(caplog, dc, "resolve_context_workspace", dc._resolve_context(request))
    assert values[4].status_code == 503

async def test_drive_folders_collection_failure_logs(monkeypatch, caplog):
    _folder_route(monkeypatch, folders=broken)
    await _logged(caplog, dc, "drive_folders_collection", dc.drive_folders_collection(request_stub(query_params={})),
                  status=502)

async def test_drive_case_folder_put_failure_logs(monkeypatch, caplog):
    _folder_route(monkeypatch, select=broken)
    await _logged(caplog, dc, "drive_case_folder_put",
                  dc.drive_case_folder_put(request_stub(body=b'{"folder_id": "f1"}')), status=502)

async def test_drive_case_folder_delete_failure_logs(monkeypatch, caplog):
    _folder_route(monkeypatch, clear=broken)
    await _logged(caplog, dc, "drive_case_folder_delete", dc.drive_case_folder_delete(request_stub(body=b"")),
                  status=502)

# --- github_oauth_routes ---

def _github_request(**kwargs):
    cookies = dict(kwargs.pop("cookies", None) or {})
    request = request_stub(**kwargs)
    request.cookies = cookies
    return request

def _mutation_request():
    return request_stub(headers={"origin": "https://app.example"}, state=SimpleNamespace(settings=None))

def _github_origin_patch(monkeypatch):
    monkeypatch.setattr(gh, "expected_browser_origin", lambda settings: "https://app.example")
    monkeypatch.setattr(gh, "_owner", returns(USER))

async def test_github_start_failure_logs(monkeypatch, caplog):
    request = _github_request(cookies={gh.SESSION_COOKIE: "sess"})
    _github_origin_patch(monkeypatch)
    monkeypatch.setattr(gh, "_ports", lambda request: (SimpleNamespace(begin=broken), object()))
    monkeypatch.setattr(gh, "_callback", lambda request: "https://app.example/cb")
    await _logged(caplog, gh, "github_start", gh.github_start(request), code=(503, "github_state_unavailable"))

async def test_github_callback_failure_logs(monkeypatch, caplog):
    state = "s" * 24
    store = SimpleNamespace(consume=broken)
    request = _github_request(query_params={"state": state, "code": "code-1"},
                              cookies={gh.SESSION_COOKIE: "sess", gh.STATE_COOKIE: state})
    _github_origin_patch(monkeypatch)
    monkeypatch.setattr(gh, "_ports", lambda request: (store, object()))
    monkeypatch.setattr(gh, "_callback", lambda request: "https://app.example/cb")
    await _logged(caplog, gh, "github_callback", gh.github_callback(request),
                  code=(503, "github_oauth_exchange_failed"))

async def test_github_status_failure_logs(monkeypatch, caplog):
    _github_origin_patch(monkeypatch)
    monkeypatch.setattr(gh, "_ports", lambda request: (SimpleNamespace(status=broken), object()))
    await _logged(caplog, gh, "github_status", gh.github_status(request_stub()),
                  code=(503, "github_authority_unavailable"))

async def test_github_repositories_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(gh, "_credentials", returns((USER, "tok", {"installation_id": 7}, None)))
    monkeypatch.setattr(gh, "_ports", lambda request: (object(), SimpleNamespace(repositories=broken)))
    await _logged(caplog, gh, "github_repositories", gh.github_repositories(request_stub()),
                  code=(503, "github_repositories_unavailable"))

async def test_github_pause_failure_logs(monkeypatch, caplog):
    _github_origin_patch(monkeypatch)
    store = SimpleNamespace(status=returns({"enabled": True}), set_enabled=broken)
    monkeypatch.setattr(gh, "_ports", lambda request: (store, None))
    await _logged(caplog, gh, "github_pause", gh.github_pause(_mutation_request()),
                  code=(503, "github_pause_failed"))

async def test_github_disconnect_failure_logs(monkeypatch, caplog):
    _github_origin_patch(monkeypatch)
    monkeypatch.setattr(gh, "_ports", lambda request: (SimpleNamespace(disconnect=broken), object()))
    await _logged(caplog, gh, "github_disconnect", gh.github_disconnect(_mutation_request()),
                  code=(503, "github_disconnect_failed"))

# --- mcp_gateway_account_routes ---

def _mcp_request(monkeypatch, store, **kwargs):
    kwargs.setdefault("state", SimpleNamespace(mcp_gateway_store=store))
    request = request_stub(**kwargs)
    monkeypatch.setattr(mc, "current_user_id", lambda request: USER)
    monkeypatch.setattr(mc, "_mutation_origin", lambda request: None)
    return request

async def test_mcp_paired_device_retry_failure_logs(caplog):
    calls = []

    async def flaky(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(BODY)
        return True

    request = request_stub(state=SimpleNamespace(pc_device_pairing_store=SimpleNamespace(link_for=flaky)))
    paired = await _logged(caplog, mc, "paired_device_retry", mc._paired_device(request, USER, "pc_1"))
    assert paired is True and len(calls) == 2

async def test_mcp_tokens_post_failure_logs(monkeypatch, caplog):
    request = _mcp_request(monkeypatch, SimpleNamespace(issue_token=broken),
                           headers={"content-type": "application/json"},
                           body=b'{"name": "laptop", "device_id": "pc_1"}')
    monkeypatch.setattr(mc, "_paired_device", returns(True))
    await _logged(caplog, mc, "mcp_tokens_post", mc.mcp_tokens_post(request), status=503)

async def test_mcp_oauth_clients_get_failure_logs(monkeypatch, caplog):
    request = _mcp_request(monkeypatch, SimpleNamespace(list_oauth_clients=broken))
    await _logged(caplog, mc, "mcp_oauth_clients_get", mc.mcp_oauth_clients_get(request), status=503)

async def test_mcp_oauth_client_delete_failure_logs(monkeypatch, caplog):
    request = _mcp_request(monkeypatch, SimpleNamespace(revoke_oauth_client=broken),
                           path_params={"client_id": "mcpc_" + "a" * 32})
    await _logged(caplog, mc, "mcp_oauth_client_delete", mc.mcp_oauth_client_delete(request), status=503)

async def test_mcp_approvals_get_failure_logs(monkeypatch, caplog):
    request = _mcp_request(monkeypatch, SimpleNamespace(list_approvals=broken))
    await _logged(caplog, mc, "mcp_approvals_get", mc.mcp_approvals_get(request), status=503)

async def test_mcp_approval_post_failure_logs(monkeypatch, caplog):
    request = _mcp_request(monkeypatch, SimpleNamespace(get_approval=broken),
                           headers={"content-type": "application/json"},
                           body=b'{"decision": "approve", "request_digest": "digest"}',
                           path_params={"approval_id": "approval_1"})
    await _logged(caplog, mc, "mcp_approval_post", mc.mcp_approval_post(request), status=503)

# --- android_auth_routes ---

def _android_settings():
    return SimpleNamespace(session_secret="«FREEPI_SECRET:SECRET_181»", cookie_secure=False)

def _android_patches(monkeypatch, store):
    monkeypatch.setattr(aa, "_settings", lambda request: _android_settings())
    monkeypatch.setattr(aa, "_store", lambda request: store)

def _confirm_request():
    return request_stub(headers={"content-type": "application/x-www-form-urlencoded"},
                        body=b"state=state-token&user_code=ABCD2345")

def _confirm_record():
    return SimpleNamespace(status=aa.HANDOFF_STATUS_AWAITING_CONFIRMATION,
                           is_expired=lambda now_iso: False, attempts=0)

def _confirm_patches(monkeypatch, store):
    _android_patches(monkeypatch, store)
    monkeypatch.setattr(aa, "verify_android_handoff_state", lambda settings, token: "«FREEPI_SECRET:SECRET_182»")
    monkeypatch.setattr(aa, "_confirm_browser_matches", lambda request, settings, handoff_id: True)
    monkeypatch.setattr(aa, "_hash_user_code", lambda settings, handoff_id, user_code: "code-hash")

async def test_android_handoff_claim_failure_logs(monkeypatch, caplog):
    record = SimpleNamespace(handoff_id="handoff_1", status=aa.HANDOFF_STATUS_READY,
                             is_expired=lambda now_iso: False)
    _android_patches(monkeypatch, SimpleNamespace(claim=broken))
    monkeypatch.setattr(aa, "_authorized_record", returns((record, None)))
    request = request_stub(headers={aa.ANDROID_HANDOFF_SECRET_HEADER: "s" * 32})
    await _logged(caplog, aa, "android_handoff_claim", aa.android_handoff_claim(request),
                  code=(503, "android_handoff_unavailable"))

async def test_android_handoff_callback_store_get_failure_logs(monkeypatch, caplog):
    _android_patches(monkeypatch, SimpleNamespace(get=broken))
    monkeypatch.setattr(aa, "verify_android_handoff_state", lambda settings, token: "«FREEPI_SECRET:SECRET_182»")
    record, page = await _logged(caplog, aa, "handoff_callback_store_get",
                                 aa.load_android_handoff_for_callback(request_stub(), "state-token"))
    assert record is None and page is not None

async def test_android_handoff_confirm_store_get_failure_logs(monkeypatch, caplog):
    _confirm_patches(monkeypatch, SimpleNamespace(get=broken))
    await _logged(caplog, aa, "handoff_confirm_store_get", aa.android_handoff_confirm(_confirm_request()),
                  status=503)

async def test_android_handoff_confirm_store_confirm_failure_logs(monkeypatch, caplog):
    _confirm_patches(monkeypatch, SimpleNamespace(get=returns(_confirm_record()), confirm=broken))
    await _logged(caplog, aa, "handoff_confirm_store_confirm", aa.android_handoff_confirm(_confirm_request()),
                  status=503)

async def test_android_handoff_confirm_failed_attempt_failure_logs(monkeypatch, caplog):
    _confirm_patches(monkeypatch, SimpleNamespace(get=returns(_confirm_record()), confirm=returns(False),
                                                  record_failed_attempt=broken))
    await _logged(caplog, aa, "handoff_confirm_failed_attempt", aa.android_handoff_confirm(_confirm_request()),
                  status=503)

# --- chat_pc_command ---

def _stage_kwargs(store, **overrides):
    values = dict(uid=USER, user_text="run it", command="echo hi", pc_context={"workspace_id": "ws-1"},
                  conversation_id=None, store=store)
    values.update(overrides)
    return values

def _dispatch_request():
    return request_stub(state=SimpleNamespace(settings=SimpleNamespace(auth_mode="off")))

def _failed_dispatch(monkeypatch):
    from app import oracle_mesh_read_return_routes

    monkeypatch.setattr(oracle_mesh_read_return_routes, "dispatch_oracle_mesh_command_intent",
                        returns(SimpleNamespace(status_code=502, body=b"")))

async def test_stage_pc_command_begin_failure_logs(caplog):
    store = SimpleNamespace(begin_chat_stream_turn=broken)
    await _logged(caplog, pc, "stage_confirmation_begin",
                  pc.stage_pc_command_confirmation(request_stub(), **_stage_kwargs(store)),
                  code=(503, "chat_pc_store_unavailable"))

async def test_stage_pc_command_record_run_failure_logs(caplog):
    store = SimpleNamespace(begin_chat_stream_turn=returns("chat_1"), record_claw_run=broken)
    await _logged(caplog, pc, "stage_confirmation_record_run",
                  pc.stage_pc_command_confirmation(request_stub(), **_stage_kwargs(store)),
                  code=(503, "chat_pc_store_unavailable"))

async def test_dispatch_pc_command_begin_failure_logs(caplog):
    store = SimpleNamespace(begin_chat_stream_turn=broken)
    await _logged(caplog, pc, "dispatch_begin",
                  pc.dispatch_chat_pc_command(_dispatch_request(), raw={}, **_stage_kwargs(store)),
                  code=(503, "chat_pc_store_unavailable"))

async def test_dispatch_pc_command_record_run_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(begin_chat_stream_turn=returns("chat_1"), record_claw_run=broken)
    _failed_dispatch(monkeypatch)
    response = await _logged(caplog, pc, "dispatch_record_run",
                             pc.dispatch_chat_pc_command(_dispatch_request(), raw={}, **_stage_kwargs(store)))
    assert _code(response) == (502, "chat_pc_command_dispatch_failed")

async def test_dispatch_pc_command_settle_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(begin_chat_stream_turn=returns("chat_1"), update_claw_run_status=broken)
    _failed_dispatch(monkeypatch)
    await _logged(caplog, pc, "dispatch_settle_failed",
                  pc.dispatch_chat_pc_command(_dispatch_request(), raw={}, **_stage_kwargs(store)),
                  code=(502, "chat_pc_command_dispatch_failed"))

# --- claw_pc_browser_routes ---

CLAIM = {"ops": ["browser_screenshot"]}

def _browser_store(**methods):
    base = dict(get_claw_run=returns({"run_id": "run-1", "conversation_id": CHAT_ID}),
                get_pc_run_scope=returns(dict(CLAIM)), pin_pc_run_scope=returns(None))
    base.update(methods)
    return SimpleNamespace(**base)

def _browser_call_setup(monkeypatch, payload, store):
    raw = json.dumps(payload).encode("utf-8")
    mesh = br.mesh
    monkeypatch.setattr(mesh, "_verify_engine_proof", returns((raw, None)))
    monkeypatch.setattr(br, "_claim", lambda request, raw, *, product: (CLAIM, None))
    monkeypatch.setattr(mesh, "_engine_pc_files_owner",
                        returns((USER, SimpleNamespace(session_id="sess"), None)))
    return request_stub(state=SimpleNamespace(history_store=store))

async def test_browser_device_resolve_failure_logs(monkeypatch, caplog):
    mesh = br.mesh
    monkeypatch.setattr(mesh, "_channel_source",
                        lambda request: SimpleNamespace(execution_mode=mesh.EXECUTION_MODE_MESH))
    monkeypatch.setattr(br, "mode_connector_read", broken)
    request = request_stub(state=SimpleNamespace(control_plane_identity_authority=object()))
    device, error = await _logged(caplog, br, "device_resolve",
                                  br._device(request, SimpleNamespace(session_id="sess"), None, owner_ref=USER))
    assert device is None and error.status_code == 503

async def test_browser_call_dispatch_load_failure_logs(monkeypatch, caplog):
    payload = {"subject_id": "sub_1", "run_id": "run-1", "mode": "command_status", "dispatch_id": "dsp_1"}
    request = _browser_call_setup(monkeypatch, payload,
                                  _browser_store(get_oracle_mesh_dispatch_for_owner=broken))
    await _logged(caplog, br, "browser_call_dispatch_load", br._browser_call(request, product="chat"),
                  code=(503, "oracle_mesh_dispatch_unavailable"))

async def test_browser_call_receipt_failure_logs(monkeypatch, caplog):
    payload = {"subject_id": "sub_1", "run_id": "run-1", "mode": "result", "dispatch_id": "dsp_1"}
    dispatch = {"kind": "command", "tool_request_ref": "pc_browser:browser_screenshot:ref1",
                "run_id": "run-1", "state": "done", "termination": "exited", "exit_code": 0,
                "dispatch_id": "dsp_1", "result_sha256": "hash", "command_id": "cmd_1",
                "revision_ref": "rev_1"}
    request = _browser_call_setup(monkeypatch, payload,
                                  _browser_store(get_oracle_mesh_dispatch_for_owner=returns(dispatch)))
    monkeypatch.setattr(br, "public_browser_receipt", broken)
    await _logged(caplog, br, "browser_call_receipt", br._browser_call(request, product="chat"),
                  code=(503, "browser_result_unavailable"))

async def test_browser_call_run_running_failure_logs(monkeypatch, caplog):
    payload = {"subject_id": "sub_1", "run_id": "run-1", "mode": "dispatch", "device_id": DEVICE,
               "op": "browser_screenshot", "arguments": {}, "page_url": "https://example.test/page",
               "tool_call_ref": "ref1"}
    request = _browser_call_setup(monkeypatch, payload, _browser_store(update_claw_run_status=broken))
    mesh = br.mesh
    monkeypatch.setattr(br, "_device", returns((DEVICE, None)))
    monkeypatch.setattr(mesh, "_resolve_memory_workspace", returns("ws-1"))
    monkeypatch.setattr(mesh, "dispatch_oracle_mesh_command_intent", returns(SimpleNamespace(status_code=200)))
    await _logged(caplog, br, "browser_call_run_running", br._browser_call(request, product="chat"),
                  status=200)

async def test_browser_capture_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(br.mesh, "current_user_id", lambda request: USER)
    monkeypatch.setattr(br, "read_browser_capture", broken)
    request = request_stub(path_params={"dispatch_id": "dsp_1"},
                           state=SimpleNamespace(history_store=object()))
    await _logged(caplog, br, "browser_capture", br.browser_capture(request),
                  code=(404, "browser_capture_unavailable"))

# --- central_model_route_routes ---

def _route_patches(monkeypatch, **extra):
    values = dict(_authorized=returns(None),
                  _grant=lambda request, now: SimpleNamespace(subject_id="admin_1", authorize=lambda *args: None))
    values.update(extra)
    for name, value in values.items():
        monkeypatch.setattr(cm, name, value)

async def test_central_model_routes_get_failure_logs(monkeypatch, caplog):
    _route_patches(monkeypatch, _store=lambda request: SimpleNamespace(snapshot=broken))
    await _logged(caplog, cm, "central_model_routes_get", cm.central_model_routes_get(request_stub()),
                  code=(503, "central_model_route_store_unavailable"))

async def test_central_model_route_preview_failure_logs(monkeypatch, caplog):
    _route_patches(monkeypatch, _body=returns({"action": "reset", "product": "chat", "tier": "FREE"}),
                   _catalog_models=broken)
    await _logged(caplog, cm, "central_model_route_preview", cm.central_model_route_preview(request_stub()),
                  code=(503, "central_model_route_store_unavailable"))

async def test_central_model_route_rollback_preview_failure_logs(monkeypatch, caplog):
    _route_patches(monkeypatch, _body=returns({"target_revision": 0}),
                   _store=lambda request: SimpleNamespace(snapshot=broken))
    await _logged(caplog, cm, "central_model_route_rollback_preview",
                  cm.central_model_route_rollback_preview(request_stub()),
                  code=(503, "central_model_route_store_unavailable"))

async def test_central_model_route_apply_failure_logs(monkeypatch, caplog):
    _route_patches(monkeypatch, _body=returns({"confirmation_receipt": "receipt"}), _unpack=broken_sync)
    request = request_stub(state=SimpleNamespace(central_model_policy_write_key=b"k" * 32))
    await _logged(caplog, cm, "central_model_route_apply", cm.central_model_route_apply(request),
                  code=(503, "central_model_route_store_unavailable"))

# --- chat_failed_turn ---

async def test_refresh_last_partial_failure_logs(caplog):
    store = SimpleNamespace(_first=broken)
    await _logged(caplog, ft, "refresh_last_partial", ft._refresh_last_partial(store, CHAT_ID, "part"))

async def test_mark_last_assistant_status_failure_logs(caplog):
    store = SimpleNamespace(_first=broken)
    await _logged(caplog, ft, "mark_last_assistant_status",
                  ft._mark_last_assistant_status(store, CHAT_ID, "failed"))

async def test_replace_failed_last_bounded_text_failure_logs(caplog):
    store = SimpleNamespace(_first=returns({"project_id": None}), _history_message_limit=returns(100))
    replaced = await _logged(caplog, ft, "replace_failed_last_bounded_text",
                             ft._replace_failed_last(store, USER, CHAT_ID, "question", "   "),
                             exception="HistoryError")
    assert replaced is False

# --- claw_automation_rule_edit_routes ---

class _FakeRule:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)

def _existing_rule():
    return _FakeRule(rule_id="rule_1", workspace_id="tenant_" + "a" * 32, target_source="pc",
                     output_type="summary", enabled=True, notification_channels=(), owner_ref="usr_owner",
                     execution_intent=object(), canonical_subject_id="sub_1")

def _edit_patches(monkeypatch, store):
    fields = {"name": "rule name", "schedule_kind": "interval",
              "schedule_expression": "every:1h", "schedule_timezone": "UTC"}
    for name, value in dict(
            ClawAutomationRule=_FakeRule,
            resolve_automation_owner_mutation_context=returns((SimpleNamespace(tenant_id="tenant_1"), None)),
            read_edit_fields=returns((fields, None)), _automation_store=lambda request: store,
            _is_mutable=lambda rule: True, _is_execution_ready=lambda rule: True,
            ClawScheduleExpression=lambda **kwargs: SimpleNamespace(**kwargs)).items():
        monkeypatch.setattr(ae, name, value)
    return request_stub(path_params={"rule_id": "rule_1"})

async def test_rule_edit_is_mutable_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(ae, "classify_rule_background_authority", broken_sync)
    assert await _logged_value(caplog, ae, "is_mutable", lambda: ae._is_mutable(object())) is False

async def test_rule_edit_existing_read_failure_logs(monkeypatch, caplog):
    request = _edit_patches(monkeypatch, SimpleNamespace(get_rule=broken))
    await _logged(caplog, ae, "rule_edit_existing_read", ae.claw_automation_rule_edit(request),
                  code=(503, "automation_rule_read_failed"))

async def test_rule_edit_save_failure_logs(monkeypatch, caplog):
    request = _edit_patches(monkeypatch, SimpleNamespace(get_rule=returns(_existing_rule()), update_rule=broken))
    await _logged(caplog, ae, "rule_edit_save", ae.claw_automation_rule_edit(request),
                  code=(503, "automation_rule_save_failed"))

async def test_rule_edit_persisted_read_failure_logs(monkeypatch, caplog):
    reads = iter([_existing_rule(), RuntimeError(BODY)])

    async def flaky_get(rule_id, tenant_id):
        value = next(reads)
        if isinstance(value, BaseException):
            raise value
        return value

    request = _edit_patches(monkeypatch,
                            SimpleNamespace(get_rule=flaky_get, update_rule=returns(None)))
    await _logged(caplog, ae, "rule_edit_persisted_read", ae.claw_automation_rule_edit(request),
                  code=(503, "automation_rule_read_failed"))

# --- drive_case_pdf_routes ---

def _pdf_route(monkeypatch, **client_methods):
    monkeypatch.setattr(dp, "_resolve_context",
                        returns((USER, PROJECT, "ws-1", SimpleNamespace(**client_methods), None)))

class _BrokenJsonRequest:
    query_params = {}
    path_params = {"file_id": "file_1"}

    async def json(self):
        raise RuntimeError(BODY)

async def test_drive_pdf_collection_failure_logs(monkeypatch, caplog):
    _pdf_route(monkeypatch, pdf_candidates=broken)
    await _logged(caplog, dp, "drive_case_pdfs_collection",
                  dp.drive_case_pdfs_collection(request_stub(query_params={})), status=502)

async def test_drive_pdf_detail_failure_logs(monkeypatch, caplog):
    _pdf_route(monkeypatch, read_pdf_bytes=broken)
    request = request_stub(query_params={}, path_params={"file_id": "file_1"})
    await _logged(caplog, dp, "drive_case_pdf_detail", dp.drive_case_pdf_detail(request), status=502)

async def test_drive_pdf_extraction_review_body_failure_logs(monkeypatch, caplog):
    _pdf_route(monkeypatch, review_pdf_extraction=broken)
    await _logged(caplog, dp, "drive_case_pdf_extraction_review_body",
                  dp.drive_case_pdf_extraction_review(_BrokenJsonRequest()), status=400)

async def test_drive_pdf_extraction_review_submit_failure_logs(monkeypatch, caplog):
    _pdf_route(monkeypatch, review_pdf_extraction=broken)
    monkeypatch.setattr(dp, "verified_pc_tool_limits", broken)
    request = request_stub(query_params={}, path_params={"file_id": "file_1"}, state=SimpleNamespace())
    request.json = returns({"extraction": {"pages": []}})
    await _logged(caplog, dp, "drive_case_pdf_extraction_review_submit",
                  dp.drive_case_pdf_extraction_review(request), status=502)

# --- mesh_device_drive_routes ---

def _mesh_channel(monkeypatch, body):
    monkeypatch.setattr(md, "_channel_source", lambda request: object())
    monkeypatch.setattr(md, "_channel_proof", lambda request, source: True)
    monkeypatch.setattr(md, "_read_body", returns(body))

async def test_mesh_drive_report_failure_logs(monkeypatch, caplog):
    _mesh_channel(monkeypatch, {"device_id": DEVICE, "drives": []})
    request = request_stub(state=SimpleNamespace(pc_device_pairing_store=SimpleNamespace(device_scope=broken),
                                                 mesh_device_drive_store=object()))
    await _logged(caplog, md, "mesh_device_drive_report", md.mesh_device_drive_report(request), status=503)

async def test_mesh_drive_targets_failure_logs(monkeypatch, caplog):
    _mesh_channel(monkeypatch, {})
    request = request_stub(state=SimpleNamespace(pc_device_pairing_store=SimpleNamespace(list_active_device_ids=broken),
                                                 mesh_device_drive_store=object()))
    await _logged(caplog, md, "mesh_device_drive_targets", md.mesh_device_drive_targets(request), status=503)

async def test_mesh_active_asks_failure_logs(caplog):
    store = SimpleNamespace(requested_drive_devices=broken)
    asked = await _logged(caplog, md, "active_asks",
                          md._active_asks(store, "requested_drive_devices", [DEVICE]))
    assert asked == []

async def test_mesh_wait_for_asks_failure_logs(caplog):
    store = SimpleNamespace(requested_drive_devices=broken)
    await _logged(caplog, md, "wait_for_asks", md._wait_for_asks(store, 2))

# --- account_deletion ---

def _delete_db(*, user_row=None, admin_error=False, batch=returns([])):
    class Stmt:
        def __init__(self, sql):
            self.sql = sql

        def bind(self, *args):
            return self

        async def first(self):
            if "platform_admin_roles" in self.sql:
                if admin_error:
                    raise RuntimeError(BODY)
                return None
            return user_row

    return SimpleNamespace(prepare=lambda sql: Stmt(sql), batch=batch)

def _rpc_db(*, user_row=None, batch=returns([])):
    class Stmt:
        def bind(self, *args):
            return self

        async def first(self):
            if user_row is None:
                raise RuntimeError(BODY)
            return user_row

    return SimpleNamespace(prepare=lambda sql: Stmt(), batch=batch)

def _impl_patches(monkeypatch, db, row=None):
    fields = dict(db=db, user_id=USER, email=MEMBER_EMAIL,
                  row=row if row is not None else {"provider_subject": MEMBER_SUBJECT})
    for name, value in dict(
            _account_delete_identity=returns((None, fields)), _account_link_subjects=returns([]),
            _shadow_canonical_subject=returns(None), _google_workspace_ref=returns(None),
            collect_cleanup_targets=returns([])).items():
        monkeypatch.setattr(ad, name, value)

async def _run_impl(request, *, delete_all_services=False, bookai_subject_id=None):
    return await ad._account_delete_impl(request, delete_all_services=delete_all_services,
                                         bookai_subject_id=bookai_subject_id, preparation={})

def _impl_request(**state):
    return request_stub(state=SimpleNamespace(**state))

async def test_account_delete_resolve_bookai_user_failure_logs(monkeypatch, caplog):
    from app import bookai_account_deletion

    monkeypatch.setattr(bookai_account_deletion, "resolve_bookai_user", broken)
    monkeypatch.setattr(ad, "current_user_id", lambda request: USER)
    request = _impl_request(account_data_db=_delete_db())
    response, fields = await _logged(caplog, ad, "account_delete_resolve_bookai_user",
                                     ad._account_delete_identity(request, bookai_subject_id="sub_1"))
    assert fields == {} and response.status_code == 503

async def test_account_delete_admin_role_lookup_failure_logs(monkeypatch, caplog):
    db = _delete_db(user_row={"email": MEMBER_EMAIL, "provider_subject": None}, admin_error=True)
    request = _impl_request(account_data_db=db)
    monkeypatch.setattr(ad, "auth_ready", lambda request: True)
    monkeypatch.setattr(ad, "current_user_id", lambda request: USER)
    monkeypatch.setattr(ad, "_json_body", returns({"confirm": MEMBER_EMAIL}))
    response, fields = await _logged(caplog, ad, "account_delete_admin_role_lookup",
                                     ad._account_delete_identity(request, bookai_subject_id=None))
    assert fields == {} and response.status_code == 503

async def test_account_delete_cleanup_targets_failure_logs(monkeypatch, caplog):
    _impl_patches(monkeypatch, _delete_db())
    monkeypatch.setattr(ad, "collect_cleanup_targets", broken)
    await _logged(caplog, ad, "account_delete_cleanup_targets", _run_impl(_impl_request()), status=503)

async def test_account_delete_active_links_failure_logs(monkeypatch, caplog):
    _impl_patches(monkeypatch, _delete_db())
    monkeypatch.setattr(ad, "_active_product_links", broken)
    await _logged(caplog, ad, "account_delete_active_links", _run_impl(_impl_request()), status=503)

async def test_account_delete_prepare_services_failure_logs(monkeypatch, caplog):
    from app import bookai_account_deletion

    _impl_patches(monkeypatch, _delete_db())
    monkeypatch.setattr(ad, "_active_product_links", returns([{"product_id": ad._BOOKAI_PRODUCT}]))
    monkeypatch.setattr(bookai_account_deletion, "validate_removal", broken)
    await _logged(caplog, ad, "account_delete_prepare_services",
                  _run_impl(_impl_request(), delete_all_services=True, bookai_subject_id="sub_1"), status=503)

async def test_account_delete_lovetree_failure_logs(monkeypatch, caplog):
    _impl_patches(monkeypatch, _delete_db())
    monkeypatch.setattr(ad, "_active_product_links",
                        returns([{"product_id": ad._LOVETREE_PRODUCT}, {"product_id": "b62"}]))
    monkeypatch.setattr(ad, "_signed_rpc_post", broken)
    settings = SimpleNamespace(lovetree_account_delete_url="https://lovetree.example/delete")
    await _logged(caplog, ad, "account_delete_lovetree",
                  _run_impl(_impl_request(settings=settings), delete_all_services=True), status=503)

async def test_account_delete_queue_cleanup_failure_logs(monkeypatch, caplog):
    _impl_patches(monkeypatch, _delete_db())
    monkeypatch.setattr(ad, "_active_product_links", returns([{"product_id": "b62"}]))
    monkeypatch.setattr(ad, "_revoke_canonical_session", returns(None))
    pairing = SimpleNamespace(delete_account_pc_data=broken)
    await _logged(caplog, ad, "account_delete_queue_cleanup",
                  _run_impl(_impl_request(queue_client=object(), pc_device_pairing_store=pairing)), status=503)

async def test_account_delete_batch_failure_logs(monkeypatch, caplog):
    _impl_patches(monkeypatch, _delete_db(batch=broken))
    monkeypatch.setattr(ad, "_active_product_links", returns([{"product_id": "b62"}]))
    monkeypatch.setattr(ad, "_revoke_canonical_session", returns(None))
    await _logged(caplog, ad, "account_delete_batch", _run_impl(_impl_request()), status=503)

def _rpc_patches(monkeypatch):
    from app import password_rpc

    verified = {"service_id": "svc_1", "at": 1, "payload": {"product_user_id": USER}}
    monkeypatch.setattr(password_rpc, "_verify_service_proof", lambda **kwargs: verified)
    monkeypatch.setattr(password_rpc, "_consume_service_id", returns(True))

def _rpc_request(db, **state):
    request = request_stub(body=b"", state=SimpleNamespace(
        settings=SimpleNamespace(password_rpc_secret="s" * 40), history_store=object(),
        account_data_db=db, **state))
    request.url = SimpleNamespace(path=ad._PASSWORD_RPC_DELETE_PATH)
    return request

async def test_account_delete_rpc_row_lookup_failure_logs(monkeypatch, caplog):
    _rpc_patches(monkeypatch)
    request = _rpc_request(_rpc_db(), queue_client=None)
    await _logged(caplog, ad, "account_delete_rpc_row_lookup", ad.chat_account_delete_rpc(request),
                  code=(503, "account_delete_unavailable"))

async def test_account_delete_rpc_queue_cleanup_failure_logs(monkeypatch, caplog):
    _rpc_patches(monkeypatch)
    pairing = SimpleNamespace(delete_account_pc_data=broken)
    request = _rpc_request(_rpc_db(user_row={"id": USER, "provider_subject": None}),
                           queue_client=object(), pc_device_pairing_store=pairing)
    await _logged(caplog, ad, "account_delete_rpc_queue_cleanup", ad.chat_account_delete_rpc(request),
                  code=(503, "account_delete_queue_unavailable"))

async def test_account_delete_rpc_batch_failure_logs(monkeypatch, caplog):
    _rpc_patches(monkeypatch)
    request = _rpc_request(_rpc_db(user_row={"id": USER, "provider_subject": None}, batch=broken))
    _impl_patches(monkeypatch, _rpc_db())
    await _logged(caplog, ad, "account_delete_rpc_batch", ad.chat_account_delete_rpc(request),
                  code=(503, "account_delete_failed"))

# --- project_routes ---

def _project_patches(monkeypatch, store, method="GET"):
    monkeypatch.setattr(pj, "auth_ready", lambda request: True)
    monkeypatch.setattr(pj, "current_user_id", lambda request: USER)
    return request_stub(method=method, path_params={"project_id": PROJECT},
                        state=SimpleNamespace(history_store=store))

async def test_project_detail_delete_failure_logs(monkeypatch, caplog):
    request = _project_patches(monkeypatch, SimpleNamespace(get_project=broken), method="DELETE")
    await _logged(caplog, pj, "project_trash", pj.project_detail(request), status=503)

async def test_project_detail_update_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(get_project=returns(SimpleNamespace(name="old", instructions="")),
                            update_project=broken)
    request = _project_patches(monkeypatch, store, method="PATCH")
    monkeypatch.setattr(pj, "_json_body", returns({"name": "new"}))
    await _logged(caplog, pj, "project_update", pj.project_detail(request), status=503)

async def test_project_restore_failure_logs(monkeypatch, caplog):
    record = SimpleNamespace(purging_at=None, deleted_at=None, name="P")
    store = SimpleNamespace(get_trashed_project=returns(record), restore_project=returns(True),
                            get_project=broken)
    request = _project_patches(monkeypatch, store)
    await _logged(caplog, pj, "project_restore", pj.project_restore(request), status=503)

async def test_project_permanent_delete_unmark_failure_logs(monkeypatch, caplog):
    record = SimpleNamespace(purging_at=None, deleted_at=None, name="P")
    store = SimpleNamespace(get_trashed_project=returns(record), mark_project_purging=returns(True),
                            purge_project=returns(False), unmark_project_purging=broken)
    request = _project_patches(monkeypatch, store, method="DELETE")
    monkeypatch.setattr(pj, "_json_body", returns({"name": "P"}))
    await _logged(caplog, pj, "project_purge_unmark", pj.project_permanent_delete(request), status=503)

# --- saved_output_routes ---

def _output_patches(monkeypatch, output_store, method="GET", path_params=None):
    monkeypatch.setattr(so, "auth_ready", lambda request: True)
    monkeypatch.setattr(so, "current_user_id", lambda request: USER)
    monkeypatch.setattr(so, "_stores", lambda request: (object(), output_store))
    return request_stub(method=method, path_params=path_params or {})

async def test_saved_output_collection_failure_logs(monkeypatch, caplog):
    request = _output_patches(monkeypatch, SimpleNamespace(create_output=broken), method="POST")
    monkeypatch.setattr(so, "_json_body", returns({"title": "Answer", "content": "Body",
                                                   "conversation_id": CHAT_ID, "project_id": None}))
    monkeypatch.setattr(so, "_verified_provenance", returns((CHAT_ID, None)))
    await _logged(caplog, so, "outputs_collection", so.outputs_collection(request), status=503)

async def test_saved_output_update_title_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(update_output_title=broken)
    request = _output_patches(monkeypatch, store, method="PATCH", path_params={"output_id": OUTPUT})
    monkeypatch.setattr(so, "_json_body", returns({"title": "New"}))
    await _logged(caplog, so, "output_update_title", so.output_detail(request), status=503)

async def test_saved_output_trash_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(trash_output=broken)
    request = _output_patches(monkeypatch, store, method="DELETE", path_params={"output_id": OUTPUT})
    await _logged(caplog, so, "output_trash", so.output_detail(request), status=503)

async def test_saved_output_trashed_get_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(get_trashed_output=broken)
    monkeypatch.setattr(so, "_stores", lambda request: (None, store))
    store_out, response = await _logged(caplog, so, "trashed_output_get",
                                        so._trashed_output(request_stub(), USER, OUTPUT))
    assert store_out is None and response.status_code == 503
