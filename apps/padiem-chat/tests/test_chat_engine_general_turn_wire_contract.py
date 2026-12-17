"""Chat -> Engine: the general answer turn's wire body is a shared record.

2026-12-17: a Chat turn and a B14 turn each passed their own tests while the
body one side really sent was refused by the other. The PC lane already has a
recorded Chat -> Engine body (#5015); the ordinary answer turn, which carries
the member grade, the verified administrator grade, the conversation options
and the answer budget, had none.

This test builds every recorded body through the real production sequence --

    app.task_modes.get_task_mode("auto")
    app.orchestration_bridge.B62EngineOrchestrationBridge.build_engine_request
    padiem_ai_engine_client...orchestrate -> _run_payload -> transport

-- and compares the captured transport body with the record. The Engine's
``tests/test_chat_general_turn_engine_contract.py`` feeds the same record into
the Engine's real orchestration entry and Core's real B14 request builder, and
B14's ``tests/test_engine_b14_execute_contract.py`` feeds Core's output into
B14's real body validator. Change any side and one of the three fails.

Pinned inputs (``_provenance.pinned_inputs``) are read back out of the record;
every other field is derived by the code under test. ``trace_id`` is generated
per call and only its shape is checked. When Chat's wire shape changes on
purpose, refresh the record from this producer instead of editing JSON::

    REGENERATE_CHAT_GENERAL_TURN_RECORD=1 python -m pytest \
        tests/test_chat_engine_general_turn_wire_contract.py
"""
from __future__ import annotations

import asyncio
import json
import os
import pathlib
import re

import pytest
from padiem_ai_core.conversation_bounds import ConversationTurnOptions
from padiem_ai_engine_client import EngineTransportResponse, PadiemAiEngineClient

from app.orchestration_bridge import B62EngineOrchestrationBridge
from app.task_modes import get_task_mode

RECORD_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "padiem-ai-engine" / "tests" / "fixtures" / "chat_general_turn_engine_payloads.json"
)
RECORD = json.loads(RECORD_PATH.read_text(encoding="utf-8"))
REGENERATE = os.environ.get("REGENERATE_CHAT_GENERAL_TURN_RECORD") == "1"
TRACE_RE = re.compile(r"^b62_orch_[0-9a-f]{24}$")
CASES = sorted(name for name in RECORD if not name.startswith("_"))


class RecordingTransport:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def request(self, **kwargs):
        self.calls.append(kwargs)
        return EngineTransportResponse(
            status=200,
            headers={"content-type": "application/json"},
            body=json.dumps(
                {"ok": True, "orchestration": {"run_status": "completed"}}
            ).encode("utf-8"),
        )


def send(case: dict) -> tuple[dict, dict]:
    """Run one recorded turn through the real Chat -> Engine client sequence."""
    inputs = case["inputs"]
    options = inputs.get("conversation_options")
    transport = RecordingTransport()
    engine_request = B62EngineOrchestrationBridge.build_engine_request(
        user_id=inputs["user_id"],
        messages=[dict(item) for item in inputs["messages"]],
        skill=get_task_mode("auto"),
        model_id=inputs["model_id"],
        conversation_id=inputs.get("conversation_id"),
        additional_system_context=inputs.get("additional_system_context"),
        product_identity=inputs.get("product_identity"),
        timeout_seconds=inputs.get("timeout_seconds"),
        **(
            {"conversation_options": ConversationTurnOptions.parse(options)}
            if options is not None else {}
        ),
    )
    client = PadiemAiEngineClient(
        transport=transport,
        app_id=RECORD["_provenance"]["app_id"],
        caller_id="padiem-chat",
        credential="x" * 64,
    )
    asyncio.run(client.orchestrate(engine_request))
    assert len(transport.calls) == 1
    call = transport.calls[0]
    return json.loads(call["body"].decode("utf-8")), call


def _without_trace(body: dict) -> dict:
    rest = json.loads(json.dumps(body))
    trace = rest.pop("trace_id")
    assert TRACE_RE.fullmatch(trace), trace
    assert rest["execution_context"].pop("trace_id") == trace
    return rest


def test_the_record_names_its_producer_and_pinned_inputs():
    provenance = RECORD["_provenance"]
    assert provenance["app_id"] == "padiem-chat"
    assert "B62EngineOrchestrationBridge.build_engine_request" in provenance["chat_builders"]
    assert set(provenance["pinned_inputs"]) == {
        "user_id", "messages", "model_id", "conversation_id",
        "additional_system_context", "product_identity", "timeout_seconds",
        "conversation_options",
    }
    for name in CASES:
        assert set(RECORD[name]["inputs"]) <= set(provenance["pinned_inputs"])


def test_the_record_covers_every_grade_and_the_override_and_omission_cases():
    grades = {
        RECORD[name]["inputs"]["conversation_options"]["grade"]
        for name in CASES if RECORD[name]["inputs"].get("conversation_options")
    }
    assert grades == {"free", "plus", "pro", "max", "admin"}
    assert any(
        (RECORD[name]["inputs"].get("conversation_options") or {}).get("model_override")
        for name in CASES
    )
    assert any("conversation_options" not in RECORD[name]["inputs"] for name in CASES)


@pytest.mark.parametrize("name", CASES)
def test_the_recorded_body_is_the_live_chat_wire_body(name):
    live, call = send(RECORD[name])
    assert call["method"] == "POST"
    assert call["url"].endswith(RECORD["_provenance"]["engine_path"]), call["url"]
    if REGENERATE:
        RECORD[name]["body"] = _without_trace(live)
        RECORD_PATH.write_text(
            json.dumps(RECORD, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return
    assert _without_trace(live) == RECORD[name]["body"], json.dumps(
        {"live": _without_trace(live), "record": RECORD[name]["body"]},
        ensure_ascii=False, sort_keys=True,
    )
