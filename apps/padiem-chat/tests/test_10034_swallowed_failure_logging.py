"""#10034 — places that hid a failure leave its kind and place.

Two sites answer what they answered before: nothing stopped, no receipt. The three
policy reads (guard policy, blocks, route ledger) no longer pass a failed read off as
"nothing there": with no recent answer kept they refuse, which
``test_10034_kept_ledger_read.py`` covers. Every site leaves one log line per failure
with the exception's kind and the place it was raised, never its message. A
``TypeError`` from a call whose arguments no longer match is one of the logged kinds.
A read that works logs nothing.
"""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import central_model_route_runtime as route_runtime
from app import final_dispatch_guard_wiring as wiring
from app import mcp_gateway_execution as execution
from app import mcp_gateway_shell as shell
from app import oracle_mesh_read_return_routes as read_return_routes
from app.auth_routes import create_session_token
from app.orchestration_bridge import B62EngineOrchestrationBridge
from app.swallowed_failure_log import failure_at, log_swallowed_failure
from padiem_ai_engine_client import EngineTransportResponse, PadiemAiEngineClient
from padiem_control_plane.model_assignment_policy import ModelChange, ModelPolicySnapshot

from _support.claw_automation import NOW, RecordingHistoryStore, resolver
from _support.claw_automation_worker_source import _load_worker, _route_db, _worker_env

SECRET = "acct-secret-9 S-1-5-21-9999999999-8888888888-7777777777-1001"
USER = "usr_" + "a" * 32
MODEL = "test-provider/model-a"
REQUEST_LOGGER = "padiem_chat.request"
WORKER_LOGGER = "padiem_chat.worker"


def _records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _only_entry(caplog, logger_name, *, event, stage, exception):
    """The one line this failure left: the four fixed fields and nothing of the message."""
    records = _records(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    for leaked in (SECRET, "acct-secret", "S-1-5-21", USER):
        assert leaked not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (event, stage, exception)
    return entry


# --- the shared line -------------------------------------------------------------------


def _raised(exc):
    try:
        raise exc
    except Exception as caught:  # noqa: BLE001 - the test needs the traceback
        return caught


def test_expected_kinds_stay_silent_and_any_other_kind_is_logged(caplog):
    logger = logging.getLogger("test_10034.line")
    expected = (KeyError, ValueError)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(KeyError(SECRET)), expected=expected)
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(ValueError(SECRET)), expected=expected)
        assert _records(caplog, logger.name) == []
        log_swallowed_failure(
            logger, event="e", stage="s", exc=_raised(TypeError(SECRET)), expected=expected)
    entry = _only_entry(caplog, logger.name, event="e", stage="s", exception="TypeError")
    assert entry["at"].startswith("test_10034_swallowed_failure_logging.py:")
    assert entry["at"].endswith(":_raised")


def test_an_exception_that_was_never_raised_has_no_place():
    assert failure_at(RuntimeError(SECRET)) == "unknown"


# --- 1. final dispatch guard: the policy read that decides whether a guard exists ------


class _GuardRequest:
    """Signed-session request, the same shape the #4483 wiring tests use."""

    def __init__(self):
        class _Settings:
            runtime_mode = "mock"
            auth_mode = "mock"
            session_secret = "x" * 32
            session_max_age_seconds = 7 * 24 * 3600

        class _MemberStore:
            async def runtime_access(self, uid):
                return {"status": "approved", "tier": "max"}

        self.app = SimpleNamespace(state=SimpleNamespace(
            settings=_Settings(), history_store=object(),
            b66_member_admin_store=_MemberStore(),
        ))
        self.cookies = {"padiem_session": create_session_token(
            _Settings(), USER, canonical_session_id="session_test_a")}


class _PolicyStore:
    def __init__(self, *, error=None, rules=None):
        self.error = error
        self.rules = rules if rules is not None else (
            ModelChange("central", "MAX", MODEL, "allow"),
            ModelChange("chat", "MAX", MODEL, "allow"),
        )

    async def snapshot(self, workspace_id):
        if self.error is not None:
            raise self.error
        return ModelPolicySnapshot(workspace_id, 1, self.rules)


async def _guard(store):
    return await wiring.create_guard_from_request(
        _GuardRequest(), MODEL, store, object(), requested_tier="max")


async def test_guard_policy_read_failure_builds_a_denying_guard_and_is_logged(caplog):
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(_PolicyStore(error=RuntimeError(SECRET)))
    # No authorized revision: the guard denies the dispatch instead of leaving it unguarded.
    assert guard is not None and guard._authorized_revision is None
    entry = _only_entry(caplog, wiring.__name__, event="final_dispatch_guard_wiring",
                        stage="policy_snapshot", exception="RuntimeError")
    assert entry["at"].endswith(":snapshot")


async def test_guard_argument_mismatch_is_logged_as_a_type_error(caplog):
    store = SimpleNamespace(snapshot=lambda: None)  # a reader whose arguments no longer match
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        guard = await _guard(store)
    assert guard is not None and guard._authorized_revision is None
    entry = _only_entry(caplog, wiring.__name__, event="final_dispatch_guard_wiring",
                        stage="policy_snapshot", exception="TypeError")
    assert entry["at"].startswith("final_dispatch_guard_wiring.py:")
    assert entry["at"].endswith(":create_guard_from_request")


async def test_guard_readable_policy_stays_silent(caplog):
    with caplog.at_level(logging.WARNING, logger=wiring.__name__):
        assert await _guard(_PolicyStore()) is not None
        # A ledger with no rule for the product is the staged-off state, not a failure.
        assert await _guard(_PolicyStore(rules=())) is None
    assert _records(caplog, wiring.__name__) == []


# --- 2. route runtime: the operator's explicit blocks ----------------------------------


def _snapshot_store(answer):
    async def snapshot(workspace_id):
        if isinstance(answer, Exception):
            raise answer
        return answer

    return SimpleNamespace(snapshot=snapshot)


async def test_blocked_models_read_failure_is_refused_and_is_logged(caplog):
    store = _snapshot_store(RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        with pytest.raises(route_runtime.PolicyBlocksUnreadable):
            await route_runtime._blocked_models_from_store(store, "chat", "PRO")
    entry = _only_entry(caplog, route_runtime.__name__, event="central_model_route_runtime",
                        stage="blocked_models", exception="RuntimeError")
    assert entry["at"].endswith(":snapshot")


async def test_blocked_models_argument_mismatch_is_logged_as_a_type_error(caplog):
    store = SimpleNamespace(snapshot=lambda: None)
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        with pytest.raises(route_runtime.PolicyBlocksUnreadable):
            await route_runtime._blocked_models_from_store(store, "chat", "PRO")
    entry = _only_entry(caplog, route_runtime.__name__, event="central_model_route_runtime",
                        stage="blocked_models", exception="TypeError")
    assert entry["at"].endswith(":_blocked_models_from_store")


async def test_blocked_models_readable_policy_stays_silent(caplog):
    snapshot = ModelPolicySnapshot(
        route_runtime.WORKSPACE, 1, (ModelChange("chat", "PRO", MODEL, "block"),))
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        blocked = await route_runtime._blocked_models_from_store(
            _snapshot_store(snapshot), "chat", "PRO")
    assert blocked == frozenset({MODEL})
    assert _records(caplog, route_runtime.__name__) == []


# --- 3. route runtime: the applied route ledger -----------------------------------------


async def test_route_ledger_read_failure_answers_unread_and_is_logged(caplog):
    store = _snapshot_store(RuntimeError(SECRET))
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        # Never ``None``: that is "no ledger", and an unread ledger is not that.
        assert await route_runtime._read_route_snapshot(store) is route_runtime._ROUTE_LEDGER_UNREAD
    entry = _only_entry(caplog, route_runtime.__name__, event="central_model_route_runtime",
                        stage="route_snapshot", exception="RuntimeError")
    assert entry["at"].endswith(":snapshot")


async def test_route_ledger_argument_mismatch_is_logged_as_a_type_error(caplog):
    store = SimpleNamespace(snapshot=lambda: None)
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await route_runtime._read_route_snapshot(store) is route_runtime._ROUTE_LEDGER_UNREAD
    entry = _only_entry(caplog, route_runtime.__name__, event="central_model_route_runtime",
                        stage="route_snapshot", exception="TypeError")
    assert entry["at"].endswith(":_read_route_snapshot")


async def test_route_ledger_readable_stays_silent(caplog):
    ledger = object()
    with caplog.at_level(logging.WARNING, logger=route_runtime.__name__):
        assert await route_runtime._read_route_snapshot(_snapshot_store(ledger)) is ledger
        # No store configured is the documented "no ledger" state, not a failure.
        assert await route_runtime._read_route_snapshot(None) is None
    assert _records(caplog, route_runtime.__name__) == []


# --- 4. PC shell: stopping the run of a start that was refused --------------------------


def _cancel_request(cancel):
    history = SimpleNamespace(cancel_oracle_mesh_dispatches_for_run=cancel)
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(history_store=history)))


async def test_cancel_run_failure_still_answers_zero_and_is_logged(caplog):
    async def cancel(*, user_id, run_id):
        raise RuntimeError(SECRET)

    with caplog.at_level(logging.WARNING, logger=REQUEST_LOGGER):
        assert await shell._cancel_run(_cancel_request(cancel), uid=USER, run_id="run_1") == 0
    entry = _only_entry(caplog, REQUEST_LOGGER, event="mcp_gateway_shell",
                        stage="cancel_run", exception="RuntimeError")
    assert entry["at"].endswith(":cancel")


async def test_cancel_run_argument_mismatch_is_logged_as_a_type_error(caplog):
    async def cancel(*, owner_id, run_id):  # the store's argument was renamed
        return 1

    with caplog.at_level(logging.WARNING, logger=REQUEST_LOGGER):
        assert await shell._cancel_run(_cancel_request(cancel), uid=USER, run_id="run_1") == 0
    entry = _only_entry(caplog, REQUEST_LOGGER, event="mcp_gateway_shell",
                        stage="cancel_run", exception="TypeError")
    assert entry["at"].startswith("mcp_gateway_shell.py:")
    assert entry["at"].endswith(":_cancel_run")


async def test_cancel_run_that_works_stays_silent(caplog):
    async def cancel(*, user_id, run_id):
        return 2

    with caplog.at_level(logging.WARNING, logger=REQUEST_LOGGER):
        assert await shell._cancel_run(_cancel_request(cancel), uid=USER, run_id="run_1") == 2
    assert _records(caplog, REQUEST_LOGGER) == []


# --- 5. Worker: one scheduled automation pass -------------------------------------------


async def _scheduled_pass(module):
    return await module.run_scheduled_automation_source(
        _worker_env(_route_db()), now=NOW,
        execution_ports=SimpleNamespace(
            adapter=object(), owner_resolver=resolver(),
            history_store=RecordingHistoryStore(),
        ),
    )


async def test_scheduled_pass_failure_still_returns_nothing_and_is_logged(monkeypatch, caplog):
    module = _load_worker(monkeypatch)

    async def composed(**parts):
        raise RuntimeError(SECRET)

    monkeypatch.setattr(module, "compose_scheduled_automation_execution", composed)
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert await _scheduled_pass(module) is None
    entry = _only_entry(caplog, WORKER_LOGGER, event="chat_worker",
                        stage="scheduled_automation", exception="RuntimeError")
    assert entry["at"].endswith(":composed")


async def test_scheduled_pass_argument_mismatch_is_logged_as_a_type_error(monkeypatch, caplog):
    module = _load_worker(monkeypatch)

    async def composed():  # the composition no longer takes what the tick passes
        return None

    monkeypatch.setattr(module, "compose_scheduled_automation_execution", composed)
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert await _scheduled_pass(module) is None
    entry = _only_entry(caplog, WORKER_LOGGER, event="chat_worker",
                        stage="scheduled_automation", exception="TypeError")
    assert entry["at"].startswith("worker.py:")
    assert entry["at"].endswith(":run_scheduled_automation_source")


async def test_scheduled_pass_that_works_stays_silent(monkeypatch, caplog):
    module = _load_worker(monkeypatch)
    receipt = object()

    async def composed(**parts):
        return receipt

    monkeypatch.setattr(module, "compose_scheduled_automation_execution", composed)
    with caplog.at_level(logging.WARNING, logger=WORKER_LOGGER):
        assert await _scheduled_pass(module) is receipt
    assert _records(caplog, WORKER_LOGGER) == []


# --- 6. MCP gateway: the registered-folder scope check ---------------------------------


MCP_DEVICE = "dev_" + "c" * 32
MCP_PRINCIPAL = {"owner_id": USER, "device_id": MCP_DEVICE, "token_id": "mcp_token_fixture"}
MCP_ROOTS = [{"label": "Work", "path": "D:/work"}]


class _McpRecordingTransport:
    def __init__(self):
        self.calls = []

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        return EngineTransportResponse(status=200, headers={}, body=json.dumps({
            "ok": True,
            "orchestration": {
                "events": [{"event_id": "event_fixture", "run_id": "run_fixture",
                            "trace_id": "trace_fixture", "app_id": "padiem-chat",
                            "kind": "run_completed", "sequence": 1}],
                "execution": {"answer": json.dumps(
                    {"status": "completed", "answer": "확인했습니다."})},
            },
        }).encode())


class _McpHistory:
    async def record_chat_pc_drive_run(self, **kwargs):
        return "conv_fixture"


def _mcp_harness(monkeypatch, *, target):
    async def owner(request, uid):
        return SimpleNamespace(session_id="session_fixture"), "sub_" + "a" * 32, "workspace_fixture"

    async def context(request, **kwargs):
        return SimpleNamespace(selected_confirmed=True, tool_available=True,
                               selection_offline=False, selected_device_id=MCP_DEVICE,
                               execution_device_id=MCP_DEVICE)

    async def grant(request, session, **kwargs):
        return True

    async def delegation(request, uid):
        return {"version": 1, "rules": []}

    async def notice(*args, **kwargs):
        return True

    monkeypatch.setitem(vars(execution), "_resolve_chat_owner", owner)
    monkeypatch.setattr(execution, "resolve_pc_work_context", context)
    monkeypatch.setitem(vars(execution), "_check_mesh_grant", grant)
    monkeypatch.setattr(execution, "load_pc_delegation", delegation)
    monkeypatch.setitem(vars(execution), "_append_lane_notice", notice)
    monkeypatch.setattr(read_return_routes, "_engine_pc_files_target", target)
    recorder = _McpRecordingTransport()
    bridge = B62EngineOrchestrationBridge(
        client=PadiemAiEngineClient(transport=recorder, app_id="padiem-chat",
                                    caller_id="padiem-chat", credential="fixture" * 8),
        store=object(),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(
        orchestration_bridge=bridge, history_store=_McpHistory())))
    return request, recorder


def _mcp_target(roots):
    async def target(*args, **kwargs):
        return {"authorized": True, "roots": roots}, None

    return target


async def test_registered_folder_read_failure_refuses_and_is_logged(monkeypatch, caplog):
    async def broken(*args, **kwargs):
        raise RuntimeError(SECRET)

    request, recorder = _mcp_harness(monkeypatch, target=broken)
    with caplog.at_level(logging.WARNING, logger=execution.__name__):
        result = await execution.execute_mcp_pc_tool(
            request, MCP_PRINCIPAL, "pc_read", {"path": "Documents/a.txt"})
    expected = execution._outside_registered_roots_answer([])
    assert result["status"] == "failed"
    assert result["code"] == expected["code"] == "pc_path_outside_registered_roots"
    assert result["answer"] == expected["answer"]
    assert result["folders"] == []
    assert recorder.calls == []
    entry = _only_entry(caplog, execution.__name__, event="mcp_gateway_execution",
                        stage="registered_pc_folders", exception="RuntimeError")
    assert entry["at"].endswith(":broken")


async def test_registered_folder_read_success_sends_the_inside_path(monkeypatch, caplog):
    request, recorder = _mcp_harness(monkeypatch, target=_mcp_target(MCP_ROOTS))
    with caplog.at_level(logging.WARNING, logger=execution.__name__):
        result = await execution.execute_mcp_pc_tool(
            request, MCP_PRINCIPAL, "pc_list", {"path": "D:\\work\\docs"})
    assert result["status"] == "completed"
    assert len(recorder.calls) == 1
    sent = json.loads(recorder.calls[0]["body"])
    assert sent["pc_gateway"]["arguments"]["path"] == "Work/docs"
    assert _records(caplog, execution.__name__) == []


async def test_unregistered_folder_is_refused_as_before(monkeypatch, caplog):
    request, recorder = _mcp_harness(monkeypatch, target=_mcp_target(MCP_ROOTS))
    with caplog.at_level(logging.WARNING, logger=execution.__name__):
        result = await execution.execute_mcp_pc_tool(
            request, MCP_PRINCIPAL, "pc_list", {"path": "C:\\other"})
    folders = [{"name": "Work", "path": "D:/work"}]
    expected = execution._outside_registered_roots_answer(folders)
    assert result["status"] == "failed"
    assert result["code"] == expected["code"] == "pc_path_outside_registered_roots"
    assert result["answer"] == expected["answer"]
    assert result["folders"] == folders
    assert recorder.calls == []
    assert _records(caplog, execution.__name__) == []
