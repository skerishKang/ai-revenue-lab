"""#9672: the answer-style rules reach the request the Engine assembles for a Claw turn.

The Engine maps the Claw payload to a Core request and a real Core runtime assembles the system
message; only the model side is an in-memory fake that records what it was given. Every assertion
reads that assembled system message, never a source file.
"""
from __future__ import annotations

import pytest

from padiem_ai_core import B14ExecutionResult
from padiem_ai_core.contracts import Evidence
from padiem_ai_core.dispatch_preinstruction import (
    ANSWER_STYLE_RULES,
    PREINSTRUCTION_VERSION,
    render_product_identity_instruction,
)
from padiem_ai_core.execution_runtime import ExecutionRuntime
from padiem_ai_core.grounding_runtime import GROUNDING_SOURCE_LIST_RULE, prepare_grounding_context

from app.service import EngineService

# An inert, syntactically valid route: nothing here claims it is a registered model.
_INERT_MODEL_ID = "testowner/example-model.v1"


class RecordingModelSide:
    """The B14 side of the Core runtime. It records the request and answers a fixed text."""

    def __init__(self) -> None:
        self.calls: list = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer="답변입니다.")


def _claw_payload(**extra) -> dict:
    payload = {
        "app_id": "b54-padiem-claw",
        "agent": {
            "id": "b54-padiem-claw",
            "title": "Padiem Claw",
            "description": "Claw answer",
            "system_instruction": render_product_identity_instruction("claw", None),
            "task_type": "general",
            "optimize_for": "korean",
            "max_tokens": 512,
            "required_capabilities": ["free"],
            "model_policy": {"model": _INERT_MODEL_ID},
        },
        "messages": [{"role": "user", "content": "표로 정리해 줘"}],
        "session_id": "session-9672",
        "trace_id": "trace-9672",
    }
    payload.update(extra)
    return payload


async def _assembled_system(payload: dict) -> str:
    model_side = RecordingModelSide()
    service = EngineService(
        runtime_factory=lambda app_id: ExecutionRuntime(app_id=app_id, b14_client=model_side),
        b14_service_bound=True,
    )
    response = await service.execute_payload(payload)
    assert response.status_code == 200
    assert len(model_side.calls) == 1, "the in-memory model side must be the only responder"
    system = [m["content"] for m in model_side.calls[0].to_payload()["messages"] if m["role"] == "system"]
    assert len(system) == 1
    return system[0]


def _search_context() -> str:
    evidence = [
        Evidence(
            id="web_1", title="공고", url="https://example.go.kr/notice/1",
            snippet="2026년 신청 기간 안내", retrieved_at="2026-12-01T00:00:00Z",
            provider="test", source_type="search",
        )
    ]
    return prepare_grounding_context(evidence).context


@pytest.mark.asyncio
async def test_claw_plain_turn_carries_each_style_rule_once_before_the_product_identity() -> None:
    system = await _assembled_system(_claw_payload())

    assert system.count(PREINSTRUCTION_VERSION) == 1
    positions = [system.index(rule) for rule in ANSWER_STYLE_RULES]
    assert all(system.count(rule) == 1 for rule in ANSWER_STYLE_RULES)
    assert positions == sorted(positions)
    # The product identity still follows the shared policy, and no source list rule rides along.
    assert positions[-1] < system.index("PADIEM CLAW")
    assert GROUNDING_SOURCE_LIST_RULE not in system


@pytest.mark.asyncio
async def test_claw_searched_turn_adds_the_source_list_rule_once() -> None:
    system = await _assembled_system(_claw_payload(additional_system_context=_search_context()))

    assert system.count(GROUNDING_SOURCE_LIST_RULE) == 1
    assert system.index(ANSWER_STYLE_RULES[-1]) < system.index("웹 근거 사용 규칙")
    assert all(system.count(rule) == 1 for rule in ANSWER_STYLE_RULES)
