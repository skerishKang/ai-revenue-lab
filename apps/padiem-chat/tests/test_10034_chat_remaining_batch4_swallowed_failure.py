"""#10034 chat remaining batch 4: 10 swallowed failures log kind and place only."""
from __future__ import annotations

import json
import logging
import re
from types import SimpleNamespace

from padiem_ai_core.pc_tool_limits import MEMBER_LIMITS

from app import external_token_revoke
from app import github_oauth_routes
from app import mcp_gateway_session
from app import mcp_pc_session_output
from app import meeting_trash_purge
from app import pairing_owner_connector_context
from app import persona_key_routes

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


def _json_records(caplog, logger_name):
    found = []
    for record in _records(caplog, logger_name):
        message = record.getMessage()
        if message.startswith("{"):
            found.append(json.loads(message))
    return found


async def _broken(*args, **kwargs):
    raise RuntimeError(BODY)


async def _quiet(*args, **kwargs):
    return None


# --- external_token_revoke.flush_pending --------------------------------------------

class _PendingDb:
    def __init__(self, *, fail_update):
        self.fail_update = fail_update
        self.queries = []

    def prepare(self, query):
        self.queries.append(query)
        if self.fail_update and query.startswith("UPDATE"):
            raise RuntimeError(BODY)
        return self

    def bind(self, *args):
        return self

    async def first(self):
        return {"user_id": "usr_1"}

    async def run(self):
        return {"meta": {"changes": 1}}


async def test_external_token_revoke_flush_pending_update_failure_logs(monkeypatch, caplog):
    db = _PendingDb(fail_update=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))

    async def attempt(request, user_id):
        return False, 0, "store_error"

    monkeypatch.setattr(external_token_revoke, "_attempt", attempt)
    with caplog.at_level(logging.WARNING, logger=external_token_revoke._LOG.name):
        result = await external_token_revoke.flush_pending(request, "usr_1")
    assert result is False
    entry = _only_entry(
        caplog, external_token_revoke._LOG.name,
        event="external_token_revoke", stage="flush_pending")
    assert entry["at"].endswith(":prepare")


async def test_external_token_revoke_flush_pending_update_success_is_silent(monkeypatch, caplog):
    db = _PendingDb(fail_update=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(account_data_db=db)))

    async def attempt(request, user_id):
        return False, 0, "store_error"

    monkeypatch.setattr(external_token_revoke, "_attempt", attempt)
    with caplog.at_level(logging.WARNING, logger=external_token_revoke._LOG.name):
        result = await external_token_revoke.flush_pending(request, "usr_1")
    assert result is False
    assert _records(caplog, external_token_revoke._LOG.name) == []


# --- github_oauth_routes._credentials and github_resume ------------------------------

async def test_github_credentials_failure_logs_unavailable(monkeypatch, caplog):
    store = SimpleNamespace(status=_broken)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def owner(request):
        return "usr_1"

    monkeypatch.setattr(github_oauth_routes, "_owner", owner)
    monkeypatch.setattr(github_oauth_routes, "_ports", lambda request: (store, object()))
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        result = await github_oauth_routes._credentials(request)
    uid, token, state, err = result
    assert (uid, token, state, err) == (
        "usr_1", None, None, "github_authority_unavailable")
    entry = _only_entry(
        caplog, github_oauth_routes._LOG.name,
        event="github_oauth_routes", stage="credentials")
    assert entry["at"].endswith(":_broken")


async def test_github_credentials_not_connected_is_silent(monkeypatch, caplog):
    store = SimpleNamespace(status=_quiet)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def owner(request):
        return "usr_1"

    monkeypatch.setattr(github_oauth_routes, "_owner", owner)
    monkeypatch.setattr(github_oauth_routes, "_ports", lambda request: (store, object()))
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        result = await github_oauth_routes._credentials(request)
    assert result == ("usr_1", None, None, None)
    assert _records(caplog, github_oauth_routes._LOG.name) == []


class _ResumeStore:
    def __init__(self, *, fail_disable):
        self.fail_disable = fail_disable
        self.enabled = []

    async def status(self, uid):
        return {"enabled": False}

    async def set_enabled(self, uid, value):
        self.enabled.append(value)
        if self.fail_disable and value is False:
            raise RuntimeError(BODY)


async def test_github_resume_rollback_failure_logs(monkeypatch, caplog):
    store = _ResumeStore(fail_disable=True)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def owner(request):
        return "usr_1"

    monkeypatch.setattr(github_oauth_routes, "_mutation_allowed", lambda request: True)
    monkeypatch.setattr(github_oauth_routes, "_owner", owner)
    monkeypatch.setattr(github_oauth_routes, "_ports", lambda request: (store, None))
    monkeypatch.setattr(github_oauth_routes, "_credentials", _broken)
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        response = await github_oauth_routes.github_resume(request)
    assert response.status_code == 503
    assert json.loads(response.body)["error"]["code"] == "github_resume_failed"
    assert store.enabled == [True, False]
    entry = _only_entry(
        caplog, github_oauth_routes._LOG.name,
        event="github_oauth_routes", stage="github_resume")
    assert entry["at"].endswith(":set_enabled")


async def test_github_resume_success_is_silent(monkeypatch, caplog):
    store = _ResumeStore(fail_disable=False)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    async def owner(request):
        return "usr_1"

    async def credentials(request):
        return "usr_1", "synthetic-access-value", {"login": "fixture"}, None

    monkeypatch.setattr(github_oauth_routes, "_mutation_allowed", lambda request: True)
    monkeypatch.setattr(github_oauth_routes, "_owner", owner)
    monkeypatch.setattr(github_oauth_routes, "_ports", lambda request: (store, None))
    monkeypatch.setattr(github_oauth_routes, "_credentials", credentials)
    with caplog.at_level(logging.WARNING, logger=github_oauth_routes._LOG.name):
        response = await github_oauth_routes.github_resume(request)
    assert response.status_code == 200
    assert json.loads(response.body)["state"] == "on"
    assert _records(caplog, github_oauth_routes._LOG.name) == []


# --- mcp_gateway_session.take_session_input -------------------------------------------

def _session_input_request(take):
    state = SimpleNamespace(
        settings=SimpleNamespace(mcp_pc_session_enabled=True),
        desktop_text_store=SimpleNamespace(take_desktop_text=take),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _session_input_frame():
    text = "ab"
    ref = "a" * 32
    marker = mcp_gateway_session.input_marker(text, ref, secret=False)
    command = mcp_gateway_session._encode_operation({"v": 1, "op": "input"})
    return json.dumps({"shell": "session", "command": command, "session_input": marker})


async def test_mcp_gateway_take_session_input_failure_logs_none(caplog):
    request = _session_input_request(_broken)
    with caplog.at_level(logging.WARNING, logger="app.mcp_gateway_session"):
        result = await mcp_gateway_session.take_session_input(
            request, _session_input_frame(), limits=MEMBER_LIMITS)
    assert result is None
    entry = _only_entry(
        caplog, "app.mcp_gateway_session",
        event="mcp_gateway_session", stage="take_session_input")
    assert entry["at"].endswith(":_broken")


async def test_mcp_gateway_take_session_input_success_is_silent(caplog):
    async def take(*, ref):
        return "ok"

    request = _session_input_request(take)
    with caplog.at_level(logging.WARNING, logger="app.mcp_gateway_session"):
        result = await mcp_gateway_session.take_session_input(
            request, _session_input_frame(), limits=MEMBER_LIMITS)
    assert result == "ok"
    assert _records(caplog, "app.mcp_gateway_session") == []


# --- mcp_pc_session_output.read_session_original --------------------------------------

def _session_output_request(reference):
    history = SimpleNamespace(reference_pc_original=reference)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))


_IDENTITY = {"user_id": "usr_1", "subject_id": "sub_1", "device_id": "device_1"}
_DISPATCH = {
    "run_id": "run_1", "command_id": "cmd_1", "revision_ref": "rev_1",
    "result_sha256": None,
}


async def test_mcp_pc_session_output_failure_logs_none(monkeypatch, caplog):
    monkeypatch.setattr(mcp_pc_session_output, "validate_conversation_id", lambda v: "conv_1")
    monkeypatch.setattr(mcp_pc_session_output, "result_message_id", lambda **k: "msg_1")
    request = _session_output_request(_broken)
    with caplog.at_level(logging.WARNING, logger=mcp_pc_session_output._LOG.name):
        result = await mcp_pc_session_output.read_session_original(
            request, identity=_IDENTITY, dispatch=_DISPATCH, conversation_id="conv_1")
    assert result is None
    entry = _only_entry(
        caplog, mcp_pc_session_output._LOG.name,
        event="mcp_pc_session_output", stage="read_session_original")
    assert entry["at"].endswith(":_broken")


async def test_mcp_pc_session_output_success_is_silent(monkeypatch, caplog):
    async def reference(**kwargs):
        return {"handle": "synthetic", "size": 2}

    async def pages(ref, *, fetch, sha256):
        yield "ok"

    monkeypatch.setattr(mcp_pc_session_output, "validate_conversation_id", lambda v: "conv_1")
    monkeypatch.setattr(mcp_pc_session_output, "result_message_id", lambda **k: "msg_1")
    monkeypatch.setattr(mcp_pc_session_output, "iter_verified_output", pages)
    request = _session_output_request(reference)
    with caplog.at_level(logging.WARNING, logger=mcp_pc_session_output._LOG.name):
        result = await mcp_pc_session_output.read_session_original(
            request, identity=_IDENTITY, dispatch=_DISPATCH, conversation_id="conv_1")
    assert result == "ok"
    assert _records(caplog, mcp_pc_session_output._LOG.name) == []


# --- meeting_trash_purge claim release ------------------------------------------------

class _ClaimBinding:
    def __init__(self, *, fail):
        self.fail = fail

    def prepare(self, query):
        if self.fail:
            raise RuntimeError(BODY)
        return self

    def bind(self, *args):
        return self

    async def run(self):
        return {"meta": {"changes": 1}}


async def test_meeting_trash_release_action_claim_failure_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=meeting_trash_purge._LOG.name):
        result = await meeting_trash_purge._release_action_claim(
            _ClaimBinding(fail=True), {"action_ref": "a", "user_id": "u", "workspace_id": "w"}, "t")
    assert result is None
    entry = _only_entry(
        caplog, meeting_trash_purge._LOG.name,
        event="meeting_trash_purge", stage="release_action_claim")
    assert entry["at"].endswith(":prepare")


async def test_meeting_trash_release_meeting_claim_failure_logs(caplog):
    with caplog.at_level(logging.WARNING, logger=meeting_trash_purge._LOG.name):
        result = await meeting_trash_purge._release_meeting_claim(
            _ClaimBinding(fail=True), {"meeting_ref": "m", "user_id": "u", "workspace_id": "w"}, "t")
    assert result is None
    entry = _only_entry(
        caplog, meeting_trash_purge._LOG.name,
        event="meeting_trash_purge", stage="release_meeting_claim")
    assert entry["at"].endswith(":prepare")


async def test_meeting_trash_release_claims_success_is_silent(caplog):
    binding = _ClaimBinding(fail=False)
    row = {"action_ref": "a", "meeting_ref": "m", "user_id": "u", "workspace_id": "w"}
    with caplog.at_level(logging.WARNING, logger=meeting_trash_purge._LOG.name):
        assert await meeting_trash_purge._release_action_claim(binding, row, "t") is None
        assert await meeting_trash_purge._release_meeting_claim(binding, row, "t") is None
    assert _records(caplog, meeting_trash_purge._LOG.name) == []


# --- pairing_owner_connector_context --------------------------------------------------

class _RefusingState:
    control_plane_identity_authority = None

    def __getattr__(self, name):
        return False

    def __setattr__(self, name, value):
        raise RuntimeError(BODY)


def test_pairing_owner_note_unavailable_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(pairing_owner_connector_context, "count_outcome", lambda app, outcome: None)
    app = SimpleNamespace(state=_RefusingState())
    with caplog.at_level(logging.WARNING, logger=pairing_owner_connector_context._LOG.name):
        result = pairing_owner_connector_context._note_unavailable(app)
    assert result is None
    entry = _only_entry(
        caplog, pairing_owner_connector_context._LOG.name,
        event="pairing_owner_connector_context", stage="note_unavailable")
    assert entry["at"].endswith(":__setattr__")


def test_pairing_owner_note_unavailable_success_is_silent(monkeypatch, caplog):
    monkeypatch.setattr(pairing_owner_connector_context, "count_outcome", lambda app, outcome: None)
    app = SimpleNamespace(state=SimpleNamespace(control_plane_identity_authority=None))
    with caplog.at_level(logging.WARNING, logger=pairing_owner_connector_context._LOG.name):
        result = pairing_owner_connector_context._note_unavailable(app)
    assert result is None
    assert _json_records(caplog, pairing_owner_connector_context._LOG.name) == []


async def test_pairing_drain_context_marks_failure_logs_zero(monkeypatch, caplog):
    queue_client = SimpleNamespace(call=_broken)
    with caplog.at_level(logging.WARNING, logger=pairing_owner_connector_context._LOG.name):
        result = await pairing_owner_connector_context.drain_context_marks(
            SimpleNamespace(), queue_client)
    assert result == 0
    entry = _only_entry(
        caplog, pairing_owner_connector_context._LOG.name,
        event="pairing_owner_connector_context", stage="drain_context_marks")
    assert entry["at"].endswith(":_broken")


async def test_pairing_drain_context_marks_success_is_silent(monkeypatch, caplog):
    seen = []

    async def call(name, *, limit):
        return ["owner-1"]

    monkeypatch.setattr(
        pairing_owner_connector_context, "schedule_pairing_owner_context",
        lambda app, owner: seen.append(owner) or True)
    queue_client = SimpleNamespace(call=call)
    with caplog.at_level(logging.WARNING, logger=pairing_owner_connector_context._LOG.name):
        result = await pairing_owner_connector_context.drain_context_marks(
            SimpleNamespace(), queue_client)
    assert result == 1
    assert seen == ["owner-1"]
    assert _records(caplog, pairing_owner_connector_context._LOG.name) == []


# --- persona_key_routes.persona_key_login touch ---------------------------------------

class _PersonaStore:
    def __init__(self, *, fail_touch):
        self.fail_touch = fail_touch
        self.touched = []

    async def find_live_by_key(self, key):
        return {
            "id": "pkey_1", "user_id": "usr_1", "display_name": "Fixture",
            "password_username": "fixture@example.test",
        }

    async def touch(self, key_id):
        self.touched.append(key_id)
        if self.fail_touch:
            raise RuntimeError(BODY)


def _persona_request(store):
    state = SimpleNamespace(
        persona_key_store=store, ops_audit_store=None,
        settings=SimpleNamespace(session_max_age_seconds=3600),
    )
    return SimpleNamespace(app=SimpleNamespace(state=state))


def _patch_persona_login(monkeypatch, store, caplog):
    async def body(request):
        return {"key": "synthetic-key-value"}

    async def not_admin(*args, **kwargs):
        return False

    async def shadow(request, **kwargs):
        return "sid_1"

    monkeypatch.setattr(persona_key_routes, "KEY_RE", re.compile(r".+"))
    monkeypatch.setattr(persona_key_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(persona_key_routes, "_json_body", body)
    monkeypatch.setattr(persona_key_routes, "account_is_admin", not_admin)
    monkeypatch.setattr(persona_key_routes, "_write_identity_shadow_after_login", shadow)
    monkeypatch.setattr(persona_key_routes, "create_session_token", lambda *a, **k: "synthetic-cookie-value")
    monkeypatch.setattr(persona_key_routes, "session_cookie_kwargs", lambda settings: {})
    return caplog.at_level(logging.WARNING, logger="app.persona_key_routes")


async def test_persona_key_login_touch_failure_logs_and_succeeds(monkeypatch, caplog):
    store = _PersonaStore(fail_touch=True)
    with _patch_persona_login(monkeypatch, store, caplog):
        response = await persona_key_routes.persona_key_login(_persona_request(store))
    assert response.status_code == 200
    assert store.touched == ["pkey_1"]
    entry = _only_entry(
        caplog, "app.persona_key_routes",
        event="persona_key_routes", stage="persona_key_login_touch")
    assert entry["at"].endswith(":touch")


async def test_persona_key_login_touch_success_is_silent(monkeypatch, caplog):
    store = _PersonaStore(fail_touch=False)
    with _patch_persona_login(monkeypatch, store, caplog):
        response = await persona_key_routes.persona_key_login(_persona_request(store))
    assert response.status_code == 200
    assert store.touched == ["pkey_1"]
    assert _records(caplog, "app.persona_key_routes") == []
