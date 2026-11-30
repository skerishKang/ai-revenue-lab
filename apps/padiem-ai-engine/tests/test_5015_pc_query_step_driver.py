import asyncio
from types import SimpleNamespace

import pytest
from kagent.pc_remote_tools import REMOTE_TOOL_IDS, REMOTE_CANONICAL_IDS
from kagent.pc_browser_tools import BROWSER_TOOL_IDS, BROWSER_CANONICAL_IDS

from app.claw_pc_query_step_driver import (
    CHAT_APP_ID,
    CHAT_ENGINE_PC_DRIVE_URL,
    CHAT_PC_QUERY_AGENT_ID,
    CLAW_APP_ID,
    CLAW_ENGINE_PC_DRIVE_URL,
    PC_DRIVES_CANONICAL_TOOL_ID,
    PC_DRIVES_TOOL_ID,
    PC_DELETE_FILE_CANONICAL_TOOL_ID,
    PC_LIST_FILES_CANONICAL_TOOL_ID,
    PC_MOVE_FILE_CANONICAL_TOOL_ID,
    PC_LIST_FILES_SCOPE,
    PC_LIST_FILES_TOOL_ID,
    PC_DELETE_FILE_SCOPE,
    PC_DELETE_FILE_TOOL_ID,
    PC_MOVE_FILE_SCOPE,
    PC_MOVE_FILE_TOOL_ID,
    PC_WRITE_FILE_CANONICAL_TOOL_ID,
    PC_EDIT_FILE_CANONICAL_TOOL_ID,
    PC_WRITE_FILE_SCOPE,
    PC_WRITE_FILE_TOOL_ID,
    PC_EDIT_FILE_TOOL_ID,
    PC_QUERY_SCOPE,
    PC_READ_CHUNK_CANONICAL_TOOL_ID,
    PC_MKDIR_CANONICAL_TOOL_ID,
    PC_MKDIR_TOOL_ID,
    PC_READ_CHUNK_SCOPE,
    PC_READ_CHUNK_TOOL_ID,
    PC_READ_FILE_CANONICAL_TOOL_ID,
    PC_READ_FILE_SCOPE,
    PC_READ_FILE_TOOL_ID,
    PC_SEARCH_CONTENT_CANONICAL_TOOL_ID,
    PC_SEARCH_CONTENT_TOOL_ID,
    PC_SEARCH_FILES_CANONICAL_TOOL_ID,
    PC_SEARCH_FILES_SCOPE,
    PC_SEARCH_FILES_TOOL_ID,
    PC_SEARCH_CONTENT_SCOPE,
    StructuredPCQueryStepDriver,
    PCQueryStepError,
    build_chat_pc_query_tool_binding,
    build_claw_pc_query_tool_binding,
)
from padiem_ai_core.agent_runtime import AgentStepContext
from padiem_ai_core.tool_runtime import ToolInvocation
from padiem_ai_core.tool_runtime import ToolExecutionResult
from padiem_ai_core.contracts import ToolEvent, RunStatus


def test_stream_owner_binding_is_exact_and_narrow():
    """#5015: only the canonical PC-query plan may carry a stream owner."""
    from types import SimpleNamespace

    from app.orchestration_service import _pc_query_stream_owner

    plan = SimpleNamespace(agent_id="agent:padiem:claw-pc-query@1")
    request = SimpleNamespace(
        agent_plan=plan,
        subject_id="sub_" + "a" * 32,
        execution_request=SimpleNamespace(session_id="run_5015"),
        tool_arguments=None,
    )
    assert _pc_query_stream_owner("b54-padiem-claw", request) == (
        "sub_" + "a" * 32, "run_5015", "b54-padiem-claw", None,
    )

    # A different plan, product, or missing identity never receives an owner.
    for app_id, override in (
        ("b54-padiem-claw", {"agent_plan": SimpleNamespace(agent_id="agent:padiem:claw-desktop@1")}),
        ("other-app", {}),
        ("b54-padiem-claw", {"subject_id": None}),
        ("b54-padiem-claw", {"execution_request": SimpleNamespace(session_id=None)}),
    ):
        candidate = SimpleNamespace(**{**vars(request), **override})
        assert _pc_query_stream_owner(app_id, candidate) is None


def test_model_selects_drive_tool_as_first_step_then_sees_result():
    seen = []

    async def select_step(*, context, compiled_profile, observations):
        seen.append(observations)
        if not observations:
            return {"action": "tool", "tool_id": PC_DRIVES_TOOL_ID, "arguments": {}}
        return {"action": "complete", "answer": "실행 계정에서 C: 드라이브를 확인했습니다."}

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    context = AgentStepContext.with_results(run_id="run_5015", step_index=1, input_text="내 PC 드라이브 목록을 알려줘", results=())
    decision = asyncio.run(driver.next_step(context, object()))
    assert decision.invocation == ToolInvocation(tool_id=PC_DRIVES_TOOL_ID, arguments={})
    result = ToolExecutionResult(tool_id=PC_DRIVES_TOOL_ID,
        output={"output": "drive inventory observed", "exit_code": None},
        event=ToolEvent(tool_id=PC_DRIVES_TOOL_ID, status=RunStatus.COMPLETED))
    context2 = AgentStepContext.with_results(run_id="run_5015", step_index=2, input_text="내 PC 드라이브 목록을 알려줘", results=(result,))
    final = asyncio.run(driver.next_step(context2, object()))
    assert final.answer == "실행 계정에서 C: 드라이브를 확인했습니다."
    assert seen[1][0]["output"]["output"] == "drive inventory observed"


def test_model_cannot_select_unauthorized_tool():
    async def select_step(**kwargs):
        return {"action": "tool", "tool_id": "claw.desktop.click", "arguments": {}}

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    context = AgentStepContext.with_results(run_id="run_5015", step_index=1, input_text="list drives", results=())
    with pytest.raises(PCQueryStepError):
        asyncio.run(driver.next_step(context, object()))


def test_file_tool_signed_body_matches_the_closed_server_key_sets():
    import json

    from app.claw_pc_query_step_driver import _signed_files_call

    captured: list[dict] = []

    class _Request:
        def __init__(self, url, *, method, headers, body):
            self.url = url
            self.method = method
            self.headers = headers
            self.body = body
            self.js_object = self

    class _Response:
        status = 200

        async def text(self):
            return '{"ok":true}'

    class _Service:
        async def fetch(self, request):
            captured.append(json.loads(request.body))
            return _Response()

    owner = ("sub_" + "a" * 32, "run_1", "b54-padiem-claw", "device-1")
    secret = "s" * 32
    asyncio.run(_signed_files_call(
        service=_Service(), request_factory=_Request, secret=secret,
        owner=owner, mode="command_status", payload={"dispatch_id": "dsp_1"},
    ))
    assert set(captured[0]) == {
        "subject_id", "run_id", "dispatch_id", "mode",
    }
    asyncio.run(_signed_files_call(
        service=_Service(), request_factory=_Request, secret=secret,
        owner=owner, mode="dispatch",
        payload={"op": "list", "path": ".", "tool_call_ref": "call-1"},
    ))
    assert set(captured[1]) == {
        "subject_id", "run_id", "device_id", "op", "path",
        "tool_call_ref", "mode",
    }


def test_model_lists_then_reads_the_selected_file_in_one_run():
    """#4976: the listing result is the next step's file-selection input."""
    import json

    seen = []

    async def select_step(*, context, compiled_profile, observations):
        seen.append(observations)
        if not observations:
            return {
                "action": "tool", "tool_id": PC_LIST_FILES_TOOL_ID,
                "arguments": {"path": ".", "intent": "read"},
            }
        if len(observations) == 1:
            listed = observations[0]["output"]
            target = listed["items"][0]["path"]
            return {
                "action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
                "arguments": {"path": target},
            }
        return {
            "action": "complete",
            "answer": "읽은 내용: " + observations[-1]["output"]["content"],
        }

    # #5573/#5574: the Chat lane ships the trusted list+read ceiling for every
    # PC files turn; the model's explicit read intent opens the per-turn gate.
    driver = StructuredPCQueryStepDriver(
        select_step=select_step,
        allowed_tool_ids=frozenset({PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID}),
    )
    first = asyncio.run(driver.next_step(
        AgentStepContext.with_results(run_id="run_5015", step_index=1,
                         input_text="폴더 목록을 보고 TXT를 읽어줘", results=()),
        object(),
    ))
    assert first.invocation == ToolInvocation(
        tool_id=PC_LIST_FILES_TOOL_ID, arguments={"path": "."},
    )

    list_result = ToolExecutionResult(
        tool_id=PC_LIST_FILES_TOOL_ID,
        output={
            "ok": True, "path": ".", "offset": 0, "total": 1, "has_more": False,
            "truncated": False, "entry_count": 1,
            "items": [{"name": "notes.txt", "type": "file", "size": 19,
                       "modified": "2026-10-19T09:00:00Z", "path": "notes.txt"}],
        },
        event=ToolEvent(tool_id=PC_LIST_FILES_TOOL_ID, status=RunStatus.COMPLETED),
    )
    second = asyncio.run(driver.next_step(
        AgentStepContext.with_results(run_id="run_5015", step_index=2,
                         input_text="폴더 목록을 보고 TXT를 읽어줘", results=(list_result,)),
        object(),
    ))
    assert second.invocation == ToolInvocation(
        tool_id=PC_READ_FILE_TOOL_ID, arguments={"path": "notes.txt"},
    )

    read_result = ToolExecutionResult(
        tool_id=PC_READ_FILE_TOOL_ID,
        output={"content": "PADIEM TEST CONTENT", "content_bytes": 19},
        event=ToolEvent(tool_id=PC_READ_FILE_TOOL_ID, status=RunStatus.COMPLETED),
    )
    final = asyncio.run(driver.next_step(
        AgentStepContext.with_results(run_id="run_5015", step_index=3,
                         input_text="폴더 목록을 보고 TXT를 읽어줘", results=(list_result, read_result)),
        object(),
    ))
    assert final.answer == "읽은 내용: PADIEM TEST CONTENT"
    assert len(seen) == 3


def test_file_tool_arguments_are_closed():
    async def select_step(**kwargs):
        return {
            "action": "tool", "tool_id": PC_READ_FILE_TOOL_ID,
            "arguments": {"path": "notes.txt", "command": "whoami"},
        }

    driver = StructuredPCQueryStepDriver(select_step=select_step)
    context = AgentStepContext.with_results(
        run_id="run_5015", step_index=1, input_text="read", results=())
    with pytest.raises(PCQueryStepError):
        asyncio.run(driver.next_step(context, object()))


def test_drive_binding_registers_core_toolruntime_contract():
    binding = build_claw_pc_query_tool_binding(
        service=object(), request_factory=lambda *args, **kwargs: None, secret="s" * 32,
    )
    assert set(binding.registry.canonical_tool_ids) == {
        PC_DRIVES_CANONICAL_TOOL_ID,
        PC_LIST_FILES_CANONICAL_TOOL_ID,
        PC_READ_FILE_CANONICAL_TOOL_ID,
        PC_WRITE_FILE_CANONICAL_TOOL_ID,
        PC_EDIT_FILE_CANONICAL_TOOL_ID,
        PC_MOVE_FILE_CANONICAL_TOOL_ID,
        PC_DELETE_FILE_CANONICAL_TOOL_ID,
        PC_SEARCH_FILES_CANONICAL_TOOL_ID,
        PC_SEARCH_CONTENT_CANONICAL_TOOL_ID,
        PC_READ_CHUNK_CANONICAL_TOOL_ID,
        PC_MKDIR_CANONICAL_TOOL_ID,
    } | set(REMOTE_CANONICAL_IDS.values()) | set(BROWSER_CANONICAL_IDS.values())
    assert set(binding.tool_runtime.registered_tool_ids) == {
        PC_DRIVES_TOOL_ID, PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID,
        PC_WRITE_FILE_TOOL_ID, PC_MOVE_FILE_TOOL_ID, PC_DELETE_FILE_TOOL_ID,
        PC_EDIT_FILE_TOOL_ID, PC_MKDIR_TOOL_ID,
        PC_SEARCH_FILES_TOOL_ID, PC_SEARCH_CONTENT_TOOL_ID, PC_READ_CHUNK_TOOL_ID,
    } | REMOTE_TOOL_IDS | BROWSER_TOOL_IDS


def test_chat_binding_shares_contract_under_chat_product_only():
    claw = build_claw_pc_query_tool_binding(
        service=object(), request_factory=lambda *args, **kwargs: None, secret="s" * 32,
    )
    chat = build_chat_pc_query_tool_binding(
        service=object(), request_factory=lambda *args, **kwargs: None, secret="s" * 32,
    )
    # Same shared tool contract: identical canonical/runtime ids and scopes.
    assert set(chat.registry.canonical_tool_ids) == set(claw.registry.canonical_tool_ids) == {
        PC_DRIVES_CANONICAL_TOOL_ID,
        PC_LIST_FILES_CANONICAL_TOOL_ID,
        PC_READ_FILE_CANONICAL_TOOL_ID,
        PC_WRITE_FILE_CANONICAL_TOOL_ID,
        PC_EDIT_FILE_CANONICAL_TOOL_ID,
        PC_MOVE_FILE_CANONICAL_TOOL_ID,
        PC_DELETE_FILE_CANONICAL_TOOL_ID,
        PC_SEARCH_FILES_CANONICAL_TOOL_ID,
        PC_SEARCH_CONTENT_CANONICAL_TOOL_ID,
        PC_READ_CHUNK_CANONICAL_TOOL_ID,
        PC_MKDIR_CANONICAL_TOOL_ID,
    } | set(REMOTE_CANONICAL_IDS.values()) | set(BROWSER_CANONICAL_IDS.values())
    assert set(chat.tool_runtime.registered_tool_ids) == set(claw.tool_runtime.registered_tool_ids) == {
        PC_DRIVES_TOOL_ID, PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID,
        PC_WRITE_FILE_TOOL_ID, PC_MOVE_FILE_TOOL_ID, PC_DELETE_FILE_TOOL_ID,
        PC_EDIT_FILE_TOOL_ID, PC_MKDIR_TOOL_ID,
        PC_SEARCH_FILES_TOOL_ID, PC_SEARCH_CONTENT_TOOL_ID, PC_READ_CHUNK_TOOL_ID,
    } | REMOTE_TOOL_IDS | BROWSER_TOOL_IDS
    # Distinct product authority: Chat binding never carries the Claw app or
    # agent identity, and Claw never carries the Chat one.
    assert chat.app_id == CHAT_APP_ID == "padiem-chat"
    assert claw.app_id == CLAW_APP_ID
    assert set(chat.authorities) == {CHAT_PC_QUERY_AGENT_ID}
    assert set(claw.authorities) != {CHAT_PC_QUERY_AGENT_ID}
    chat_auth = chat.authorities[CHAT_PC_QUERY_AGENT_ID].authorization
    assert chat_auth.app_id == CHAT_APP_ID
    assert chat_auth.granted_auth_scopes == (
        PC_QUERY_SCOPE, PC_LIST_FILES_SCOPE, PC_READ_FILE_SCOPE,
        PC_WRITE_FILE_SCOPE, PC_MOVE_FILE_SCOPE, PC_DELETE_FILE_SCOPE,
        PC_EDIT_FILE_TOOL_ID,
        # #7603: the folder tool is admitted by id, like every file tool whose
        # scope string is its own tool id; it is still only reachable under the
        # files_write ceiling.
        PC_MKDIR_TOOL_ID,
        PC_SEARCH_FILES_SCOPE, PC_SEARCH_CONTENT_SCOPE,
        PC_READ_CHUNK_SCOPE,
    ) + tuple(sorted(REMOTE_TOOL_IDS | BROWSER_TOOL_IDS))
    assert CLAW_ENGINE_PC_DRIVE_URL != CHAT_ENGINE_PC_DRIVE_URL
    assert CHAT_ENGINE_PC_DRIVE_URL.endswith("/internal/chat/engine-pc-drive")


def test_streaming_lane_composes_the_pc_query_step_driver(monkeypatch):
    """#5015: the live stream lane must set the PC query step driver.

    Without it the Core plan-backed driver injects a ``query`` argument the
    drive tool schema rejects, so the tool call fails with
    ``invalid_tool_arguments`` before any Mesh dispatch.
    """
    import json
    from unittest.mock import patch

    import app.orchestration_service as service_module
    from app.orchestration_service import (
        ORCHESTRATION_STREAM_PATH,
        OrchestrationEngineService,
    )
    from padiem_ai_core.orchestration_events import (
        OrchestrationEvent,
        OrchestrationEventKind,
    )

    sentinel = object()
    captured = {}

    def factory(model_id, model_policy, task_type, optimize_for, tool_arguments=None):
        captured["model_id"] = model_id
        captured["tool_arguments"] = tool_arguments
        return sentinel

    class FakeRunner:
        def __init__(self, *, runtime, idempotency, event_sink):
            self._sink = event_sink

        async def run(self, request):
            captured["request"] = request
            self._sink(OrchestrationEvent(
                event_id="evt_stream_pc_1",
                run_id=request.execution_request.session_id,
                trace_id=request.context.trace_id,
                app_id=request.app_id,
                kind=OrchestrationEventKind.RUN_STARTED,
                sequence=1,
                timestamp_iso="2026-10-19T00:00:00Z",
            ))

    payload = {
        "app_id": "b54-padiem-claw",
        "agent": {
            "id": "agent:padiem:orchestrator_1",
            "title": "Orchestrator",
            "description": "Orchestrates execution",
            "system_instruction": "Execute tasks",
            "task_type": "general",
            "optimize_for": "balanced",
            "max_tokens": 2048,
            "model_policy": {
                "model": "google/gemini-3.5-flash-lite",
                "max_retries": 0,
                "product_tier": "plus",
            },
        },
        "messages": [{"role": "user", "content": "내 PC에 어떤 드라이브가 있어?"}],
        "trace_id": "tr_orch_test",
        "execution_context": {"trace_id": "tr_orch_test", "timeout_seconds": 15.0},
        "subject_id": "sub_" + "a" * 32,
        "session_id": "run_5015_pc_stream",
    }
    payload["agent_plan"] = {
        "agent_id": "agent:padiem:claw-pc-query@1",
        "steps": [{
            "step_id": "query_drives",
            "objective": "Query verified PC filesystem drives",
            "tool_id": "claw.pc.query_drives",
        }],
    }
    service = OrchestrationEngineService(
        runtime_factory=lambda app_id: object(),
        b14_service_bound=True,
        pc_query_step_driver_factory=factory,
    )
    with patch.object(service_module, "OrchestrationRunner", FakeRunner):
        prepared = asyncio.run(service.prepare_stream(
            method="POST",
            path=ORCHESTRATION_STREAM_PATH,
            content_type="application/json",
            body=json.dumps(payload).encode("utf-8"),
        ))
    assert prepared.__class__.__name__ == "PreparedOrchestrationStream"
    assert captured["model_id"] == "google/gemini-3.5-flash-lite"
    assert captured["request"].agent_step_driver is sentinel


# ── #5015: the verified target travels with the trusted plan ────────────────


def test_plan_target_is_injected_into_the_selected_tool():
    async def select_step(**kwargs):
        return {"action": "tool", "tool_id": PC_DRIVES_TOOL_ID, "arguments": {}}

    driver = StructuredPCQueryStepDriver(
        select_step=select_step, static_arguments={"device_id": "office-pc"},
    )
    context = AgentStepContext.with_results(run_id="run_5015", step_index=1, input_text="list drives", results=())
    decision = asyncio.run(driver.next_step(context, object()))
    assert decision.invocation == ToolInvocation(
        tool_id=PC_DRIVES_TOOL_ID, arguments={"device_id": "office-pc"},
    )


def test_model_cannot_choose_or_change_the_execution_target():
    async def select_step(**kwargs):
        return {
            "action": "tool", "tool_id": PC_DRIVES_TOOL_ID,
            "arguments": {"device_id": "attacker-pc"},
        }

    driver = StructuredPCQueryStepDriver(
        select_step=select_step, static_arguments={"device_id": "office-pc"},
    )
    context = AgentStepContext.with_results(run_id="run_5015", step_index=1, input_text="list drives", results=())
    with pytest.raises(PCQueryStepError):
        asyncio.run(driver.next_step(context, object()))


def test_plan_target_rejects_other_arguments():
    from app.claw_pc_query_step_driver import _plan_step_arguments

    assert _plan_step_arguments(
        {"query_drives": {"device_id": "office-pc"}}, "query_drives",
    ) == {"device_id": "office-pc"}
    assert _plan_step_arguments(None, "query_drives") == {}
    with pytest.raises(PCQueryStepError):
        _plan_step_arguments({"query_drives": {"device_id": "pc", "run_id": "x"}}, "query_drives")


def test_signed_dispatch_body_carries_the_same_target():
    import json

    from app.claw_pc_query_step_driver import _signed_chat_call

    class FakeResponse:
        status = 200

        async def text(self):
            return json.dumps({"ok": True, "dispatch": {}})

    class FakeService:
        def __init__(self):
            self.bodies = []

        async def fetch(self, js_object):
            self.bodies.append(js_object["body"])
            return FakeResponse()

    service = FakeService()
    asyncio.run(_signed_chat_call(
        service=service,
        request_factory=lambda url, **kwargs: SimpleNamespace(js_object={"body": kwargs["body"]}),
        secret="s" * 32, subject_id="sub_" + "a" * 32, run_id="run_5015",
        mode="dispatch", device_id="office-pc",
    ))
    body = json.loads(service.bodies[0])
    assert body["device_id"] == "office-pc"
    assert body["subject_id"] == "sub_" + "a" * 32
    assert body["run_id"] == "run_5015"


def test_handler_refuses_a_dispatch_that_resolved_another_device():
    import json

    from app.claw_pc_query_step_driver import (
        _PC_QUERY_OWNER,
        _make_query_drives_handler,
    )
    from padiem_ai_core.tool_runtime import ToolHandlerError

    class FakeResponse:
        status = 200

        async def text(self):
            return json.dumps({"ok": True, "dispatch": {
                "dispatch_id": "dsp_1", "run_id": "run_5015",
                "kind": "command", "device_id": "other-pc",
            }})

    class FakeService:
        async def fetch(self, js_object):
            return FakeResponse()

    handler = _make_query_drives_handler(
        service=FakeService(),
        request_factory=lambda url, **kwargs: SimpleNamespace(js_object={"body": kwargs["body"]}),
        secret="s" * 32, endpoint_url="https://chat.example.test/internal/claw/engine-pc-drive",
    )
    token = _PC_QUERY_OWNER.set(
        ("sub_" + "a" * 32, "run_5015", "b54-padiem-claw", "office-pc")
    )
    try:
        with pytest.raises(ToolHandlerError) as caught:
            asyncio.run(handler({"device_id": "office-pc"}))
    finally:
        _PC_QUERY_OWNER.reset(token)
    assert caught.value.code == "pc_query_target_mismatch"


def test_pc_plan_arguments_are_closed_to_the_device_property():
    from types import SimpleNamespace

    from app.orchestration_service import OrchestrationEngineService

    plan = SimpleNamespace(
        agent_id="agent:padiem:claw-pc-query@1",
        steps=(SimpleNamespace(step_id="query_drives"),),
    )
    validate = OrchestrationEngineService._validate_pc_plan_tool_arguments
    validate(plan, {"query_drives": {"device_id": "office-pc"}})
    validate(plan, {})
    for bad in (
        {"query_drives": {"device_id": "office-pc", "run_id": "x"}},
        {"other_step": {"device_id": "office-pc"}},
        {"query_drives": {"device_id": "bad/path"}},
        {"query_drives": {"device_id": None}},
    ):
        with pytest.raises(Exception) as caught:
            validate(plan, bad)
        assert getattr(caught.value, "code", "") == "invalid_tool_arguments"
    # A non-PC plan keeps the historical argument surface.
    other = SimpleNamespace(agent_id="agent:padiem:other@1", steps=(SimpleNamespace(step_id="s"),))
    validate(other, {"s": {"query": "x"}})


def _selected_pc_test_plan(agent_id, kind):
    from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep

    if kind == "drive":
        steps = (AgentPlanStep(
            step_id="query_drives", objective="Query verified drives",
            tool_id=PC_DRIVES_TOOL_ID,
        ),)
    else:
        steps = (
            AgentPlanStep(
                step_id="list_files", objective="List approved folder",
                tool_id=PC_LIST_FILES_TOOL_ID,
            ),
            AgentPlanStep(
                step_id="read_file", objective="Read selected UTF-8 file",
                tool_id=PC_READ_FILE_TOOL_ID,
            ),
        )
    return AgentPlan(agent_id=agent_id, steps=steps)


@pytest.mark.parametrize("app_id,agent_id,binding_builder", (
    (CLAW_APP_ID, "agent:padiem:claw-pc-query@1", build_claw_pc_query_tool_binding),
    (CHAT_APP_ID, CHAT_PC_QUERY_AGENT_ID, build_chat_pc_query_tool_binding),
))
@pytest.mark.parametrize("kind,target_key", (("drive", "query_drives"), ("files", "files")))
def test_selected_target_survives_engine_tool_attachment_and_owner_binding(
    app_id, agent_id, binding_builder, kind, target_key,
):
    """A selected file loop must not be rejected as an unknown plan step."""
    from app.orchestration_service import (
        OrchestrationEngineService, _pc_query_stream_owner,
    )

    binding = binding_builder(
        service=object(), request_factory=lambda *args, **kwargs: None, secret="s" * 32,
    )
    service = OrchestrationEngineService(
        runtime_factory=lambda app: object(), b14_service_bound=True,
        tool_binding_resolver=lambda app: binding,
    )
    plan = _selected_pc_test_plan(agent_id, kind)
    arguments = {target_key: {"device_id": "office-pc"}}
    attached = service._tool_request_kwargs(
        app_id=app_id, plan=plan, raw_tool_arguments=arguments,
    )
    assert attached["tool_arguments"] == arguments
    assert attached["tool_runtime"] is binding.tool_runtime
    request = SimpleNamespace(
        agent_plan=plan, subject_id="sub_" + "a" * 32,
        execution_request=SimpleNamespace(session_id="run_selected_pc"),
        tool_arguments=attached["tool_arguments"],
    )
    assert _pc_query_stream_owner(app_id, request) == (
        "sub_" + "a" * 32, "run_selected_pc", app_id, "office-pc",
    )
    # The unselected contract remains available.
    assert service._tool_request_kwargs(
        app_id=app_id, plan=plan, raw_tool_arguments=None,
    )["tool_arguments"] == {}


@pytest.mark.parametrize("kind,target_key,wrong_key", (
    ("drive", "query_drives", "files"),
    ("files", "files", "list_files"),
))
def test_selected_pc_hint_validation_stays_closed(kind, target_key, wrong_key):
    from app.orchestration_service import OrchestrationEngineService
    from app.service import ServiceContractError

    plan = _selected_pc_test_plan("agent:padiem:claw-pc-query@1", kind)
    validate = OrchestrationEngineService._validate_pc_plan_tool_arguments
    cases = [
        {target_key: {}},
        {wrong_key: {"device_id": "office-pc"}},
        {target_key: {"device_id": "office-pc", "command": "whoami"}},
        {target_key: {"device_id": "office-pc"}, "other": {"device_id": "office-pc"}},
    ]
    cases.extend(
        {target_key: {"device_id": value}}
        for value in (None, True, "", "bad/path", "bad pc", "pc\nother", "x" * 129)
    )
    for arguments in cases:
        with pytest.raises(ServiceContractError) as caught:
            validate(plan, arguments)
        assert caught.value.code == "invalid_tool_arguments"


def test_files_target_alias_cannot_authorize_a_different_pc_plan():
    from app.orchestration_service import OrchestrationEngineService
    from app.service import ServiceContractError
    from padiem_ai_core.agent_planner import AgentPlan, AgentPlanStep

    plan = AgentPlan(
        agent_id="agent:padiem:claw-pc-query@1",
        steps=(AgentPlanStep(
            step_id="other", objective="Different plan",
            tool_id=PC_LIST_FILES_TOOL_ID,
        ),),
    )
    with pytest.raises(ServiceContractError) as caught:
        OrchestrationEngineService._validate_pc_plan_tool_arguments(
            plan, {"files": {"device_id": "office-pc"}},
        )
    assert caught.value.code == "invalid_tool_arguments"


@pytest.mark.parametrize("status", [422, 503])
@pytest.mark.parametrize("upstream_code,expected_stage", (
    ("oracle_mesh_file_path_invalid", "pc_files_path_invalid"),
    ("oracle_mesh_file_call_invalid", "pc_files_call_invalid"),
    ("oracle_mesh_device_directory_unavailable", "pc_files_owner_unavailable"),
    ("canonical_session_required", "pc_files_owner_unavailable"),
    # 2026-11-09 workspace seam contract (test_261109_pc_dispatch_workspace_seam
    # pins the producing side): this exact wire code is what Chat's dispatch
    # staging refuses with, and it must keep collapsing to the one reviewed
    # bounded stage here.
    ("oracle_mesh_workspace_unavailable", "pc_files_workspace_unavailable"),
    ("PRIVATE_DOWNSTREAM_ERROR_FROM_UNTRUSTED_SOURCE", "pc_files_denied"),
))
def test_signed_pc_files_callback_retains_only_reviewed_failure_stage(
    upstream_code, expected_stage, capsys, status,
):
    """No command replay, error-message disclosure or generic tool_failed."""
    import json
    from app.claw_pc_query_step_driver import _signed_files_call
    from padiem_ai_core.tool_runtime import ToolHandlerError

    class DeniedResponse:

        async def text(self):
            return json.dumps({
                "ok": False,
                "error": {
                    "code": upstream_code,
                    "message": "PRIVATE_PATH_AND_CUSTOMER_CONTENT_MUST_NOT_LEAK",
                },
            })

    class DeniedService:
        def __init__(self):
            self.calls = 0

        async def fetch(self, js_object):
            self.calls += 1
            response = DeniedResponse()
            response.status = status
            return response

    service = DeniedService()
    with pytest.raises(ToolHandlerError) as caught:
        asyncio.run(_signed_files_call(
            service=service,
            request_factory=lambda url, **kwargs: SimpleNamespace(
                js_object={"body": kwargs["body"]},
            ),
            secret="s" * 32,
            owner=("sub_" + "a" * 32, "run_5015", "b54-padiem-claw", "office-pc"),
            mode="dispatch",
            payload={"op": "read", "path": "sample.txt", "tool_call_ref": "run_5015:read:abc"},
        ))
    assert caught.value.code == expected_stage
    assert service.calls == 1
    log = capsys.readouterr().out
    assert "stage=" + expected_stage in log
    expected_code = upstream_code if not upstream_code.startswith("PRIVATE_") else "unavailable"
    assert f"status={status} code={expected_code}" in log
    assert "PRIVATE_" not in log
    assert "sample.txt" not in log



@pytest.mark.parametrize("kind", ["drive", "files"])
@pytest.mark.parametrize("code", ["oracle_mesh_run_unavailable", "private value\nSECRET", {"secret": "SECRET"}, None])
def test_pc_callbacks_log_only_bounded_refusal_code(kind, code, capsys):
    import json
    from kagent.pc_query_adapter import signed_chat_call
    from app.claw_pc_query_step_driver import _signed_files_call
    from padiem_ai_core.tool_runtime import ToolHandlerError

    class Response:
        status = 503
        async def text(self):
            return json.dumps({"ok": "SECRET", "error": {"code": code, "message": "SECRET"}})

    class Service:
        async def fetch(self, request):
            return Response()

    kwargs = dict(service=Service(), secret="s" * 32,
                  request_factory=lambda *a, **kw: SimpleNamespace(js_object=None), mode="dispatch")
    with pytest.raises(ToolHandlerError):
        if kind == "drive":
            asyncio.run(signed_chat_call(**kwargs, subject_id="subject", run_id="run"))
        else:
            asyncio.run(_signed_files_call(**kwargs, owner=("subject", "run", CHAT_APP_ID, None),
                                          payload={"op": "list", "path": ".", "tool_call_ref": "call"}))
    log = capsys.readouterr().out
    expected = code if code == "oracle_mesh_run_unavailable" else "unavailable"
    assert f"status=503 code={expected}" in log
    assert "SECRET" not in log and "private value" not in log


def test_external_drive_plan_is_admitted_once_without_a_model_plan():
    from padiem_ai_core.tool_runtime import ToolAuthorizationContext
    observed = []
    recorded = []

    async def select_step(**kwargs):
        observed.append(dict(driver.scope_state["claim"]))
        if len(observed) == 1:
            return {"plan": "files", "action": "tool", "tool_id": PC_DRIVES_TOOL_ID, "arguments": {}}
        return {"plan": "files", "action": "complete", "answer": "done"}

    async def record_scope():
        recorded.append(dict(driver.scope_state["claim"]))

    driver = StructuredPCQueryStepDriver(
        select_step=select_step, allowed_tool_ids=frozenset({PC_DRIVES_TOOL_ID}),
        record_scope=record_scope,
    )
    driver.configure_request_scope(
        ToolAuthorizationContext(app_id=CLAW_APP_ID, agent_id="pc-test",
            granted_auth_scopes=(PC_QUERY_SCOPE,),
            externally_authorized_tools=frozenset({PC_DRIVES_TOOL_ID})),
        declared_plan="query_drives",
    )
    context = AgentStepContext.with_results(
        run_id="run_declared_drive", step_index=1, input_text="drives", results=(),
    )
    first = asyncio.run(driver.next_step(context, object()))
    final = asyncio.run(driver.next_step(context, object()))
    assert first.invocation.tool_id == PC_DRIVES_TOOL_ID and final.answer == "done"
    assert len(recorded) == 1 and len(observed) == 2
    assert all(c["requested"] == c["admitted"] == "query_drives" for c in observed)
    assert all(c["ops"] == ["drives"] for c in observed)


@pytest.mark.parametrize("argument_form", ["none", "missing", "empty_string", "empty_object"])
def test_live_drive_step_normalizes_argumentless_decisions_and_keeps_plan_target(argument_form):
    import json
    from app.claw_pc_query_step_driver import build_live_pc_query_driver, _plan_step_arguments

    decision = {"action": "tool", "tool_id": PC_DRIVES_TOOL_ID}
    raw = {"none": None, "missing": None, "empty_string": "", "empty_object": {}}[argument_form]
    if argument_form != "missing":
        decision["arguments"] = raw

    class Model:
        async def execute(self, request):
            return SimpleNamespace(answer=json.dumps(decision))

    plan = {} if argument_form == "missing" else {"query_drives": raw}
    assert _plan_step_arguments(plan, "query_drives") == {}
    assert _plan_step_arguments({"query_drives": {"device_id": "office-pc"}}, "query_drives") == {"device_id": "office-pc"}
    driver = build_live_pc_query_driver(
        b14_client=Model(), model_id="test/route", model_policy={},
        task_type=None, optimize_for=None,
        tool_arguments={"query_drives": {"device_id": "office-pc"}})
    context = AgentStepContext.with_results(run_id="run_arguments", step_index=1, input_text="drive inventory", results=())
    result = asyncio.run(driver.next_step(context, object()))
    assert result.invocation == ToolInvocation(
        tool_id=PC_DRIVES_TOOL_ID, arguments={"device_id": "office-pc"})
