"""#10585: which Engine dispatches carry the completion rules, read from what the model is sent.

The Engine services and the Core runtimes are the real ones; only the model side is a fake.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from padiem_ai_core import B14ExecutionResult, ExecutionRuntime, GroundedResearchRuntime, MockWebProvider
from padiem_ai_core import StreamingExecutionRuntime
from padiem_ai_core.b14_execution import B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent, B14StreamToolCall
from padiem_ai_core.dispatch_preinstruction import COMPLETION_RULES, PREINSTRUCTION_VERSION

from app.orchestration_service import ORCHESTRATION_STREAM_PATH, OrchestrationEngineService
from app.service import EngineService
from app.streaming_service import STREAM_PATH, StreamingEngineService
from app.web_research_service import WebResearchEngineService

MODEL = "testowner/example-model.v1"


class ModelSide:
    def __init__(self, answer="답", tool=None) -> None:
        self.answer, self.tool = answer, tool
        self.calls: list = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer=self.answer)

    async def stream(self, request):
        self.calls.append(request)
        route = B14RouteMetadata(selected_provider="test", selected_model=MODEL)
        if self.tool is not None:
            yield B14StreamEvent(tool_call=B14StreamToolCall(id="call_1", name=self.tool, arguments={"bad": 1}), route=route)
        else:
            yield B14StreamEvent(delta_content=self.answer, route=route)
        yield B14StreamEvent(done=True, finish_reason="tool_calls" if self.tool else "stop", route=route)


def payload(app_id: str, **extra) -> dict:
    return {
        "app_id": app_id,
        "agent": {
            "id": "agent-1", "title": "Agent", "description": "Agent", "system_instruction": "Answer.",
            "task_type": "korean", "optimize_for": "korean", "max_tokens": 512,
            "model_policy": {"model": MODEL}},
        "messages": [{"role": "user", "content": "생령이 무슨 뜻이야?"}], "trace_id": "trace-1", **extra}


def rules(side: ModelSide) -> list[list[int]]:
    found = []
    for request in side.calls:
        [text] = [item["content"] for item in request.to_payload()["messages"] if item["role"] == "system"]
        assert text.count(PREINSTRUCTION_VERSION) == 1
        found.append([text.count(rule) for rule in COMPLETION_RULES])
    return found


def runtime(side):
    return lambda app_id: ExecutionRuntime(app_id=app_id, b14_client=side)


# b61은 북AI, b54-padiem-claw는 Claw의 요약·답장·견적 초안이 쓰는 이름이다.
@pytest.mark.parametrize("app_id", ["b61", "b54-padiem-claw"])
def test_a_whole_answer_carries_no_rules(app_id):
    side = ModelSide()
    service = EngineService(runtime_factory=runtime(side), b14_service_bound=True)
    assert asyncio.run(service.execute_payload(payload(app_id))).status_code == 200
    assert rules(side) == [[0, 0, 0]]


async def _drain(service, path, body, **options):
    prepared = await service.prepare(method="POST", path=path, content_type="application/json",
                                     body=json.dumps(body).encode())
    return [json.loads(line) async for line in service.iter_ndjson(prepared)]


@pytest.mark.parametrize("app_id", ["b61", "b54-padiem-claw"])
def test_a_streamed_answer_carries_no_rules(app_id):
    side = ModelSide()
    service = StreamingEngineService(
        runtime_factory=lambda name: StreamingExecutionRuntime(app_id=name, b14_stream_client=side),
        b14_service_bound=True)
    lines = asyncio.run(_drain(service, STREAM_PATH, payload(app_id)))
    assert lines[-1]["event"]["answer"] == "답"
    assert rules(side) == [[0, 0, 0]]


def orchestrated(side, body, *, whole=None) -> None:
    async def capable(_model):
        return True

    async def scenario():
        service = OrchestrationEngineService(
            runtime_factory=runtime(whole or side), b14_service_bound=True,
            pc_streaming_runtime_factory=lambda name: StreamingExecutionRuntime(app_id=name, b14_stream_client=side),
            pc_tools_capability=capable)
        prepared = await service.prepare_stream(
            method="POST", path=ORCHESTRATION_STREAM_PATH, content_type="application/json",
            body=json.dumps(body).encode())
        return [json.loads(line) async for line in service.iter_ndjson(prepared)]

    assert "orchestration" in asyncio.run(scenario())[-1]


def orchestration(app_id: str, **extra) -> dict:
    return payload(app_id, execution_context={"trace_id": "trace-1"}, **extra)


def pc_run(*scopes) -> dict:
    return orchestration("b54-padiem-claw", subject_id="sub_" + "a" * 32, session_id="run-1",
                         pc_tools={"device_id": "office-pc", "allowed_scopes": list(scopes)})


def test_a_claw_task_without_tools_carries_no_rules():
    side = ModelSide()
    orchestrated(side, orchestration("b54-padiem-claw"))
    assert rules(side) == [[0, 0, 0]]


def test_a_pc_run_that_may_only_read_carries_no_rules():
    side = ModelSide()
    orchestrated(side, pc_run("query_drives", "files_list", "files"))
    assert side.calls[0].tools and rules(side) == [[0, 0, 0]]


def test_a_pc_run_that_may_change_files_carries_each_rule_once():
    side = ModelSide()
    orchestrated(side, pc_run("files", "files_write"))
    assert side.calls[0].tools and rules(side) == [[1, 1, 1]]


def test_the_answer_after_a_refused_tool_call_keeps_the_choice_of_its_run():
    for scopes, expected in ((("files",), 0), (("files", "files_write"), 1)):
        side, whole = ModelSide(tool="files"), ModelSide()
        orchestrated(side, pc_run(*scopes), whole=whole)
        assert rules(side) == rules(whole) == [[expected] * 3]


@pytest.mark.parametrize("operation", ["search", "search_judgement"])
def test_a_web_search_carries_no_rules(operation):
    side = ModelSide(json.dumps({"needs_search": False, "query": "", "reason": "stable_knowledge"}))
    service = WebResearchEngineService(
        research_runtime_factory=lambda _app: GroundedResearchRuntime(MockWebProvider()),
        execution_runtime_factory=runtime(side), b14_service_bound=True)
    body = payload("padiem-claw", operation=operation, query="지금 날씨 어때?")
    del body["messages"]
    asyncio.run(service.research_payload(body))
    assert rules(side) == [[0, 0, 0]]
