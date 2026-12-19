"""#9672 stage 2: Core composes the shared preinstruction once, with the clock the runtime was given.

Chat used to add its own copy of the preinstruction on top of Core's, so a Chat dispatch carried it
twice. Core is the single dispatch point; a runtime built with `wall_clock` is how a product (or a
test) names the clock. Every assertion reads the system message the model side received.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone

import pytest

from padiem_ai_core.b14_execution import B14ExecutionResult, B14RouteMetadata
from padiem_ai_core.b14_streaming import B14StreamEvent
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core.dispatch_preinstruction import PREINSTRUCTION_VERSION
from padiem_ai_core.execution_runtime import ExecutionRequest, ExecutionRuntime
from padiem_ai_core.multimodal_execution_runtime import (
    MultimodalExecutionRequest,
    MultimodalExecutionRuntime,
)
from padiem_ai_core.streaming_runtime import StreamingExecutionRuntime

# A UTC instant whose Seoul date is already the next day.
SAMPLE = datetime(2026, 10, 12, 15, 0, 0, tzinfo=timezone.utc)
SAMPLE_TEXT = "2026-10-13(화) 00:00:00 KST (UTC+09:00)"
PNG = b"\x89PNG\r\n\x1a\ncore-runtime"
ROUTE = B14RouteMetadata(selected_provider="p", selected_model="m", actual_response_model="m")


def _agent(**overrides) -> AgentProfile:
    values = {
        "id": "clock-agent",
        "title": "Clock",
        "description": "Clock seam",
        "system_instruction": "Answer carefully.",
        "task_type": "general",
        "optimize_for": "korean",
        "max_tokens": 700,
        "required_capabilities": ("chat",),
        "model_policy": {"model": "test/route"},
    }
    values.update(overrides)
    return AgentProfile(**values)


class _ModelSide:
    """The B14 side of the runtime: records what it was sent, answers a fixed text."""

    def __init__(self) -> None:
        self.calls: list = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer="ok")

    def stream(self, request):
        self.calls.append(request)

        async def events():
            yield B14StreamEvent(delta_content="ok", route=ROUTE)
            yield B14StreamEvent(route=ROUTE, done=True)

        return events()


def _system(model_side: _ModelSide) -> str:
    messages = model_side.calls[0].to_payload()["messages"]
    system = [m["content"] for m in messages if m["role"] == "system"]
    assert len(system) == 1
    return system[0]


def _text_request() -> ExecutionRequest:
    return ExecutionRequest(
        agent=_agent(),
        messages=({"role": "user", "content": "안녕하세요"},),
        additional_system_context="Product context.",
    )


def _image_request() -> MultimodalExecutionRequest:
    url = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")
    return MultimodalExecutionRequest(
        agent=_agent(required_capabilities=("chat", "image")),
        messages=(
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "이 사진을 설명해줘"},
                    {"type": "image_url", "image_url": {"url": url}},
                ],
            },
        ),
        additional_system_context="Product context.",
    )


def _run_text(**options) -> str:
    side = _ModelSide()
    asyncio.run(ExecutionRuntime(app_id="t", b14_client=side, **options).run(_text_request()))
    return _system(side)


def _run_image(**options) -> str:
    side = _ModelSide()
    asyncio.run(MultimodalExecutionRuntime(app_id="t", b14_client=side, **options).run(_image_request()))
    return _system(side)


def _run_stream(**options) -> str:
    side = _ModelSide()
    runtime = StreamingExecutionRuntime(app_id="t", b14_stream_client=side, **options)

    async def drain() -> None:
        async for _ in runtime.stream(_text_request()):
            pass

    asyncio.run(drain())
    return _system(side)


@pytest.mark.parametrize("run", [_run_text, _run_image, _run_stream])
def test_each_runtime_composes_the_preinstruction_once_with_its_own_clock(run) -> None:
    system = run(wall_clock=lambda: SAMPLE)

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert system.count(SAMPLE_TEXT) == 1
    # The sample leads; the product's own instruction and context follow it.
    assert system.index(SAMPLE_TEXT) < system.index("Answer carefully.") < system.index("Product context.")


@pytest.mark.parametrize("run", [_run_text, _run_image, _run_stream])
def test_a_runtime_without_a_clock_still_reads_the_server_clock_once(run) -> None:
    system = run()

    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert "서버 기준 현재 시각:" in system


def test_the_clock_is_read_once_per_dispatch_and_again_for_the_next() -> None:
    samples = iter([SAMPLE, SAMPLE.replace(hour=16)])
    reads: list[datetime] = []

    def clock() -> datetime:
        reads.append(next(samples))
        return reads[-1]

    side = _ModelSide()
    runtime = ExecutionRuntime(app_id="t", b14_client=side, wall_clock=clock)
    asyncio.run(runtime.run(_text_request()))
    asyncio.run(runtime.run(_text_request()))

    assert len(reads) == 2
    assert SAMPLE_TEXT in side.calls[0].to_payload()["messages"][0]["content"]
    assert "2026-10-13(화) 01:00:00 KST" in side.calls[1].to_payload()["messages"][0]["content"]


@pytest.mark.parametrize("bad", ["now", 5])
def test_a_clock_that_is_not_callable_is_refused(bad) -> None:
    with pytest.raises(ValueError, match="wall_clock must be callable"):
        ExecutionRuntime(app_id="t", b14_client=_ModelSide(), wall_clock=bad)
    with pytest.raises(ValueError, match="wall_clock must be callable"):
        StreamingExecutionRuntime(app_id="t", b14_stream_client=_ModelSide(), wall_clock=bad)
