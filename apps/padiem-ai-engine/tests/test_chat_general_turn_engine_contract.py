"""Chat -> Engine -> B14: the general answer turn survives both hops.

2026-12-17: a Chat turn and a B14 turn each passed their own tests while the
body one side really sent was refused by the other. Nothing compared the
ordinary answer turn across the services.

This file is the Engine's half of two recorded contracts:

1. Consumer of ``fixtures/chat_general_turn_engine_payloads.json``. Chat's
   ``tests/test_chat_engine_general_turn_wire_contract.py`` writes that record
   from Chat's real request builder and Engine client. Here the recorded bytes
   enter the Engine's real HTTP handler (``OrchestrationEngineService.handle``),
   go through the real orchestration runner into Core's real
   ``ExecutionRuntime`` and ``B14ExecutionClient``, and leave through the
   production B14 lane (``build_b14_transport`` / ``build_b14_execution_configs``
   in their default Service Binding mode). Only the binding's ``fetch`` is
   replaced, so no network call happens.

2. Producer of ``apps/korean-ai-platform/tests/fixtures/
   engine_b14_chat_completion_requests.json``: the exact URL, headers and body
   bytes the Engine hands the binding. B14's
   ``tests/test_engine_b14_execute_contract.py`` feeds those bytes into B14's
   real route table, proof check and body validator.

The clock seams (``wall_clock`` on the runtime, the proof timestamp) are fixed
so the bytes are stable; nothing else is hand-written. The record keeps the
exact bytes (B14 checks the proof over them); this producer compares every
field except the wording of Core's shared system preamble. When the wire changes
on purpose, refresh the B14 record from here instead of editing JSON::

    REGENERATE_ENGINE_B14_RECORD=1 python -m pytest \
        tests/test_chat_general_turn_engine_contract.py
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from padiem_ai_core import B14ExecutionClient, ExecutionRuntime
from padiem_ai_core.b14_upstream import resolve_b14_upstream

import app.b14_service_proof as service_proof
from app.cloudflare_transport import build_b14_execution_configs, build_b14_transport
from app.orchestration_service import OrchestrationEngineService

HERE = Path(__file__).resolve().parent
CHAT_RECORD = json.loads(
    (HERE / "fixtures" / "chat_general_turn_engine_payloads.json").read_text(encoding="utf-8")
)
B14_RECORD_PATH = (
    HERE.parents[1] / "korean-ai-platform" / "tests" / "fixtures"
    / "engine_b14_chat_completion_requests.json"
)
B14_RECORD = json.loads(B14_RECORD_PATH.read_text(encoding="utf-8"))
REGENERATE = os.environ.get("REGENERATE_ENGINE_B14_RECORD") == "1"
CASES = sorted(name for name in CHAT_RECORD if not name.startswith("_"))
TRACE_ID = "b62_orch_" + "0" * 24
FIXED_CLOCK = datetime(2026, 12, 17, 0, 0, 0, tzinfo=timezone.utc)
ANSWER = "계약 시험 답변"


class _Headers:
    def get(self, name):
        return "application/json" if name.lower() == "content-type" else None


class _Reader:
    def __init__(self, data: bytes) -> None:
        self._chunks = [data]

    async def read(self):
        if self._chunks:
            return SimpleNamespace(done=False, value=self._chunks.pop(0))
        return SimpleNamespace(done=True, value=None)

    async def cancel(self):
        return None

    def releaseLock(self):
        return None


class _Body:
    def __init__(self, data: bytes) -> None:
        self._reader = _Reader(data)

    def getReader(self):
        return self._reader


class _Binding:
    """The B14 Service Binding: records the outbound request, answers once."""

    def __init__(self) -> None:
        self.calls: list = []

    async def fetch(self, request):
        self.calls.append(request)
        payload = {"choices": [{"message": {"role": "assistant", "content": ANSWER}}]}
        return SimpleNamespace(
            status=200,
            headers=_Headers(),
            body=_Body(json.dumps(payload, ensure_ascii=False).encode("utf-8")),
        )


class _WorkerRequest:
    def __init__(self, url, **kwargs) -> None:
        self.url = url
        self.kwargs = kwargs
        self.js_object = self


def _chat_body(name: str) -> dict:
    body = json.loads(json.dumps(CHAT_RECORD[name]["body"]))
    body["trace_id"] = TRACE_ID
    body["execution_context"]["trace_id"] = TRACE_ID
    return body


async def _through_the_engine(name: str, monkeypatch) -> tuple[object, list]:
    monkeypatch.setattr(
        service_proof, "time",
        SimpleNamespace(time=lambda: int(B14_RECORD["_provenance"]["proof_time"])),
    )
    binding = _Binding()
    upstream = resolve_b14_upstream({})
    transport = build_b14_transport(
        binding=binding,
        request_factory=_WorkerRequest,
        proof_secret=B14_RECORD["_provenance"]["proof_secret"],
        upstream=upstream,
    )
    completed, _stream = build_b14_execution_configs(timeout_seconds=600.0, upstream=upstream)
    client = B14ExecutionClient(completed, transport=transport)
    service = OrchestrationEngineService(
        runtime_factory=lambda app_id: ExecutionRuntime(
            app_id=app_id, b14_client=client, wall_clock=lambda: FIXED_CLOCK,
        ),
        b14_service_bound=True,
    )
    response = await service.handle(
        method="POST",
        path=CHAT_RECORD["_provenance"]["engine_path"],
        content_type="application/json",
        body=json.dumps(_chat_body(name), ensure_ascii=False).encode("utf-8"),
    )
    return response, binding.calls


def test_the_b14_record_names_its_producer_and_covers_every_chat_case():
    provenance = B14_RECORD["_provenance"]
    assert provenance["producer"] == "apps/padiem-ai-engine/tests/test_chat_general_turn_engine_contract.py"
    assert len(provenance["proof_secret"]) >= service_proof.MIN_PROOF_SECRET_LENGTH
    assert sorted(name for name in B14_RECORD if not name.startswith("_")) == CASES


@pytest.mark.parametrize("name", CASES)
async def test_the_recorded_chat_turn_is_accepted_and_reaches_b14_intact(name, monkeypatch):
    response, calls = await _through_the_engine(name, monkeypatch)

    assert response.status_code == 200, response.body
    orchestration = response.body["orchestration"]
    assert orchestration["execution"]["answer"] == ANSWER
    sent = CHAT_RECORD[name]["body"]
    # The answer budget Chat computed is the budget the Engine runs under.
    assert orchestration["context"]["timeout_seconds"] == sent["execution_context"].get("timeout_seconds")

    assert len(calls) == 1
    outbound = json.loads(calls[0].kwargs["body"])
    policy = sent["agent"]["model_policy"]
    assert outbound["model"] == policy["model"]
    business14 = outbound["business14"]
    assert business14["max_retries"] == policy["max_retries"]
    if "product_tier" in policy:
        assert business14["product_tier"] == policy["product_tier"]
        assert business14["conversation_options"] == policy["conversation_options"]
    else:
        assert "product_tier" not in business14
        assert "conversation_options" not in business14
    # The member's words and the turn's grounding arrive as sent.
    assert outbound["messages"][-1] == sent["messages"][-1]
    system = outbound["messages"][0]
    assert system["role"] == "system"
    for part in (sent["agent"].get("system_instruction"), sent.get("additional_system_context")):
        if part:
            assert part in system["content"]


@pytest.mark.parametrize("name", CASES)
async def test_the_engine_b14_record_is_the_live_service_binding_request(name, monkeypatch):
    _response, calls = await _through_the_engine(name, monkeypatch)
    assert len(calls) == 1
    call = calls[0]
    live = {
        "url": call.url,
        "method": call.kwargs["method"],
        "headers": dict(call.kwargs["headers"]),
        "body": call.kwargs["body"],
    }
    if REGENERATE:
        B14_RECORD[name] = live
        B14_RECORD_PATH.write_text(
            json.dumps(B14_RECORD, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        return
    assert _shape(live) == _shape(B14_RECORD[name]), json.dumps(
        {"live": _shape(live), "record": _shape(B14_RECORD[name])}, ensure_ascii=False, sort_keys=True,
    )


def _shape(request: dict) -> dict:
    """Everything the wire carries, except text whose wording Core owns.

    The shared system preamble is Core's prose and changes for reasons unrelated
    to this wire, so its words are not compared; its presence and position are.
    The proof value follows the body bytes and is checked by B14's consumer on
    the recorded bytes; here only its header names and timestamp are compared.
    """
    body = json.loads(request["body"])
    assert body["messages"][0]["role"] == "system"
    body["messages"][0]["content"] = "<core system preamble>"
    headers = dict(request["headers"])
    headers[service_proof.PROOF_HEADER] = "<hmac of body>"
    return {"url": request["url"], "method": request["method"], "headers": headers, "body": body}
