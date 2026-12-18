"""Measured Engine PC turns reach the signed Chat internal metrics route.

The model and PC are fakes. Collector/lifecycle, signing reporter and the real
Engine turn pipeline are actual implementations; no provider, PC or external
service is contacted.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import json

import pytest

from padiem_ai_core import StreamingExecutionRuntime
from app.local_runtime import LocalServiceResponse
from app.orchestration_service import ORCHESTRATION_STREAM_PATH
from app.pc_work_metrics_reporter import ChatPcWorkMetricsReporter
from app.service import ServiceResponse
from tests.test_6460_pc_action_driver import _payload, _service
from tests.test_5574_pc_read_boundary_end_to_end import (
    DEVICE_ID, LIST_STEP, LIST_WIRE_ROWS, _FakePcEndpoint, _Request,
    _ScriptedModel,
)
from tests.test_orchestration_service import _NativePcModel

PROOF = "synthetic-metrics-end-to-end-proof-not-a-real-secret"
ANSWER = "요청한 목록을 확인했습니다."
CHAT_PATH = "/internal/chat/pc-turn-metrics"


class _ChatBinding:
    """Only the network boundary is in process; production signing stays on."""

    def __init__(self):
        self.requests = []

    async def fetch(self, request):
        self.requests.append(request)
        return LocalServiceResponse(b'{"ok":true}', status=200)


class _TruncatedListingPc(_FakePcEndpoint):
    async def fetch(self, request):
        response = await super().fetch(request)
        body = json.loads(request.body)
        if body["mode"] == "dispatch" and body["op"] == "list":
            row = self.rows[next(reversed(self.rows))]
            row["output"] = json.dumps({"ok": True, "entries": json.loads(LIST_WIRE_ROWS),
                                         "truncated": True})
            row["content_bytes"] = len(row["output"].encode())
        return response


@pytest.fixture
def chat_metrics():
    binding = _ChatBinding()
    reporter = ChatPcWorkMetricsReporter(binding, _Request, PROOF)
    return binding, reporter


def _turn_payload(route):
    payload = deepcopy(_payload([{"role": "user", "content": "이 PC 폴더의 파일 목록을 보여줘"}], write=False))
    payload["session_id"] = "chat_pcq_" + route.replace("-", "_")
    if route.startswith("native"):
        for key in ("agent_plan", "tool_arguments", "declared_plan"):
            payload.pop(key, None)
        payload["pc_tools"] = {"device_id": DEVICE_ID, "allowed_scopes": ["files"]}
    return payload


def _events(binding):
    assert all(request.url == "https://padiem-chat.internal" + CHAT_PATH
               for request in binding.requests)
    return [json.loads(request.body) for request in binding.requests]


async def _run_turn(monkeypatch, reporter, route):
    from app.pc_work_metrics import current_pc_work_metrics

    class Model(_ScriptedModel):
        async def execute(self, request):
            collector = current_pc_work_metrics()
            assert collector is not None
            result = await super().execute(request)
            result.usage = {"prompt_tokens": 100}
            return result

    pc = _TruncatedListingPc()
    complete = json.dumps({"action": "complete", "answer": ANSWER})
    model = Model([complete] if route.startswith("native") else [LIST_STEP, complete])
    service = _service(model, pc)
    service._pc_work_metrics_reporter = reporter
    payload = _turn_payload(route)
    if route.startswith("native"):
        class Native(_NativePcModel):
            async def stream(self, request):
                assert current_pc_work_metrics() is not None
                async for event in super().stream(request):
                    yield event

        native = Native("files_list")

        async def capable(_):
            return True

        service._pc_tools_capability = capable
        service._pc_streaming_runtime_factory = lambda app_id: StreamingExecutionRuntime(
            app_id=app_id, b14_stream_client=native)

    async def no_poll_delay(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_poll_delay)
    if not route.endswith("stream"):
        response = await service.orchestrate_payload(payload)
        assert response.status_code == 200, response.body
        execution = response.body["orchestration"]["execution"]
    else:
        prepared = await service.prepare_stream(
            method="POST", path=ORCHESTRATION_STREAM_PATH, content_type="application/json",
            body=json.dumps(payload).encode(), pc_progress=True)
        assert not isinstance(prepared, ServiceResponse), prepared
        events = [json.loads(line) async for line in service.iter_ndjson(prepared)]
        assert all(event.get("ok") is True for event in events), events
        execution = next(event["orchestration"]["execution"] for event in events
                         if "orchestration" in event)
    assert execution["answer"] == ANSWER
    assert execution["metadata"]["status"] == "completed"
    assert pc.ops == ["list"]
    await service.drain_pc_work_metrics()
    return pc, model


@pytest.mark.parametrize("route", ["json", "stream", "native-json", "native-stream"])
def test_real_turn_counters_reach_chat_once_without_changing_usage(chat_metrics, monkeypatch, route):
    binding, reporter = chat_metrics

    async def run():
        _, model = await _run_turn(monkeypatch, reporter, route)
        events = _events(binding)
        starts = [event for event in events if event["event"] == "start"]
        finishes = [event for event in events if event["event"] == "complete"]
        assert len(starts) == 1 and len(finishes) == 1
        done = finishes[0]
        measured = done["metrics"]
        assert starts[0]["session_ref"] == done["session_ref"] == measured["turn_id"]
        assert measured["outcome"] == "completed"
        assert measured["calls"] == measured["pc_round_trips"] == 1
        assert measured["tool_calls"]["claw.pc.list_files"]["calls"] == 1
        assert measured["truncation_count"] == 1
        assert measured["truncated_bytes"] is None
        assert measured["truncated_bytes_unknown_count"] == 1
        assert measured["timeout_count"] == 0
        assert measured["model_calls"] == len(model.prompts) + int(route.startswith("native"))
        assert measured["model_input_tokens"] == (None if route.startswith("native") else 200)
        assert measured["model_input_tokens_observed"] == 100 * len(model.prompts)
        assert measured["model_input_tokens_missing_calls"] == int(route.startswith("native"))
        assert measured["tool_result_tokens_estimated"] > 0
        assert 0 < measured["tool_result_input_ratio"] < 1
        encoded = json.dumps(events)
        assert PROOF not in encoded and LIST_WIRE_ROWS not in encoded
        assert "meshcentral-padiem-trial.txt" not in encoded

    asyncio.run(run())


def test_actual_pc_timeout_is_retained_in_chat_turn_metrics(chat_metrics, monkeypatch):
    binding, reporter = chat_metrics

    async def run():
        from app.pc_work_metrics import current_pc_work_metrics

        class TimeoutPc(_FakePcEndpoint):
            async def fetch(self, request):
                if json.loads(request.body)["mode"] == "command_status":
                    raise TimeoutError("synthetic PC transport timeout")
                return await super().fetch(request)

        class Model(_ScriptedModel):
            async def execute(self, request):
                assert current_pc_work_metrics() is not None
                return await super().execute(request)

        # No model can turn a missing PC result into a successful answer.
        # The only scripted decision dispatches the real common list handler.
        model, pc = Model([LIST_STEP]), TimeoutPc()
        service = _service(model, pc)
        service._pc_work_metrics_reporter = reporter
        payload = _turn_payload("timeout_stream")
        prepared = await service.prepare_stream(
            method="POST", path=ORCHESTRATION_STREAM_PATH, content_type="application/json",
            body=json.dumps(payload).encode(), pc_progress=True)
        assert not isinstance(prepared, ServiceResponse), prepared
        events = [json.loads(line) async for line in service.iter_ndjson(prepared)]
        assert any(event.get("ok") is False for event in events), events
        assert pc.ops == ["list"]
        await service.drain_pc_work_metrics()

        recorded = _events(binding)
        assert [event["event"] for event in recorded] == ["start", "complete"]
        failed = recorded[-1]["metrics"]
        assert failed["outcome"] == "failed"
        assert failed["calls"] == failed["pc_round_trips"] == failed["timeout_count"] == 1
        assert failed["tool_calls"]["claw.pc.list_files"]["timeout_count"] == 1
        assert failed["truncation_count"] == 0

    asyncio.run(run())
