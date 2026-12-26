"""One PC question waits for each server read once, and reads that need nothing of each other go together.

The real turn, driver and file handler run. The model, the model catalog and the signed Chat callback are
stand-ins, and every one of the last two takes ``DELAY`` to answer.
"""
from __future__ import annotations

import asyncio
import json
import time
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.claw_pc_query_step_driver import build_chat_pc_query_tool_binding, build_live_pc_query_driver
from app.pc_context_budget import catalog_compaction_budget
from app.pc_tools_turn import CatalogToolCapabilities
from tests.test_5015_chat_pc_wire_admission import FILES_PAYLOAD
from tests.test_5574_pc_read_boundary_end_to_end import (
    DEVICE_ID, SIGNING_SECRET, _FakePcEndpoint, _Request, _Response, _ScriptedModel,
)
from tests.test_6460_pc_action_driver import _service as _production_service
from tests.test_orchestration_service import MockEngineRuntime, _NativePcModel

DELAY = 0.2
MODEL_ANSWER = "폴더에 notes.txt가 있습니다."
_sleep = asyncio.sleep


class SlowPc(_FakePcEndpoint):
    def __init__(self, *, refuse_first_context=False):
        super().__init__()
        self.refuse_first_context = refuse_first_context
        self.answered = []

    async def fetch(self, request):
        await _sleep(DELAY)
        response = await super().fetch(request)
        mode = json.loads(request.body)["mode"]
        self.answered.append(time.monotonic())
        if mode == "context" and self.refuse_first_context and self.modes.count("context") == 1:
            return _Response({"ok": False, "error": {"code": "pc_scope_store_unavailable"}})
        return response


class SlowCatalog:
    """The model catalog; ``row`` None is a catalog that cannot be read."""

    def __init__(self, tags=("tools",), *, broken=False):
        self.tags, self.broken, self.asked = list(tags), broken, []

    @property
    def reads(self):
        return len(self.asked)

    async def fetch(self, _request):
        self.asked.append(time.monotonic())
        await _sleep(DELAY)
        if self.broken:
            raise RuntimeError("catalog")

        async def text():
            return json.dumps({"catalog": [{
                "id": FILES_PAYLOAD["agent"]["model_policy"]["model"], "pilot_available": True,
                "tags": self.tags, "context_window": 128000}]})

        return SimpleNamespace(status=200, body=None, text=text)


class TimedModel(_ScriptedModel):
    def __init__(self, *answers):
        super().__init__([json.dumps(answer, ensure_ascii=False) for answer in answers])
        self.asked = []

    async def execute(self, request):
        self.asked.append(time.monotonic())
        return await super().execute(request)


def _turn(monkeypatch, *, pc=None, catalog=None, native=True, steps=()):
    """(response, PC, catalog, step model, seconds) of one turn."""
    from padiem_ai_core import StreamingExecutionRuntime

    async def at_once(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", at_once)  # the status ladder is not what is measured here
    pc, catalog = pc or SlowPc(), catalog or SlowCatalog()
    model = TimedModel(*steps, {"action": "complete", "answer": MODEL_ANSWER})
    capability = CatalogToolCapabilities(catalog, lambda url, **options: SimpleNamespace(js_object=url))
    service = _production_service(model, pc)
    binding = build_chat_pc_query_tool_binding(service=pc, request_factory=_Request, secret=SIGNING_SECRET)
    service._tool_binding_resolver = lambda _app: binding
    service._pc_query_step_driver_factory = lambda model_id, policy, task_type, optimize_for, **options: (
        build_live_pc_query_driver(
            b14_client=model, model_id=model_id, model_policy=policy, task_type=task_type,
            optimize_for=optimize_for, service=pc, request_factory=_Request, secret=SIGNING_SECRET,
            compaction_budget_resolver=lambda model_id: catalog_compaction_budget(capability, model_id), **options))
    service._pc_tools_capability = capability
    service._runtime_factory = lambda _app: MockEngineRuntime("plain lane")
    service._pc_streaming_runtime_factory = lambda app: StreamingExecutionRuntime(
        app_id=app, b14_stream_client=_NativePcModel("files_list"))
    payload = deepcopy(FILES_PAYLOAD)
    if native:
        payload.pop("agent_plan")
        payload.pop("tool_arguments")
        payload["pc_tools"] = {"device_id": DEVICE_ID, "allowed_scopes": ["files_list"]}
    started = time.monotonic()
    response = asyncio.run(service.orchestrate_payload(payload))
    seconds = time.monotonic() - started
    print("PC_TURN native=%s catalog=%d legs=%s seconds=%.2f" % (native, catalog.reads, pc.modes, seconds))
    return response, pc, catalog, model, seconds


def _answer(response):
    assert response.status_code == 200, response.body
    return response.body["orchestration"]["execution"]["answer"]


def test_a_chosen_tool_and_its_answer_wait_for_each_read_once(monkeypatch):
    response, pc, catalog, model, _seconds = _turn(monkeypatch)
    assert _answer(response) == MODEL_ANSWER
    assert pc.modes == ["context", "dispatch", "command_status", "result"]
    assert catalog.reads == 1
    assert len(model.asked) == 1
    assert "list_files" in model.prompts[0] and "PC context unavailable" not in model.prompts[0]


def test_the_first_step_reads_its_context_and_the_model_window_together(monkeypatch):
    listing = {"action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "."}}
    response, pc, catalog, _model, _seconds = _turn(monkeypatch, native=False, steps=(listing,))
    assert _answer(response) == MODEL_ANSWER
    assert pc.ops == ["list"] and catalog.reads == 1
    assert catalog.asked[0] < pc.answered[0]


def test_a_context_that_was_refused_is_asked_again_by_the_step_that_needs_it(monkeypatch):
    response, pc, _catalog, model, _seconds = _turn(
        monkeypatch, pc=SlowPc(refuse_first_context=True))
    assert _answer(response) == MODEL_ANSWER
    assert pc.modes == ["context", "context"] and pc.ops == []  # the refusal ran no tool, as before
    assert "PC context unavailable" not in model.prompts[0]


@pytest.mark.parametrize("catalog", [SlowCatalog(tags=()), SlowCatalog(broken=True)], ids=["no-tools", "unreadable"])
def test_a_model_without_tools_keeps_the_plain_lane(monkeypatch, catalog):
    response, pc, catalog, model, _seconds = _turn(monkeypatch, catalog=catalog)
    assert _answer(response) == "plain lane"
    assert (catalog.reads, pc.modes, model.asked) == (1, [], [])
