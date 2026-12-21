"""#10034 chat batch 31: swallowed failures keep their answer and log kind/place."""
from __future__ import annotations
import asyncio
import importlib.util
import inspect
import json
import logging
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from types import SimpleNamespace
import pytest
from app import (
    byok_audit as ba, claw_general_pc_desktop as cgpd,
    claw_local_task_result_composition as cltrc, history_reference as hr,
    history_store_conversations as hsc, history_store_core as hscore,
    history_store_runs as hsr, local_cron as lc, local_engine_transport as let,
    loop_stall_watchdog as lsw, mcp_gateway_dispatch as mgd, mcp_oauth as mo,
    orchestration_stream as os_, pairing_context_minute as pcm,
    request_telemetry as rt, site_feedback_store as sfs,
    tier_identity_client as tic, tus_chat_attachment as tca,
    tus_project_upload as tpu,
)
from _support.swallowed_failure_evidence import (
    BODY, USER, broken, broken_sync, only_entry, request_stub, returns,
    returns_value,
)
REPO_ROOT = Path(__file__).resolve().parents[3]
SHIM_PATH = REPO_ROOT / "apps" / "padiem-chat" / "app" / "httpx_compat.py"
def _logger_name(module):
    for name in ("_LOG", "_LOGGER", "log", "logger"):
        value = getattr(module, name, None)
        if isinstance(value, logging.Logger):
            return value.name
    for value in vars(module).values():
        if isinstance(value, logging.Logger):
            return value.name
    raise AssertionError(f"no logger on {module.__name__}")
async def _log_at(caplog, log, event, stage, call, *, exception="RuntimeError"):
    logger = logging.getLogger(log)
    attached = False
    with caplog.at_level(logging.WARNING, logger=log):
        if not logger.propagate:
            logger.addHandler(caplog.handler)
            attached = True
        try:
            result = call()
            if inspect.isawaitable(result):
                result = await result
        finally:
            if attached:
                logger.removeHandler(caplog.handler)
    only_entry(caplog, log, event=event, stage=stage, exception=exception)
    return result
async def _logged(caplog, module, stage, call, *, exception="RuntimeError"):
    event = module.__name__.rsplit(".", 1)[-1]
    return await _log_at( caplog, _logger_name(module), event, stage, call, exception=exception)
def _entries(caplog, log):
    entries = []
    for record in caplog.records:
        if record.name != log:
            continue
        message = record.getMessage()
        assert BODY not in message
        entries.append(json.loads(message))
    return entries
def _load_httpx_workers(fetch_impl):
    fake_js = types.ModuleType("js")
    fake_js.fetch = fetch_impl
    fake_js.URLSearchParams = SimpleNamespace(new=lambda: SimpleNamespace(append=lambda *a: None, __str__=lambda s: ""))
    fake_js.AbortSignal = SimpleNamespace(timeout=lambda ms: SimpleNamespace(aborted=False))
    previous = sys.modules.get("js")
    sys.modules["js"] = fake_js
    try:
        spec = importlib.util.spec_from_file_location(
            "_batch31_httpx_workers_shim", SHIM_PATH)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if previous is None:
            sys.modules.pop("js", None)
        else:
            sys.modules["js"] = previous
async def _noop_fetch(_url, _init):
    return SimpleNamespace(status=204, headers=SimpleNamespace(entries=lambda: None), body=None)
async def test_httpx_timeout_signal_check_failure_logs(caplog):
    mod = _load_httpx_workers(_noop_fetch)
    class _BrokenSignal:
        @property
        def aborted(self):
            raise RuntimeError(BODY)
    stream = mod._JsBodyStream(
        SimpleNamespace(), request=SimpleNamespace(), timeout_signal=_BrokenSignal())
    result = await _log_at( caplog, mod._LOG.name, "httpx_compat", "timeout_signal_check", stream._timed_out)
    assert result is False
async def test_httpx_stream_cancel_failure_logs(caplog):
    mod = _load_httpx_workers(_noop_fetch)
    class _Reader:
        async def cancel(self):
            raise RuntimeError(BODY)
    stream = mod._JsBodyStream(
        SimpleNamespace(), request=SimpleNamespace(), timeout_signal=None)
    stream._reader = _Reader()
    result = await _log_at( caplog, mod._LOG.name, "httpx_compat", "stream_cancel", stream.aclose)
    assert result is None
async def test_httpx_header_fallback_failure_logs(caplog):
    class _BrokenHeaders:
        def entries(self):
            raise RuntimeError(BODY)
        def __iter__(self):
            raise RuntimeError(BODY)
    async def fake_fetch(_url, _init):
        return SimpleNamespace(status=200, headers=_BrokenHeaders(), body=None)
    mod = _load_httpx_workers(fake_fetch)
    async def scenario():
        async with mod.AsyncClient(timeout=None) as client:
            async with client.stream("GET", "https://example.test/h") as response:
                return response.status_code
    status = await _log_at( caplog, mod._LOG.name, "httpx_compat", "header_fallback_read", scenario)
    assert status == 200
async def test_httpx_response_close_failure_logs(caplog):
    mod = _load_httpx_workers(_noop_fetch)
    async def closing_fails():
        raise RuntimeError(BODY)
    client = mod.AsyncClient(timeout=None)
    context = mod._StreamContext(client, "GET", "https://example.test/x", {})
    context._response = SimpleNamespace(
        _stream=SimpleNamespace(aclose=closing_fails))
    result = await _log_at( caplog, mod._LOG.name, "httpx_compat", "response_close", lambda: context.__aexit__(None, None, None))
    assert result is None
class _AuditDB:
    def __init__(self, failures):
        self.failures = failures
        self.sql = []
    def prepare(self, sql):
        db = self
        class _Statement:
            def bind(self, *args):
                return self
            async def run(self):
                db.sql.append(sql)
                if any(token in sql for token in db.failures):
                    raise RuntimeError(BODY)
                return None
        return _Statement()
async def test_byok_audit_trash_action_insert_failure_logs(caplog):
    db = _AuditDB(("trash_action",))
    log = _logger_name(ba)
    with caplog.at_level(logging.WARNING, logger=log):
        result = await ba.record_credential_event(
            db, user_id=USER, provider_id="provider", action="register",
            result="success")
    assert result is True
    only_entry(caplog, log, event="byok_audit", stage="insert_trash_action")
async def test_byok_audit_scope_tier_insert_failure_logs(caplog):
    db = _AuditDB(("trash_action", "scope,tier"))
    log = _logger_name(ba)
    with caplog.at_level(logging.WARNING, logger=log):
        result = await ba.record_credential_event(
            db, user_id=USER, provider_id="provider", action="delete",
            result="success")
    assert result is True
    stages = [entry["stage"] for entry in _entries(caplog, log)]
    assert stages == ["insert_trash_action", "insert_scope_tier"]
    assert all(entry["event"] == "byok_audit" for entry in _entries(caplog, log))
async def test_byok_audit_legacy_insert_failure_logs(caplog):
    db = _AuditDB(("trash_action", "scope,tier", "created_at"))
    log = _logger_name(ba)
    with caplog.at_level(logging.WARNING, logger=log):
        result = await ba.record_credential_event(
            db, user_id=USER, provider_id="provider", action="verify",
            result="failure")
    assert result is False
    stages = [entry["stage"] for entry in _entries(caplog, log)]
    assert stages == ["insert_trash_action", "insert_scope_tier", "insert_legacy"]
def _response_app(status):
    async def app(_scope, _receive, send):
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": b"", "more_body": False})
    return app
async def _run_middleware(middleware):
    sent = []
    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    async def send(message):
        sent.append(message)
    scope = {
        "type": "http", "method": "GET", "path": "/x",
        "headers": [], "app": None,
    }
    await middleware(scope, receive, send)
    return sent
async def test_request_telemetry_event_build_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(rt, "build_request_event", broken_sync)
    middleware = rt.RequestTelemetryMiddleware(
        _response_app(200), emitter=lambda event: None)
    result = await _logged( caplog, rt, "http_event_build", lambda: _run_middleware(middleware))
    assert result
async def test_request_telemetry_export_schedule_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        rt, "_CURRENT_EXPORT_SCHEDULER", SimpleNamespace(get=broken_sync))
    middleware = rt.RequestTelemetryMiddleware(
        _response_app(500), emitter=lambda event: None, exporter=broken)
    result = await _logged( caplog, rt, "http_export_schedule", lambda: _run_middleware(middleware))
    assert result
async def test_request_telemetry_http_export_failure_logs(monkeypatch, caplog):
    scheduled = []
    def scheduler(coroutine):
        scheduled.append(coroutine)
    monkeypatch.setattr(
        rt, "_CURRENT_EXPORT_SCHEDULER", SimpleNamespace(get=lambda: scheduler))
    middleware = rt.RequestTelemetryMiddleware(
        _response_app(500), emitter=lambda event: None, exporter=broken)
    async def scenario():
        await _run_middleware(middleware)
        assert len(scheduled) == 1
        await scheduled[0]
    result = await _logged( caplog, rt, "http_export", scenario)
    assert result is None
class _BindFailsState:
    def __init__(self):
        object.__setattr__(
            self, "workspace_document_store",
            SimpleNamespace(r2_bucket=object()))
    def __getattr__(self, name):
        raise AttributeError(name)
    def __setattr__(self, name, value):
        raise RuntimeError(BODY)
async def test_tus_chat_attachment_store_bind_failure_logs(caplog):
    request = request_stub(state=_BindFailsState())
    result = await _logged( caplog, tca, "store_bind", lambda: tca.chat_attachment_store(request))
    assert result is not None
async def test_tus_chat_attachment_save_failure_logs(caplog):
    store = SimpleNamespace(save=broken)
    request = request_stub(state=SimpleNamespace(chat_attachment_store=store))
    meta = {
        "scope": {"user_id": USER}, "filename": "a.txt",
        "media_type": "text/plain",
    }
    result = await _logged( caplog, tca, "attachment_save", lambda: tca._finalize(request, "/missing", meta))
    assert result["status"] == 503
async def test_tus_chat_attachment_cleanup_delete_failure_logs(monkeypatch, caplog):
    saved = {
        "attachment_id": "file_" + "a" * 32, "user_id": USER,
        "name": "a.txt", "media_type": "text/plain", "size_bytes": 1,
        "sha256": "0" * 64,
    }
    deleted = []
    async def delete(key):
        deleted.append(key)
        if len(deleted) == 1:
            raise RuntimeError(BODY)
    store = SimpleNamespace(
        save=returns(saved),
        r2_bucket=SimpleNamespace(delete=delete),
    )
    monkeypatch.setattr(tca, "record_attachment", broken)
    request = request_stub(state=SimpleNamespace(
        chat_attachment_store=store,
        history_store=SimpleNamespace(db=object()),
    ))
    meta = {
        "scope": {"user_id": USER}, "filename": "a.txt",
        "media_type": "text/plain",
    }
    result = await _logged( caplog, tca, "attachment_cleanup_delete", lambda: tca._finalize(request, "/missing", meta))
    assert result["status"] == 503
    assert len(deleted) == 2
async def test_history_store_core_status_stamp_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(hscore, "dump_assistant_sources", returns_value(None))
    store = SimpleNamespace(_run=broken)
    result = await _logged( caplog, hscore, "assistant_status_stamp", lambda: hscore.StoreCore._stamp_assistant_sources( store, None, "msg_" + "a" * 32, "chat_" + "b" * 32, "partial"))
    assert result is None
class _ClosingFailsStream:
    def __aiter__(self):
        async def gen():
            yield {"result": SimpleNamespace(answer="ok")}
        return gen()
    async def aclose(self):
        raise RuntimeError(BODY)
class _TimeoutStream:
    def __aiter__(self):
        async def gen():
            if False:
                yield None
            raise asyncio.TimeoutError()
        return gen()
    async def aclose(self):
        return None
async def test_orchestration_stream_incomplete_hook_failure_logs(caplog):
    bridge = SimpleNamespace(
        start_stream=lambda **kwargs: _TimeoutStream(),
        start=broken,
    )
    timing = SimpleNamespace(mark=lambda *args: None, emit=lambda: None)
    async def on_incomplete(*args):
        raise RuntimeError(BODY)
    async def scenario():
        return [
            frame async for frame in os_.ndjson_answer(
                bridge=bridge, stream_kwargs={}, buffered_kwargs={},
                timing=timing, on_completed=returns({}),
                timeout_seconds=5, idle_seconds=5,
                on_incomplete=on_incomplete)
        ]
    frames = await _logged( caplog, os_, "incomplete_hook", scenario)
    decoded = [json.loads(frame) for frame in frames]
    assert decoded[-1]["code"] == "upstream_timeout"
async def test_orchestration_stream_close_failure_logs(caplog):
    bridge = SimpleNamespace(
        start_stream=lambda **kwargs: _ClosingFailsStream(),
        start=broken,
    )
    timing = SimpleNamespace(mark=lambda *args: None, emit=lambda: None)
    async def scenario():
        return [
            frame async for frame in os_.ndjson_answer(
                bridge=bridge, stream_kwargs={}, buffered_kwargs={},
                timing=timing, on_completed=returns({}),
                timeout_seconds=5, idle_seconds=5)
        ]
    frames = await _logged( caplog, os_, "stream_close", scenario)
    decoded = [json.loads(frame) for frame in frames]
    assert decoded[-1]["done"] is True
async def test_history_reference_build_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(hr, "auth_ready", lambda request: True)
    monkeypatch.setattr(hr, "current_user_id", lambda request: USER)
    request = request_stub(state=SimpleNamespace(
        history_store=SimpleNamespace(get_conversation=broken)))
    result = await _logged( caplog, hr, "reference_build", lambda: hr.maybe_history_reference( request, {"history_reference": "chat_" + "a" * 32}, None, None))
    assert result[0].status_code == 503
    assert result[1] is None and result[2] is None
async def test_history_store_conversations_orphan_cleanup_failure_logs(caplog):
    store = object.__new__(hsc.ConversationStore)
    calls = []
    async def run(sql, *args):
        calls.append(sql)
        if len(calls) == 1:
            return None
        raise RuntimeError(BODY)
    store._history_message_limit = returns(None)
    store._put_full_message = returns(None)
    store._delete_orphan_full_keys = returns(None)
    store._run = run
    async def scenario():
        with pytest.raises(RuntimeError):
            await hsc.ConversationStore.append_exchange(
                store, USER, None, "hello", "world",
                product_scope="b62-chat")
    await _logged(caplog, hsc, "orphan_conversation_cleanup", scenario)
    assert len(calls) == 3
async def test_history_store_runs_scope_notice_read_failure_logs(caplog):
    store = SimpleNamespace(get_pc_run_scope=broken)
    result = await _logged( caplog, hsr, "pc_run_scope_notice_read", lambda: hsr.RunStore.get_pc_run_scope_notice( store, user_id=USER, run_id="run1"))
    assert result is None
async def test_local_cron_engine_adapter_build_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(lc, "build_local_p01_adapter", broken_sync)
    result = await _logged( caplog, lc, "engine_adapter_build", lambda: lc._local_engine_adapter({}))
    assert result == (None, "composition_unavailable")
async def test_local_engine_transport_body_parse_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(
        let, "current_model_limits", SimpleNamespace(get=lambda: None))
    transport = SimpleNamespace(_timeout=12.0)
    result = await _logged( caplog, let, "request_timeout_body_parse", lambda: let.LocalEngineHttpTransport._request_timeout( transport, let.ENGINE_ORCHESTRATE_PATH, b"{not json"), exception="JSONDecodeError")
    assert result == 12.0
async def test_loop_stall_watchdog_dump_disarm_failure_logs(caplog):
    watchdog = lsw.LoopStallWatchdog(cancel_dump=broken_sync)
    watchdog.dump_armed = True
    result = await _logged( caplog, lsw, "dump_disarm", watchdog._disarm)
    assert result is None
    assert watchdog.dump_armed is False
async def test_pairing_context_minute_count_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(pcm, "context_minute", broken_sync)
    result = await _logged( caplog, pcm, "outcome_count", lambda: pcm.count_outcome(SimpleNamespace(), "ensured"))
    assert result is None
async def test_site_feedback_store_rate_cleanup_parse_failure_logs(caplog):
    result = await _logged( caplog, sfs, "rate_cleanup_parse", lambda: sfs.D1SiteFeedbackStore._cleanup_rate( SimpleNamespace(), "not-a-date"), exception="ValueError")
    assert result is None
class _CloseFailsStream:
    def __aiter__(self):
        async def gen():
            if False:
                yield None
        return gen()
    async def aclose(self):
        raise RuntimeError(BODY)
async def test_tier_identity_client_stream_close_failure_logs(monkeypatch, caplog):
    stream = _CloseFailsStream()
    monkeypatch.setattr(
        tic, "resolve_request_model_policy",
        returns_value(SimpleNamespace(messages=[], model_id="m", profile=None)))
    monkeypatch.setattr(
        tic, "tier_identity_answer", lambda messages, model, profile: None)
    monkeypatch.setattr(
        tic.B14Client, "stream_text_auto", lambda self, *a, **k: stream)
    client = object.__new__(tic.PadiemTierB14Client)
    client.settings = SimpleNamespace(runtime_mode="mock")
    async def scenario():
        return [event async for event in client.stream_text_auto([])]
    result = await _logged(caplog, tic, "stream_close", scenario)
    assert result == []
async def test_tus_project_upload_save_failure_logs(monkeypatch, tmp_path, caplog):
    source = tmp_path / "upload.bin"
    source.write_bytes(b"x")
    monkeypatch.setattr(tpu, "save_binary_project_file", broken)
    meta = {
        "media_type": "application/pdf",
        "scope": {"user_id": USER, "project_id": "proj_1"},
        "filename": "a.pdf",
    }
    result = await _logged( caplog, tpu, "project_file_save", lambda: tpu._finalize(request_stub(), str(source), meta))
    assert result["status"] == 503
async def test_mcp_oauth_code_create_failure_logs(monkeypatch, caplog):
    device = "pc_" + "a" * 32
    validated = {
        "client_id": "client", "redirect_uri": "https://example.test/cb",
        "code_challenge": "challenge", "scope": "mcp", "resource": "res",
        "state": "state", "issuer": "iss",
    }
    monkeypatch.setattr(mo, "_origin_ok", lambda request: True)
    monkeypatch.setattr(mo, "_read_json", returns({
        "decision": "approve", "device_id": device}))
    monkeypatch.setattr(mo, "_authorize_request", returns((validated, None)))
    monkeypatch.setattr(mo, "current_user_id", lambda request: USER)
    monkeypatch.setattr(mo, "_link_ids", returns((USER, [device])))
    monkeypatch.setattr(
        mo, "_store",
        lambda request: SimpleNamespace(create_oauth_code=broken))
    result = await _logged( caplog, mo, "oauth_code_create", lambda: mo.authorize_post(request_stub()))
    assert result.status_code == 503
async def test_mcp_oauth_client_register_failure_logs(monkeypatch, caplog):
    monkeypatch.setattr(mo, "_read_json", returns({
        "redirect_uris": ["https://example.test/cb"],
        "client_name": "client",
        "token_endpoint_auth_method": "none",
    }))
    monkeypatch.setattr(mo, "_normalize_scope", lambda value: ("mcp", None))
    monkeypatch.setattr(
        mo, "_store",
        lambda request: SimpleNamespace(register_oauth_client=broken))
    result = await _logged( caplog, mo, "client_register", lambda: mo.register_client(request_stub()))
    assert result.status_code == 503
async def test_mcp_oauth_token_issue_failure_logs(monkeypatch, caplog):
    device = "pc_" + "a" * 32
    form = {
        "grant_type": "authorization_code", "code": "code",
        "redirect_uri": "https://example.test/cb", "code_verifier": "v" * 43,
    }
    consumed = {
        "code_challenge_method": "S256", "code_challenge": "challenge",
        "user_id": USER, "device_id": device, "scope": "mcp",
        "resource": "res", "device_scope": None, "device_scope_json": None,
    }
    store = SimpleNamespace(
        consume_oauth_code=returns(consumed), issue_oauth_tokens=broken)
    monkeypatch.setattr(mo, "_read_form", returns(form))
    monkeypatch.setattr(
        mo, "_client_auth",
        returns(({"client_id": "client", "client_name": "c"}, None)))
    monkeypatch.setattr(
        mo, "_PKCE_VERIFIER", SimpleNamespace(fullmatch=lambda value: True))
    monkeypatch.setattr(mo, "_pkce_matches", lambda verifier, challenge: True)
    monkeypatch.setattr(mo, "_store", lambda request: store)
    result = await _logged( caplog, mo, "token_issue", lambda: mo.token(request_stub()))
    assert result.status_code == 503
async def test_mcp_oauth_token_refresh_failure_logs(monkeypatch, caplog):
    form = {"grant_type": "refresh_token", "refresh_token": "refresh"}
    store = SimpleNamespace(refresh_oauth_tokens=broken)
    monkeypatch.setattr(mo, "_read_form", returns(form))
    monkeypatch.setattr(
        mo, "_client_auth",
        returns(({"client_id": "client", "client_name": "c"}, None)))
    monkeypatch.setattr(mo, "_store", lambda request: store)
    result = await _logged( caplog, mo, "token_refresh", lambda: mo.token(request_stub()))
    assert result.status_code == 503
async def test_mcp_oauth_token_revoke_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(revoke_oauth_token=broken)
    monkeypatch.setattr(mo, "_read_form", returns({"token": "token"}))
    monkeypatch.setattr(
        mo, "_client_auth",
        returns(({"client_id": "client", "client_name": "c"}, None)))
    monkeypatch.setattr(mo, "_store", lambda request: store)
    result = await _logged( caplog, mo, "token_revoke", lambda: mo.revoke(request_stub()))
    assert result.status_code == 503
def _desktop_common(monkeypatch):
    from app import claw_memory_routes as cmr
    monkeypatch.setattr(
        cgpd, "_resolve_intake_session_reference", returns((None, None)))
    monkeypatch.setattr(cgpd, "auth_ready", lambda request: True)
    monkeypatch.setattr(cgpd, "current_user_id", lambda request: USER)
    monkeypatch.setattr(
        cmr, "_resolve_memory_workspace", returns("owner:" + USER))
async def test_claw_general_pc_desktop_dispatch_stage_failure_logs(monkeypatch, caplog):
    _desktop_common(monkeypatch)
    history = SimpleNamespace(record_txt_pending_run=broken)
    request = request_stub(state=SimpleNamespace(history_store=history))
    result = await _logged( caplog, cgpd, "dispatch_stage", lambda: cgpd._dispatch_user_desktop_request( request, user_text="click", desktop_op="desktop:click\n", data={}))
    assert result.status_code == 503
async def test_claw_general_pc_desktop_mark_failed_deposit_logs(monkeypatch, caplog):
    _desktop_common(monkeypatch)
    history = SimpleNamespace(
        record_txt_pending_run=returns("cid1"),
        update_claw_run_status=broken)
    request = request_stub(state=SimpleNamespace(history_store=history))
    monkeypatch.setattr(cgpd, "_deposit_typed_text", returns(None))
    monkeypatch.setattr(
        cgpd, "_claw_general_sse", lambda *args, **kwargs: "SSE")
    result = await _logged( caplog, cgpd, "mark_failed_deposit", lambda: cgpd._dispatch_user_desktop_request( request, user_text="type secret", desktop_op="desktop:type\nsecret", data={}))
    assert result == "SSE"
async def test_claw_general_pc_desktop_mark_failed_dispatch_logs(monkeypatch, caplog):
    from app import oracle_mesh_read_return_routes as omrr
    _desktop_common(monkeypatch)
    history = SimpleNamespace(
        record_txt_pending_run=returns("cid1"),
        update_claw_run_status=broken)
    request = request_stub(state=SimpleNamespace(history_store=history))
    dispatched = SimpleNamespace(status_code=500)
    monkeypatch.setattr(
        omrr, "dispatch_oracle_mesh_desktop_intent", returns(dispatched))
    result = await _logged( caplog, cgpd, "mark_failed_dispatch", lambda: cgpd._dispatch_user_desktop_request( request, user_text="click", desktop_op="desktop:click\n", data={}))
    assert result is dispatched
async def test_claw_general_pc_desktop_typed_card_stage_failure_logs(monkeypatch, caplog):
    _desktop_common(monkeypatch)
    history = SimpleNamespace(record_txt_pending_run=broken)
    request = request_stub(state=SimpleNamespace(history_store=history))
    result = await _logged( caplog, cgpd, "typed_card_stage", lambda: cgpd._stage_desktop_type_confirmation( request, user_text="type x", value="x", data={}))
    assert result.status_code == 503
async def test_claw_local_task_result_command_identity_failure_logs(caplog):
    bound = {"command_id": "cmd1"}
    source = object.__new__(cltrc.LocalRunnerResultSource)
    source._result_port = SimpleNamespace(command_identity=broken)
    result = await _logged(
        caplog, cltrc, "command_identity_read",
        lambda: cltrc.LocalRunnerResultSource._fill_missing_evidence(
            source, owner_id=USER, run_id="run1", bound=bound,
            scope_proof={"proof": 1}, workspace_id="ws"))
    assert result is bound
async def test_claw_local_task_result_correlation_fill_failure_logs(caplog):
    bound = {
        "command_id": "cmd1", "tool_request_ref": "treq",
        "request_id": "req", "revision_ref": "rev",
        "request_fingerprint": "fp",
    }
    identity = {**bound, "evidence_ref": "evidence"}
    source = object.__new__(cltrc.LocalRunnerResultSource)
    source._result_port = SimpleNamespace(
        command_identity=returns(identity))
    source._history = SimpleNamespace(record_local_task_correlation=broken)
    result = await _logged(
        caplog, cltrc, "correlation_fill",
        lambda: cltrc.LocalRunnerResultSource._fill_missing_evidence(
            source, owner_id=USER, run_id="run1", bound=bound,
            scope_proof={"proof": 1}, workspace_id="ws"))
    assert result is bound
async def test_claw_local_task_result_binding_port_failure_logs(monkeypatch, caplog):
    class _Boundary:
        @property
        def terminal_command_result(self):
            raise RuntimeError(BODY)
    monkeypatch.setattr(
        cltrc, "binding_value", lambda env, name: _Boundary())
    result = await _logged( caplog, cltrc, "binding_port_read", lambda: cltrc.build_local_task_result_source_with_diagnostic( object(), object()))
    assert result == (None, cltrc.LOCAL_RUNNER_RESULT_DIAG_PORT_INCOMPATIBLE)
async def test_claw_local_task_result_source_build_failure_logs(monkeypatch, caplog):
    boundary = SimpleNamespace(terminal_command_result=lambda: None)
    monkeypatch.setattr(
        cltrc, "binding_value", lambda env, name: boundary)
    monkeypatch.setattr(cltrc, "LocalRunnerResultSource", broken_sync)
    result = await _logged( caplog, cltrc, "source_build", lambda: cltrc.build_local_task_result_source_with_diagnostic( object(), object()))
    assert result == (None, cltrc.LOCAL_RUNNER_RESULT_DIAG_CONSTRUCTION_FAILED)
def _dispatch_common(monkeypatch, request, store, *, executor=None):
    monkeypatch.setattr(mgd, "PC_SHELL_TOOL_NAMES", frozenset())
    monkeypatch.setattr(mgd, "MCP_FILE_RECEIPT_TOOLS", frozenset())
    request.app.state.mcp_gateway_store = store
    request.app.state.mcp_gateway_executor = executor or returns({})
    return {"owner_id": USER, "device_id": "pc_" + "a" * 32, "token_id": "tok"}
async def test_mcp_gateway_dispatch_audit_requested_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(audit=broken)
    request = request_stub()
    principal = _dispatch_common(monkeypatch, request, store)
    result = await _logged( caplog, mgd, "audit_requested", lambda: mgd.dispatch_mcp_tool( request, principal, "tool", {"job_id": "j1"}))
    assert result["code"] == "mcp_audit_unavailable"
async def test_mcp_gateway_dispatch_approval_consume_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(audit=returns(None), consume_approval=broken)
    request = request_stub()
    principal = _dispatch_common(monkeypatch, request, store)
    result = await _logged( caplog, mgd, "approval_consume", lambda: mgd.dispatch_mcp_tool( request, principal, "tool", {"job_id": "j1"}, approval_id="appr1"))
    assert result["code"] == "mcp_approval_lookup_failed"
async def test_mcp_gateway_dispatch_matching_approval_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(audit=returns(None), consume_matching_approval=broken)
    request = request_stub()
    principal = _dispatch_common(monkeypatch, request, store)
    result = await _logged( caplog, mgd, "approval_match_consume", lambda: mgd.dispatch_mcp_tool( request, principal, "tool", {"job_id": "j1"}))
    assert result["code"] == "mcp_approval_lookup_failed"
async def test_mcp_gateway_dispatch_final_audit_cancel_failure_logs(monkeypatch, caplog):
    store = SimpleNamespace(audit=broken)
    history = SimpleNamespace(cancel_oracle_mesh_dispatches_for_run=broken)
    request = request_stub(state=SimpleNamespace(history_store=history))
    audit = {
        "identity": {"user_id": USER}, "tool_name": "tool", "arguments": {},
    }
    outcome = {"status": "completed", "_job_receipt": "jr", "run_id": "run1"}
    result = await _logged( caplog, mgd, "audit_final_cancel", lambda: mgd._record_outcome(request, store, audit, outcome))
    assert result is None
    assert outcome["code"] == "mcp_audit_final_failed"
PRELUDE = """
import asyncio, json, logging, sys
from pathlib import Path
from types import SimpleNamespace
root = Path(r"__ROOT__")
for path in __PATHS__:
    sys.path.insert(0, str(root / path))
sys.path.insert(0, str(root / "__APP_ROOT__"))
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
def broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)
def returns(value):
    async def call(*args, **kwargs):
        return value
    return call
def check():
    assert len(records) == 1, records
    entry = json.loads(records[0])
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "__EVENT__", "__STAGE__", "RuntimeError"), entry
    assert BODY not in records[0]
"""
PILOT_PATHS = '("packages/padiem-ai-core", "packages/padiem-control-plane", "apps/korean-ai-code-agent/src", "apps/padiem-ai-engine/clients/python")'
ENGINE_PATHS = PILOT_PATHS
def _run_external(app_root, paths, logger_name, event, stage, body):
    prelude = (PRELUDE.replace("__ROOT__", str(REPO_ROOT))
               .replace("__PATHS__", paths)
               .replace("__APP_ROOT__", app_root)
               .replace("__EVENT__", event)
               .replace("__STAGE__", stage))
    script = prelude + (f"\ntrap({logger_name!r})\nasync def main():\n"
                        + textwrap.indent(textwrap.dedent(body).strip(), "    ")
                        + "\n    check()\nasyncio.run(main())\n")
    done = subprocess.run([sys.executable, "-c", script], cwd=REPO_ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
def _run_pilot(logger_name, stage, body):
    _run_external("apps/korean-ai-platform", PILOT_PATHS, logger_name,
                  logger_name.rsplit(".", 1)[-1], stage, body)
def _run_engine(logger_name, stage, body):
    _run_external("apps/padiem-ai-engine", ENGINE_PATHS, logger_name,
                  logger_name.rsplit(".", 1)[-1], stage, body)
MODEL_ADMIN_OPS_CASES = (
    ("registry_payload", """
import app.pilot.model_admin_ops as mod
async def no_guard(request):
    return None
async def fail_payload():
    raise RuntimeError(BODY)
mod._guard = no_guard
mod._registry_payload = fail_payload
response = await mod.model_ops_registry(SimpleNamespace())
assert response.status_code == 503
"""),
    ("probe_spec", """
import app.pilot.model_admin_ops as mod
import app.pilot.platform as platform
def fail(*args, **kwargs):
    raise RuntimeError(BODY)
platform._require_free_candidate_excluded = fail
outcome = await mod._probe(
    {"id": "m", "upstream_model": "u", "provider_id": "p"},
    {"provider_id": "p"})
assert isinstance(outcome, dict)
"""),
    ("probe_registry_read", """
import app.pilot.model_admin_ops as mod
async def no_guard(request):
    return None
mod._guard = no_guard
mod._json_body = returns(({}, None))
mod._registry = lambda: SimpleNamespace(read_registry=broken_sync)
response = await mod.model_ops_probe(SimpleNamespace())
assert response.status_code == 503
"""),
    ("conversation_policy_write", """
import app.pilot.model_admin_ops as mod
mod._append_audit = broken_sync
response = mod._apply_conversation_policy({
    "conversation_policy": {"tier": "free", "select_model": True},
    "actor_id": "actor",
}, {})
assert response.status_code == 503
"""),
    ("model_apply_registry_read", """
import app.pilot.model_admin_ops as mod
async def no_guard(request):
    return None
mod._guard = no_guard
mod._json_body = returns(({}, None))
mod._registry = lambda: SimpleNamespace(read_registry=broken_sync)
response = await mod.model_ops_model_apply(SimpleNamespace())
assert response.status_code == 503
"""),
    ("model_retire_read", """
import app.pilot.model_admin_ops as mod
async def no_guard(request):
    return None
mod._guard = no_guard
mod._json_body = returns(({"model_id": "model-a", "retire": True}, None))
mod._registry = lambda: SimpleNamespace(read_overlay=broken_sync)
response = await mod.model_ops_model_retire(SimpleNamespace())
assert response.status_code == 503
"""),
    ("provider_apply_registry_read", """
import app.pilot.model_admin_ops as mod
async def no_guard(request):
    return None
mod._guard = no_guard
mod._json_body = returns(({"provider": {"provider_id": "prov"}}, None))
mod._clean_provider = lambda raw: (
    {"provider_id": "prov", "row": {"base_origin": "https://x.test"}}, "")
mod._registry = lambda: SimpleNamespace(read_registry=broken_sync)
response = await mod.model_ops_provider_apply(SimpleNamespace())
assert response.status_code == 503
"""),
)
def test_model_admin_ops_swallowed_failures_log():
    for stage, body in MODEL_ADMIN_OPS_CASES:
        _run_pilot("app.pilot.model_admin_ops", stage, body)
CALL_LEDGER_ADMIN_CASES = (
    ("list_calls", """
import app.pilot.call_ledger_admin as mod
mod._denial = returns(None)
mod._resolve_store = lambda request: SimpleNamespace(list_calls=broken)
mod._query = lambda request, paged=False, max_rows=None: (
    {}, None, None, 5, None)
response = await mod.list_model_calls(SimpleNamespace(query_params={}))
assert response.status_code == 502
"""),
    ("aggregate_calls", """
import app.pilot.call_ledger_admin as mod
mod._denial = returns(None)
mod._resolve_store = lambda request: SimpleNamespace(aggregate=broken)
mod.AGGREGATE_DIMENSIONS = ("model",)
mod._query = lambda request, max_rows=None: ({}, None, None, 5, "model")
response = await mod.aggregate_model_calls(SimpleNamespace(query_params={}))
assert response.status_code == 502
"""),
    ("get_call", """
import app.pilot.call_ledger_admin as mod
mod._denial = returns(None)
mod._resolve_store = lambda request: SimpleNamespace(get_call=broken)
request = SimpleNamespace(
    path_params={"log_id": mod.LEDGER_ID_PREFIX + "abc"})
response = await mod.get_model_call(request)
assert response.status_code == 502
"""),
)
def test_call_ledger_admin_swallowed_failures_log():
    for stage, body in CALL_LEDGER_ADMIN_CASES:
        _run_pilot("app.pilot.call_ledger_admin", stage, body)
PROVIDER_REGISTER_CASES = (
    ("store_registry_read", """
import app.pilot.provider_register as mod
from app.pilot import model_admin_ops as ops
ops._registry = lambda: SimpleNamespace(read_registry=broken_sync)
response = mod._store(
    "prov", {"enabled": True}, "synthetic-key-value", {}, "actor")
assert response.status_code == 503
"""),
    ("precheck_registry_read", """
import app.pilot.provider_register as mod
from app.pilot import model_admin_ops as ops
ops._guard = returns(None)
ops._json_body = returns(({
    "provider": {"provider_id": "prov"},
    "api_key": "synthetic-key-value",
    "test_model": "model-a",
}, None))
mod._provider_row = lambda provider_id, raw: (
    {"base_origin": "https://x.test", "enabled": True, "extra_headers": {}},
    None)
ops._registry = lambda: SimpleNamespace(read_registry=broken_sync)
response = await mod.provider_register(SimpleNamespace())
assert response.status_code == 503
"""),
    ("fallback_registry_read", """
import app.pilot.provider_register as mod
from app.pilot import model_admin_ops as ops
ops._guard = returns(None)
ops._json_body = returns(({
    "provider": {"provider_id": "prov"},
    "api_key": "synthetic-key-value",
    "test_model": "model-a",
    "fallback": {},
}, None))
mod._provider_row = lambda provider_id, raw: (
    {"base_origin": "https://x.test", "enabled": True, "extra_headers": {}},
    None)
mod._clean_fallback = lambda raw: (
    {"upstream_model": "m", "tiers": ["free"]}, None)
mod._slot_for = lambda provider_id, providers: (1, False)
ops._slot_write_refusal = lambda binding: None
mod._fallback_existing = broken_sync
ops._registry = lambda: SimpleNamespace(
    read_registry=lambda: {"providers": {}})
response = await mod.provider_register(SimpleNamespace())
assert response.status_code == 503
"""),
)
def test_provider_register_swallowed_failures_log():
    for stage, body in PROVIDER_REGISTER_CASES:
        _run_pilot("app.pilot.provider_register", stage, body)
CLOUDFLARE_TRANSPORT_CASES = (
    ("timeout_signal_check", """
import httpx
import app.cloudflare_external_transport as mod
class Signal:
    @property
    def aborted(self):
        raise RuntimeError(BODY)
stream = mod._WorkerFetchByteStream(
    SimpleNamespace(), request=httpx.Request("GET", "https://x.test/"),
    timeout_signal=Signal())
assert stream._timed_out() is False
"""),
    ("stream_cancel", """
import httpx
import app.cloudflare_external_transport as mod
class Reader:
    async def cancel(self):
        raise RuntimeError(BODY)
stream = mod._WorkerFetchByteStream(
    SimpleNamespace(), request=httpx.Request("GET", "https://x.test/"),
    timeout_signal=None)
stream._reader = Reader()
await stream.aclose()
"""),
    ("stream_release_lock", """
import httpx
import app.cloudflare_external_transport as mod
class Reader:
    def releaseLock(self):
        raise RuntimeError(BODY)
stream = mod._WorkerFetchByteStream(
    SimpleNamespace(), request=httpx.Request("GET", "https://x.test/"),
    timeout_signal=None)
stream._reader = Reader()
await stream.aclose()
"""),
    ("header_entries_read", """
import httpx
import app.cloudflare_external_transport as mod
class Headers:
    def entries(self):
        raise RuntimeError(BODY)
    def __iter__(self):
        return iter(["x"])
    def get(self, key):
        return "1"
result = await mod.CloudflareExternalHttpTransport._headers(
    Headers(), request=httpx.Request("GET", "https://x.test/"))
assert result == {"x": "1"}
"""),
)
def test_cloudflare_external_transport_swallowed_failures_log():
    for stage, body in CLOUDFLARE_TRANSPORT_CASES:
        _run_engine("app.cloudflare_external_transport", stage, body)
ORCHESTRATION_SERVICE_CASES = (
    ("idempotency_abort", """
import app.orchestration_service as mod
class Adapter:
    def abort(self, **kwargs):
        raise RuntimeError(BODY)
fake = SimpleNamespace(_idempotency_adapter=Adapter())
await mod.OrchestrationEngineService._abort_idempotency(
    fake, app_id="a", context=SimpleNamespace(idempotency_key="k"),
    reason="r")
"""),
    ("execute_internal_error", """
import app.orchestration_service as mod
import app.byok_passthrough as byok
byok.split_credential = lambda payload: (payload, None)
fake = SimpleNamespace()
fake._orchestrate_request_from_payload = lambda payload: (
    "app", SimpleNamespace(agent_plan=None, subject_id=None, agent_step_driver=None),
    SimpleNamespace(trace_id="tr_1", session_id=None), "fp")
fake._attach_pc_query_step_driver = lambda **kwargs: kwargs["orch_req"]
fake._runtime_for_payload = broken_sync
response = await mod.OrchestrationEngineService.orchestrate_payload(fake, {})
assert response.status_code == 500
"""),
    ("stream_prepare", """
import app.orchestration_service as mod
import app.byok_passthrough as byok
byok.split_credential = lambda payload: (payload, None)
fake = SimpleNamespace()
fake._orchestrate_request_from_payload = lambda payload: (
    "app", SimpleNamespace(agent_plan=None, subject_id=None, agent_step_driver=None),
    SimpleNamespace(trace_id="tr_1", session_id=None), "fp")
fake._idempotency_adapter = None
fake._runtime_for_payload = lambda app_id, payload: SimpleNamespace(
    run=lambda *a, **k: None)
fake._pc_work_metrics = lambda app_id, orch_req, payload: None
fake._run_pc_measured = broken
response = await mod.OrchestrationEngineService.prepare_stream(
    fake, method="POST", path=mod.ORCHESTRATION_STREAM_PATH,
    content_type="application/json", body=b"{}")
assert response.status_code == 500
"""),
    ("stream_error_encode", """
import app.orchestration_service as mod
fake = SimpleNamespace(_orchestration_run_error_response=broken_sync)
prepared = mod.PreparedOrchestrationStream(
    first_event=object(), queue=asyncio.Queue(),
    task=SimpleNamespace(done=lambda: True, cancelled=lambda: False),
    app_id="a", request_fingerprint_value="fp")
lines = [line async for line in mod.OrchestrationEngineService.iter_ndjson(
    fake, prepared)]
assert lines
"""),
)
def test_orchestration_service_swallowed_failures_log():
    for stage, body in ORCHESTRATION_SERVICE_CASES:
        _run_engine("app.orchestration_service", stage, body)
