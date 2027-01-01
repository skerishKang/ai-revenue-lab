"""A Chat write turn reads and lists only as far as the PC's own allowed scopes."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from kagent.pc_query_adapter import (
    PC_CHAT_WRITE_TOOL_IDS, PC_LIST_FILES_TOOL_ID, PC_READ_FILE_TOOL_ID,
    PC_REQUEST_SCOPE_TOOLS, PC_SEARCH_FILES_TOOL_ID,
)
from padiem_ai_core import StreamingExecutionRuntime

from app.pc_tools_turn import PcToolsTurnRuntime
from app.service import ServiceResponse
from tests.test_6460_pc_action_context_wire import _payload, _service
from tests.test_orchestration_service import _NativePcModel

WRITE_ONLY = PC_REQUEST_SCOPE_TOOLS["files_write"]
NAMES = frozenset({PC_LIST_FILES_TOOL_ID, PC_SEARCH_FILES_TOOL_ID})


@pytest.mark.parametrize("allowed,expected", [
    (["files_write"], WRITE_ONLY),
    (["files_list", "files_write"], WRITE_ONLY | NAMES),
    (["files", "files_write"], WRITE_ONLY | NAMES | {PC_READ_FILE_TOOL_ID}),
], ids=["write-only", "names", "files"])
def test_write_turn_ceiling_follows_the_allowed_scopes(monkeypatch, allowed, expected):
    ceilings = []

    class Executor:
        async def execute(self, **kwargs):
            return SimpleNamespace(
                terminal_reason=SimpleNamespace(value="completed"), answer="끝", tool_events=())

    class Driver:
        def configure_request_scope(self, *_args, **named):
            ceilings.append(named["ceiling_tool_ids"])

        def configure_action_context(self, _context):
            pass

    async def capable(_):
        return True

    monkeypatch.setattr("app.pc_tools_turn.AgentPlanExecutor", Executor)
    payload = _payload()
    payload.pop("agent_plan")
    payload.pop("tool_arguments")
    payload["pc_tools"] = {"device_id": "dev_" + "c" * 32, "allowed_scopes": allowed}
    model = _NativePcModel("files_write")
    service = _service(
        pc_tools_capability=capable,
        pc_streaming_runtime_factory=lambda app: StreamingExecutionRuntime(app_id=app, b14_stream_client=model),
    )
    service._pc_query_step_driver_factory = lambda *_args, **_named: Driver()
    built = service._orchestrate_request_from_payload(payload)
    assert not isinstance(built, ServiceResponse)
    asyncio.run(PcToolsTurnRuntime(service, payload, None).run(built[2]))
    assert ceilings[-1] == frozenset(expected)
    assert ceilings[-1] <= PC_CHAT_WRITE_TOOL_IDS
