"""#10034 chat remaining batch 8: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import base64
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from starlette.responses import JSONResponse

from app import account_deletion
from app import bookai_account_deletion
from app import connector_disconnect_routes
from app import connector_ticket_routes
from app import credential_slots_routes
from app import document_convert_routes
from app import document_convert_trash_routes
from app import mcp_gateway_account_routes
from app import member_grade_access
from app import pc_command_ready
from app import pc_delegation_routes
from app import pc_running_page

BODY = "synthetic-private-failure-marker"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


def _quiet_value(value):
    async def call(*args, **kwargs):
        return value

    return call


# --- credential_slots_routes.credential_slots_status --------------------------------

_SLOT_ROW = {
    "slot": "PADIEM_B14_CREDENTIAL_01",
    "slot_number": 1,
    "provider_ids": ["b14"],
    "configured": True,
    "state": "configured",
    "state_detail": "",
    "file_modified_at": None,
    "file_modified_source": "none",
    "last_success_at": None,
    "recent_error_codes": [],
}
_SLOT_PAYLOAD = {
    "slots": [_SLOT_ROW],
    "ledger": {"state": "not_configured", "error_window_hours": 24},
    "registry": "loaded",
    "generated_at": "2026-12-19T00:00:00Z",
}


def _slots_request(fetch):
    source = SimpleNamespace(fetch=fetch)
    state = SimpleNamespace(b14_slot_status_source=source)
    return SimpleNamespace(app=SimpleNamespace(state=state), state=SimpleNamespace())


async def test_credential_slots_status_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        credential_slots_routes, "_central_admin", _quiet_value(None))
    with caplog.at_level(
            logging.WARNING, logger=credential_slots_routes._LOG.name):
        response = await credential_slots_routes.credential_slots_status(
            _slots_request(_broken))
    assert response.status_code == 502
    assert json.loads(response.body)["error"]["code"] == (
        "credential_slots_unavailable")
    entry = _only_entry(
        caplog, credential_slots_routes._LOG.name,
        event="credential_slots_routes", stage="credential_slots_status")
    assert entry["at"].endswith(":_broken")


async def test_credential_slots_status_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        credential_slots_routes, "_central_admin", _quiet_value(None))
    with caplog.at_level(
            logging.WARNING, logger=credential_slots_routes._LOG.name):
        response = await credential_slots_routes.credential_slots_status(
            _slots_request(_quiet_value(dict(_SLOT_PAYLOAD))))
    assert response.status_code == 200
    assert _records(caplog, credential_slots_routes._LOG.name) == []


# --- connector_ticket_routes.google_connector_ticket ---------------------------------

def _ticket_request(history_store, shadow_store=None, authority=None):
    state = SimpleNamespace(
        settings=SimpleNamespace(),
        history_store=history_store,
        control_plane_identity_authority=authority,
        identity_shadow_store=shadow_store,
    )
    headers = {
        "origin": "https://chat.example.com",
        "content-type": "application/json",
    }
    return SimpleNamespace(app=SimpleNamespace(state=state), headers=headers)


def _patch_ticket_entry(monkeypatch):
    monkeypatch.setattr(
        connector_ticket_routes, "expected_browser_origin",
        lambda settings: "https://chat.example.com")
    monkeypatch.setattr(
        connector_ticket_routes, "current_user_id", lambda request: "usr_1")


async def test_connector_ticket_profile_failure_logs(monkeypatch, caplog):
    _patch_ticket_entry(monkeypatch)
    request = _ticket_request(
        SimpleNamespace(get_user=_broken),
        shadow_store=SimpleNamespace(),
        authority=SimpleNamespace(),
    )
    with caplog.at_level(
            logging.WARNING, logger=connector_ticket_routes._LOG.name):
        response = await connector_ticket_routes.google_connector_ticket(request)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == (
        "connector_ticket_unavailable")
    entry = _only_entry(
        caplog, connector_ticket_routes._LOG.name,
        event="connector_ticket_routes",
        stage="google_connector_ticket_profile")
    assert entry["at"].endswith(":_broken")


async def test_connector_ticket_success_is_silent(monkeypatch, caplog):
    _patch_ticket_entry(monkeypatch)
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    receipt = connector_ticket_routes.PrivateGoogleConnectTicket(
        connect_ticket="synthetic-connect-ticket",
        connector_id="gmail",
        expires_at=now + timedelta(minutes=5),
    )
    monkeypatch.setattr(
        connector_ticket_routes, "read_bounded_request_body",
        _quiet_value(b'{"connector_id":"gmail"}'))
    history = SimpleNamespace(get_user=_quiet_value({"id": "usr_1"}))
    shadow = SimpleNamespace(
        load_projection=_quiet_value(SimpleNamespace(auth_session_id="sess_1")))
    authority = SimpleNamespace(
        issue_google_connect_ticket=_quiet_value(receipt))
    request = _ticket_request(history, shadow_store=shadow, authority=authority)
    with caplog.at_level(
            logging.WARNING, logger=connector_ticket_routes._LOG.name):
        response = await connector_ticket_routes.google_connector_ticket(request)
    assert response.status_code == 200
    assert json.loads(response.body)["ticket"]["connector_id"] == "gmail"
    assert _records(caplog, connector_ticket_routes._LOG.name) == []


# --- member_grade_access.selected_admin_denial ---------------------------------------

def _member_request(verify):
    store = SimpleNamespace(is_google_admin=verify)
    state = SimpleNamespace(
        settings=SimpleNamespace(runtime_mode="production"),
        b66_member_admin_store=store,
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


async def test_member_admin_denial_failure_logs(monkeypatch, caplog):
    with caplog.at_level(
            logging.WARNING, logger=member_grade_access._log.name):
        response = await member_grade_access.selected_admin_denial(
            _member_request(_broken), "usr_1")
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "admin_unavailable"
    entry = _only_entry(
        caplog, member_grade_access._log.name,
        event="member_grade_access", stage="selected_admin_denial")
    assert entry["at"].endswith(":_broken")


async def test_member_admin_confirmation_is_silent(monkeypatch, caplog):
    with caplog.at_level(
            logging.WARNING, logger=member_grade_access._log.name):
        response = await member_grade_access.selected_admin_denial(
            _member_request(_quiet_value(True)), "usr_1")
    assert response is None
    assert _records(caplog, member_grade_access._log.name) == []


# --- connector_disconnect_routes._disconnect -----------------------------------------

def _disconnect_request(google):
    state = SimpleNamespace(
        settings=SimpleNamespace(),
        control_plane_identity_authority=object(),
        google_oauth_workspace_truth=google,
    )
    return SimpleNamespace(
        app=SimpleNamespace(state=state),
        query_params={},
        headers={"origin": "https://chat.example.com"},
    )


def _patch_disconnect(monkeypatch, google):
    monkeypatch.setattr(
        connector_disconnect_routes, "expected_browser_origin",
        lambda settings: "https://chat.example.com")
    monkeypatch.setattr(
        connector_disconnect_routes, "resolve_calendar_session",
        _quiet_value(SimpleNamespace(resolved=True, session_id="sess_1", reason=None)))
    monkeypatch.setattr(
        connector_disconnect_routes, "current_user_id", lambda request: "usr_1")
    monkeypatch.setattr(
        connector_disconnect_routes, "mode_connector_read",
        _quiet_value("workspace_1"))
    monkeypatch.setattr(
        connector_disconnect_routes, "drop_cached_owner_scope_of",
        lambda request, uid: None)
    from app import chat_connector_tools
    monkeypatch.setattr(
        chat_connector_tools, "invalidate_connector_tool_grant_cache",
        lambda uid: None)
    return google


async def test_connector_disconnect_failure_logs(monkeypatch, caplog):
    google = _patch_disconnect(
        monkeypatch, SimpleNamespace(disconnect_drive=_broken))
    with caplog.at_level(
            logging.WARNING, logger=connector_disconnect_routes._LOG.name):
        response = await connector_disconnect_routes.disconnect_google_drive(
            _disconnect_request(google))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == (
        "connector_disconnect_unavailable")
    entry = _only_entry(
        caplog, connector_disconnect_routes._LOG.name,
        event="connector_disconnect_routes", stage="disconnect_connector")
    assert entry["at"].endswith(":_broken")


async def test_connector_disconnect_success_is_silent(monkeypatch, caplog):
    google = _patch_disconnect(
        monkeypatch, SimpleNamespace(disconnect_drive=_quiet_value(True)))
    with caplog.at_level(
            logging.WARNING, logger=connector_disconnect_routes._LOG.name):
        response = await connector_disconnect_routes.disconnect_google_drive(
            _disconnect_request(google))
    assert response.status_code == 200
    assert json.loads(response.body) == {"ok": True, "state": "off", "revoked": True}
    assert _records(caplog, connector_disconnect_routes._LOG.name) == []


# --- mcp_gateway_account_routes.mcp_tokens_get ---------------------------------------

def _mcp_request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        mcp_gateway_store=store)))


async def test_mcp_tokens_get_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        mcp_gateway_account_routes, "current_user_id", lambda request: "usr_1")
    store = SimpleNamespace(list_tokens=_broken)
    with caplog.at_level(
            logging.WARNING, logger=mcp_gateway_account_routes._LOG.name):
        response = await mcp_gateway_account_routes.mcp_tokens_get(
            _mcp_request(store))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "mcp_settings_unavailable"
    entry = _only_entry(
        caplog, mcp_gateway_account_routes._LOG.name,
        event="mcp_gateway_account_routes", stage="mcp_tokens_get")
    assert entry["at"].endswith(":_broken")


async def test_mcp_tokens_get_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        mcp_gateway_account_routes, "current_user_id", lambda request: "usr_1")
    store = SimpleNamespace(list_tokens=_quiet_value([{"id": "tok_1"}]))
    with caplog.at_level(
            logging.WARNING, logger=mcp_gateway_account_routes._LOG.name):
        response = await mcp_gateway_account_routes.mcp_tokens_get(
            _mcp_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["tokens"] == [{"id": "tok_1"}]
    assert _records(caplog, mcp_gateway_account_routes._LOG.name) == []


# --- document_convert_trash_routes.convert_job_delete --------------------------------

_DOC_JOB = SimpleNamespace(id="job_1", item_count=2)


def _patch_doc_resolve(monkeypatch, ledger):
    async def resolve_job(request):
        return "usr_1", ledger, None, _DOC_JOB, None

    monkeypatch.setattr(document_convert_routes, "_resolve_job", resolve_job)


def _doc_ledger(ready, move):
    return SimpleNamespace(
        trash=SimpleNamespace(ready=ready, move=move),
        get_job=_quiet_value(None),
    )


async def test_document_convert_job_delete_failure_logs(monkeypatch, caplog):
    ledger = _doc_ledger(_broken, _broken)
    _patch_doc_resolve(monkeypatch, ledger)
    with caplog.at_level(
            logging.WARNING, logger=document_convert_trash_routes._LOG.name):
        response = await document_convert_trash_routes.convert_job_delete(
            SimpleNamespace())
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "document_convert_unavailable"
    entry = _only_entry(
        caplog, document_convert_trash_routes._LOG.name,
        event="document_convert_trash_routes", stage="convert_job_delete")
    assert entry["at"].endswith(":_broken")


async def test_document_convert_job_delete_success_is_silent(monkeypatch, caplog):
    ledger = _doc_ledger(_quiet_value(True), _quiet_value(True))
    _patch_doc_resolve(monkeypatch, ledger)
    with caplog.at_level(
            logging.WARNING, logger=document_convert_trash_routes._LOG.name):
        response = await document_convert_trash_routes.convert_job_delete(
            SimpleNamespace())
    assert response.status_code == 200
    assert json.loads(response.body) == {"job_id": "job_1", "deleted_items": 2}
    assert _records(caplog, document_convert_trash_routes._LOG.name) == []


# --- bookai_account_deletion.handle --------------------------------------------------

_BOOKAI_NOW = 1_800_000_000


def _bookai_handler(monkeypatch, account_delete):
    app = SimpleNamespace(router=SimpleNamespace(routes=[]))
    bookai_account_deletion.install_bookai_account_deletion_route(
        app,
        env={"BOOKAI_COM2_SYNC_SECRET": "synthetic-bookai-secret"},
        clock=lambda: _BOOKAI_NOW,
    )
    monkeypatch.setattr(
        bookai_account_deletion, "signature_time_error",
        lambda *args, **kwargs: False)
    monkeypatch.setattr(
        bookai_account_deletion, "signature_matches",
        lambda *args, **kwargs: True)
    payload = {
        "confirm": True,
        "session_id": "fixture-live-session",
        "expires_at": _BOOKAI_NOW + 900,
        "request_id": str(uuid.uuid4()),
    }
    monkeypatch.setattr(
        bookai_account_deletion, "read_bounded_request_body",
        _quiet_value(json.dumps(payload).encode("utf-8")))
    monkeypatch.setattr(
        bookai_account_deletion, "_consume_service_id", _quiet_value(True))
    monkeypatch.setattr(account_deletion, "_account_delete", account_delete)
    headers = {
        "content-type": "application/json",
        "x-bookai-subject": "sub_synthetic_fixture",
        "x-bookai-timestamp": str(_BOOKAI_NOW),
        "x-bookai-signature": "0" * 64,
    }
    request = SimpleNamespace(
        url=SimpleNamespace(path=bookai_account_deletion.DELETE_PATH),
        scope={"query_string": b""},
        headers=headers,
        app=SimpleNamespace(state=SimpleNamespace(history_store=object())),
        method="POST",
    )
    return app.router.routes[0].endpoint, request


async def test_bookai_account_delete_failure_logs(monkeypatch, caplog):
    handler, request = _bookai_handler(monkeypatch, _broken)
    with caplog.at_level(
            logging.WARNING, logger=bookai_account_deletion._LOG.name):
        response = await handler(request)
    assert response.status_code == 503
    assert json.loads(response.body)["error"] == "account_delete_unavailable"
    entry = _only_entry(
        caplog, bookai_account_deletion._LOG.name,
        event="bookai_account_deletion", stage="handle_account_delete")
    assert entry["at"].endswith(":_broken")


async def test_bookai_account_delete_success_is_silent(monkeypatch, caplog):
    success = JSONResponse({"common_account_deleted": True}, status_code=200)
    handler, request = _bookai_handler(monkeypatch, _quiet_value(success))
    with caplog.at_level(
            logging.WARNING, logger=bookai_account_deletion._LOG.name):
        response = await handler(request)
    assert response is success
    assert _records(caplog, bookai_account_deletion._LOG.name) == []


# --- pc_delegation_routes.pc_delegation_get ------------------------------------------

def _delegation_request(store):
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        pc_delegation_store=store)))


async def test_pc_delegation_get_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        pc_delegation_routes, "current_user_id", lambda request: "usr_1")
    store = SimpleNamespace(load=_broken)
    with caplog.at_level(
            logging.WARNING, logger=pc_delegation_routes._LOG.name):
        response = await pc_delegation_routes.pc_delegation_get(
            _delegation_request(store))
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "pc_delegation_unavailable"
    entry = _only_entry(
        caplog, pc_delegation_routes._LOG.name,
        event="pc_delegation_routes", stage="pc_delegation_get")
    assert entry["at"].endswith(":_broken")


async def test_pc_delegation_get_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(
        pc_delegation_routes, "current_user_id", lambda request: "usr_1")
    store = SimpleNamespace(load=_quiet_value(
        {"version": 1, "available": False, "rules": []}))
    with caplog.at_level(
            logging.WARNING, logger=pc_delegation_routes._LOG.name):
        response = await pc_delegation_routes.pc_delegation_get(
            _delegation_request(store))
    assert response.status_code == 200
    assert json.loads(response.body)["ok"] is True
    assert _records(caplog, pc_delegation_routes._LOG.name) == []


# --- pc_running_page.read_reported_shell_page ----------------------------------------

async def test_pc_running_page_read_failure_logs(caplog):
    history = SimpleNamespace(read_helper_shell_page=_broken)
    with caplog.at_level(logging.WARNING, logger=pc_running_page._LOG.name):
        page = await pc_running_page.read_reported_shell_page(
            history, user_id="usr_1", job_id="job_1", offset=0, length=16)
    assert page is None
    entry = _only_entry(
        caplog, pc_running_page._LOG.name,
        event="pc_running_page", stage="read_reported_shell_page")
    assert entry["at"].endswith(":_broken")


async def test_pc_running_page_read_success_is_silent(caplog):
    raw = (b"PADIEM_DETACHED_PART:0:5:" + base64.b64encode(b"hello"))
    encoded = base64.b64encode(raw).decode("ascii")
    history = SimpleNamespace(read_helper_shell_page=_quiet_value(encoded))
    with caplog.at_level(logging.WARNING, logger=pc_running_page._LOG.name):
        page = await pc_running_page.read_reported_shell_page(
            history, user_id="usr_1", job_id="job_1", offset=0, length=16)
    assert page["output"] == "hello"
    assert _records(caplog, pc_running_page._LOG.name) == []


# --- pc_command_ready.load_command_ready ---------------------------------------------

_READY_NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
_READY_ROW = {
    "device_id": "node//one",
    "state": {
        "task_present": True,
        "install_dir_present": True,
        "pipe_open": True,
        "interactive_session": True,
        "helper_build": "9f2acb5916c0",
    },
    "received_at": (_READY_NOW - timedelta(seconds=5)).isoformat().replace(
        "+00:00", "Z"),
}


async def test_pc_command_ready_failure_logs(caplog):
    store = SimpleNamespace(load_helper_ready=_broken)
    with caplog.at_level(logging.WARNING, logger=pc_command_ready._LOG.name):
        result = await pc_command_ready.load_command_ready(
            store, device_id="node//one", now=_READY_NOW)
    assert result == pc_command_ready.unknown_command_ready()
    entry = _only_entry(
        caplog, pc_command_ready._LOG.name,
        event="pc_command_ready", stage="load_command_ready")
    assert entry["at"].endswith(":_broken")


async def test_pc_command_ready_success_is_silent(caplog):
    store = SimpleNamespace(load_helper_ready=_quiet_value(dict(_READY_ROW)))
    with caplog.at_level(logging.WARNING, logger=pc_command_ready._LOG.name):
        result = await pc_command_ready.load_command_ready(
            store, device_id="node//one", now=_READY_NOW)
    assert result["command_ready"] == pc_command_ready.READY
    assert _records(caplog, pc_command_ready._LOG.name) == []
