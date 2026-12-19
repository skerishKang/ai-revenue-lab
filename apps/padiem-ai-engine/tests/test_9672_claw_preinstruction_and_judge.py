"""#9672 stage 2: the Claw dispatch is unchanged, and the Claw search judge knows an office holder is a current fact.

The Engine maps the request to a Core request and a real Core runtime assembles the system message;
only the model side is an in-memory fake. Every assertion reads that assembled system message.
"""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from padiem_ai_core import B14ExecutionResult
from padiem_ai_core.dispatch_preinstruction import (
    PREINSTRUCTION_VERSION,
    render_dispatch_preinstruction,
    render_product_identity_instruction,
)
from padiem_ai_core.execution_runtime import ExecutionRuntime
from padiem_ai_core import GroundedResearchRuntime, MockWebProvider

from app.service import EngineService
from app.web_research_service import WebResearchEngineService

SAMPLE = datetime(2026, 10, 12, 15, 0, 0, tzinfo=timezone.utc)
_INERT_MODEL_ID = "testowner/example-model.v1"
CONTEXT = "웹 근거 사용 규칙:\n[1] {\"title\": \"공고\"}"


class _ModelSide:
    def __init__(self, answer: str = "답변입니다.") -> None:
        self.answer = answer
        self.calls: list = []

    async def execute(self, request):
        self.calls.append(request)
        return B14ExecutionResult(answer=self.answer)


def _system(model_side: _ModelSide) -> str:
    system = [m["content"] for m in model_side.calls[0].to_payload()["messages"] if m["role"] == "system"]
    assert len(system) == 1
    return system[0]


def _claw_payload() -> dict:
    return {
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
        "messages": [{"role": "user", "content": "안녕"}],
        "additional_system_context": CONTEXT,
        "session_id": "session-9672",
        "trace_id": "trace-9672",
    }


@pytest.mark.asyncio
async def test_a_claw_dispatch_is_the_preinstruction_then_the_identity_then_the_context_once() -> None:
    model_side = _ModelSide()
    service = EngineService(
        runtime_factory=lambda app_id: ExecutionRuntime(
            app_id=app_id, b14_client=model_side, wall_clock=lambda: SAMPLE
        ),
        b14_service_bound=True,
    )

    response = await service.execute_payload(_claw_payload())

    assert response.status_code == 200
    assert len(model_side.calls) == 1, "the in-memory model side must be the only responder"
    expected = "\n\n".join([
        render_dispatch_preinstruction(SAMPLE),
        render_product_identity_instruction("claw", None),
        CONTEXT,
    ])
    assert _system(model_side) == expected
    assert _system(model_side).count(PREINSTRUCTION_VERSION) == 1


def test_the_claw_search_judge_is_told_that_an_office_holder_is_a_current_fact() -> None:
    model_side = _ModelSide(json.dumps({"needs_search": True, "query": "현직 국무총리", "reason": "fresh_public_fact"}))
    engine = WebResearchEngineService(
        research_runtime_factory=lambda _app_id: GroundedResearchRuntime(MockWebProvider()),
        execution_runtime_factory=lambda app_id: ExecutionRuntime(app_id=app_id, b14_client=model_side),
        b14_service_bound=True,
    )
    payload = {
        "app_id": "padiem-claw",
        "operation": "search_judgement",
        "query": "지금 국무총리가 누구야?",
        "agent": {
            "id": "claw-answer-agent",
            "title": "Claw answer agent",
            "description": "Answers with the user's selected model.",
            "system_instruction": "Answer the user.",
            "task_type": "general",
            "optimize_for": "balanced",
            "max_tokens": 480,
            "model_policy": {"model": "vendor/selected-route"},
        },
    }

    result = asyncio.run(engine.research_payload(payload))

    assert result.body["needs_search"] is True
    system = _system(model_side)
    assert system.count(PREINSTRUCTION_VERSION) == 1
    assert "who currently holds an office" in system
    # The judge still refuses the everyday kinds of request.
    assert "Do not search for general knowledge, writing" in system
