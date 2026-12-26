"""The last answer of a read-only PC turn is shown while it is written, and nothing else ever is.

The real host app, service, step driver, streaming client and transports run. The model server and the PC
behind the signed Chat callback are stand-ins; the model server writes its answer one piece at a time.
"""
from __future__ import annotations

import asyncio
import json
import time
from copy import deepcopy
from types import SimpleNamespace

import httpx
import pytest
from padiem_ai_core.b14_execution import B14ExecutionClient, B14ExecutionConfig
from padiem_ai_core.b14_streaming import B14_STREAM_PREVIEW_PATH, B14StreamingClient

from app import local_runtime
from app.claw_pc_query_step_driver import build_live_pc_query_driver
from app.cloudflare_transport import CloudflareB14ServiceBindingTransport
from app.pc_answer_stream import ANSWER_SINK, AnswerSink, CompletionReader, sink_for
from app.pc_context_continuation import plain_user_answer
from tests.test_5015_chat_pc_wire_admission import FILES_PAYLOAD
from tests.test_5574_pc_read_boundary_end_to_end import SIGNING_SECRET, _FakePcEndpoint, _Request
from tests.test_6460_pc_action_driver import DELETE, _payload as _action_payload, _service, _WritePcEndpoint
from tests.test_local_engine_asgi import CALLER_ID, CALLER_SECRET, _env

GAP = 0.03
ANSWER = "폴더에 파일이 세 개 있습니다.\n\n- notes.txt\n- 견적서.xlsx\n- \"사진\" 폴더 \U0001f4c1\n\n더 볼까요?"
LIST = {"action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "."}}
_sleep = asyncio.sleep


def _end(answer=ANSWER, **more):
    return json.dumps({"action": "complete", "answer": answer, **more}, ensure_ascii=False)


# -- the reader ------------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [
    ANSWER, "한 줄", "  앞뒤 빈칸  ", "도구 claw.pc.list_files 로 봤습니다", "pc_shell_read 결과", "clawd 와 pc_",
    "[pc-browser-capture:dsp_1] 뒤", "[참고] 목록", '{"text": "x"}', "[1, 2]", "def run():\n    claw.pc.read_file",
])
@pytest.mark.parametrize("ascii_only", [False, True])
def test_only_the_beginning_of_the_finished_answer_is_ever_shown(answer, ascii_only):
    wire = "```json\n" + json.dumps({"action": "complete", "answer": answer}, ensure_ascii=ascii_only) + "\n```"
    finished = plain_user_answer(answer).replace("[pc-browser-capture:dsp_1]", "").rstrip()
    for size in (1, 3, len(wire)):
        reader, shown = CompletionReader(), ""
        for at in range(0, len(wire), size):
            shown += reader.feed(wire[at:at + size])
            assert finished.startswith(shown), (size, shown)
        if answer == ANSWER:
            assert shown == ANSWER


@pytest.mark.parametrize("wire", [
    json.dumps(LIST), '{"answer":"먼저 온 답","action":"complete"}', '{"action":"tool","answer":"글"}',
    '{"plan":"files","action":"complete","answer":"글"}', _end("어느 폴더요?").replace('"answer"', '"needs_info":true,"answer"'),
    "그냥 글입니다", "",
])
def test_nothing_is_shown_unless_the_object_said_it_is_the_end_first(wire):
    reader = CompletionReader()
    assert "".join(reader.feed(char) for char in wire) == ""


@pytest.mark.parametrize("change, offered", [
    ({}, True), ({"tool": "claw.pc.read_file"}, True), ({"tool": "claw.pc.search_files"}, True),
    ({"tool": "claw.pc.search_contents"}, False), ({"tool": "claw.pc.batch"}, False),
    ({"confirmed": False}, False), ({"required": "write"}, False), ({"required": "browser"}, False),
    ({"gateway": object()}, False), ({"nothing": True}, False), ({"started": True}, False), ({"nobody": True}, False),
])
def test_only_a_confirmed_read_of_a_turn_that_only_reads_is_offered(change, offered):
    sink = AnswerSink()
    sink.started = "started" in change
    driver = SimpleNamespace(_required_action=change.get("required"), _pc_gateway=change.get("gateway"))
    row = {"tool_id": change.get("tool", "claw.pc.list_files"),
           "output": {"execution_confirmed": change.get("confirmed", True)}}
    token = ANSWER_SINK.set(None if "nobody" in change else sink)
    try:
        assert (sink_for(driver, () if "nothing" in change else (row,)) is sink) is offered
    finally:
        ANSWER_SINK.reset(token)


def test_every_escape_is_read_like_json_reads_it_wherever_it_is_cut():
    good = [r"\n", r"\/", r"\"", r"\\", r"\u00e9", r"\uac00", r"\uD83D\uDCC1", r"\ud7ff", r"\ue000", r"a\u0041\ud83d\udcc1b"]
    for wire in good:
        for at in range(len(wire) + 1):
            reader = CompletionReader()
            opened = reader.feed('{"action":"complete","answer":"가')
            rest = reader.feed(wire[:at]) + reader.feed(wire[at:]) + reader.feed("나") + reader.feed('"}')
            assert opened + rest == json.loads('"가' + wire + '나"'), (wire, at)
    # json itself takes a lone half; no text can carry one, so the answer stops before it.
    for wire in (r"\x", r"\u12g4", r"\uD83D나", r"\uD83D\n", r"\uD83D\u0041", r"\uDCC1", r"\uDCC1\uD83D"):
        for at in range(len(wire) + 1):
            reader = CompletionReader()
            shown = reader.feed('{"action":"complete","answer":"가') + reader.feed(wire[:at]) + reader.feed(wire[at:])
            assert shown + reader.feed('나"}') == "가", (wire, at)


# -- the whole way ---------------------------------------------------------------------------


class ModelServer:
    """Both model routes. ``steps`` are the step answers in order; ``cut`` ends the stream early."""

    def __init__(self, *steps, cut=None, stream_status=200, thoughts=()):
        self.steps, self.cut, self.stream_status, self.thoughts = list(steps), cut, stream_status, thoughts
        self.calls, self.finished_at, self.closed = [], None, 0

    async def __call__(self, request):
        path = request.url.path
        live = path == B14_STREAM_PREVIEW_PATH
        self.calls.append("stream" if live else "json")
        if live and self.stream_status != 200:
            return httpx.Response(self.stream_status, json={"error": {"code": "refused"}})
        step = self.steps.pop(0)
        usage = {"prompt_tokens": 70, "completion_tokens": 20, "total_tokens": 90}
        if live:
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=self._pieces(step, usage))
        for _ in range(0, len(step), 4):
            await _sleep(GAP)
        return httpx.Response(200, json={
            "id": "r", "model": "m", "business14": {"route_mode": "synthetic"}, "usage": usage,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": step}, "finish_reason": "stop"}]})

    def _pieces(self, step, usage):
        server = self

        def frame(content=None, finish=None, thought=None, **more):
            return ("data: " + json.dumps({
                "id": "r", "model": "m", "object": "chat.completion.chunk", "business14": {"route_mode": "synthetic"},
                "choices": [{"index": 0, "finish_reason": finish, "delta": {
                    **({"content": content} if content else {}),
                    **({"reasoning_content": thought} if thought else {})}}],
                **more}) + "\n\n").encode()

        class Pieces(httpx.AsyncByteStream):
            async def __aiter__(self):
                for thought in server.thoughts:
                    yield frame(thought=thought)
                for at in range(0, len(step), 4):
                    if server.cut is not None and at >= server.cut:
                        return
                    await _sleep(GAP)
                    yield frame(step[at:at + 4])
                yield frame(finish="stop", usage=usage)
                server.finished_at = time.monotonic()
                yield b"data: [DONE]\n\n"

            async def aclose(self):
                server.closed += 1

        return Pieces()


class Engine:
    """The host app over a real service; ``usage`` and ``metrics`` keep what the run recorded."""

    def __init__(self, monkeypatch, model, pc=None):
        async def at_once(_seconds):
            return None

        monkeypatch.setattr(asyncio, "sleep", at_once)
        self.model, self.pc = model, pc or _FakePcEndpoint()
        binding = local_runtime.LocalB14Binding(
            "http://127.0.0.1:8789", values={local_runtime.B14_PROOF_SECRET_ENV: "synthetic-test-" + "x" * 40},
            client=httpx.AsyncClient(transport=httpx.MockTransport(model)))
        transport = CloudflareB14ServiceBindingTransport(binding=binding, request_factory=local_runtime.LocalRequest)
        config = B14ExecutionConfig(base_url="https://b14.internal", timeout_seconds=30)
        clients = {"b14_client": B14ExecutionClient(config, transport=transport),
                   "b14_stream_client": B14StreamingClient(config, transport=transport)}
        self.service = _service(None, self.pc)
        self.service._pc_query_step_driver_factory = lambda model_id, policy, task_type, optimize_for, **options: (
            build_live_pc_query_driver(
                **clients, model_id=model_id, model_policy=policy, task_type=task_type, optimize_for=optimize_for,
                service=self.pc, request_factory=_Request, secret=SIGNING_SECRET, **options))
        self.usage, self.metrics = [], []

        async def record(_binding, *, outcome, result=None):
            self.usage.append(outcome)

        async def report(payload):
            self.metrics.append(payload["metrics"])

        self.service._record_terminal_usage = record
        self.service._pc_work_metrics_reporter = object()
        self.service._report_pc_work_metrics = report
        self.app = local_runtime.create_local_app(_env(
            PADIEM_ENGINE_CALLER_ID=CALLER_ID, PADIEM_ENGINE_CALLER_SECRET=CALLER_SECRET,
            PADIEM_ENGINE_ALLOWED_APPS="padiem-chat"))

        async def services(_env):
            return SimpleNamespace(orchestration=self.service)

        self.app.entry.engine_services_factory = services

    async def ask(self, payload=None, *, live=True, stop_after=None):
        """(status, content type, [(when, body piece)]); ``stop_after`` pieces the caller leaves."""
        headers = {"content-type": "application/json", "x-padiem-engine-caller": CALLER_ID,
                   "x-padiem-engine-credential": CALLER_SECRET, **({"accept": "application/x-ndjson"} if live else {})}
        body, seen, left, asked = json.dumps(payload or _files()).encode(), [], asyncio.Event(), []
        start = {}

        async def receive():
            if not asked:
                asked.append(True)
                return {"type": "http.request", "body": body, "more_body": False}
            await left.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                start.update(status=message["status"], type=dict(message["headers"])[b"content-type"].decode())
            elif message["body"]:
                seen.append((time.monotonic(), message["body"]))
                if stop_after is not None and len(seen) >= stop_after:
                    left.set()
                    await _sleep(0)

        path = "/internal/v1/orchestrate"
        await self.app({
            "type": "http", "http_version": "1.1", "method": "POST", "path": path, "raw_path": path.encode(),
            "query_string": b"", "server": ("127.0.0.1", 8811), "client": ("127.0.0.1", 50000), "scheme": "http",
            "headers": [(name.encode(), value.encode()) for name, value in headers.items()]}, receive, send)
        return start["status"], start["type"], seen


def _files():
    return deepcopy(FILES_PAYLOAD)


def _records(seen):
    return [json.loads(line) for line in b"".join(piece for _, piece in seen).splitlines()]


def _text(records):
    return "".join(record["text_delta"]["delta"] for record in records if "text_delta" in record)


async def test_the_answer_is_read_while_the_model_is_still_writing_it(monkeypatch):
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), _end()))
    started = time.monotonic()
    status, kind, seen = await engine.ask()
    records = _records(seen)
    assert (status, kind.split(";")[0]) == (200, "application/x-ndjson")
    result = records[-1]["orchestration"]
    assert _text(records) == result["execution"]["answer"] == ANSWER
    assert [record["event"] for record in records if "event" in record] == result["events"]
    assert seen[0][0] < engine.model.finished_at - GAP * 5
    assert engine.model.calls == ["json", "stream"] and engine.pc.ops == ["list"]

    whole = Engine(monkeypatch, ModelServer(json.dumps(LIST), _end()))
    began = time.monotonic()
    status, kind, answered = await whole.ask(live=False)
    body = json.loads(b"".join(piece for _, piece in answered))
    assert (status, kind.split(";")[0]) == (200, "application/json")
    assert whole.model.calls == ["json", "json"]
    assert body["orchestration"]["execution"]["answer"] == ANSWER
    assert {**body["orchestration"], "events": 0, "execution": 0}.keys() == {**result, "events": 0, "execution": 0}.keys()
    assert engine.usage == whole.usage
    counted = ("model_calls", "model_input_tokens", "model_input_tokens_missing_calls", "tool_calls", "outcome")
    assert [[row[name] for name in counted] for row in engine.metrics] == [
        [row[name] for name in counted] for row in whole.metrics]
    assert engine.metrics[0]["model_input_tokens"] == 140
    print("FIRST_TEXT before=%.2f after=%.2f" % (answered[0][0] - began, seen[0][0] - started))


async def test_thoughts_before_the_answer_reach_neither_the_text_nor_the_result(monkeypatch):
    # A thought may even look like a finished step of its own.
    engine = Engine(monkeypatch, ModelServer(
        json.dumps(LIST), _end(), thoughts=("속으로 생각한 글", _end("생각 속의 답"))))
    _status, _kind, seen = await engine.ask()
    records = _records(seen)
    assert _text(records) == records[-1]["orchestration"]["execution"]["answer"] == ANSWER
    whole = b"".join(piece for _, piece in seen).decode()
    assert "생각한 글" not in whole and "생각 속의 답" not in whole
    assert not any("thought_delta" in record for record in records)


async def test_a_step_that_goes_on_to_another_tool_shows_nothing_until_the_end(monkeypatch):
    again = {"action": "tool", "tool_id": "claw.pc.list_files", "arguments": {"path": "more"}}
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), json.dumps(again), _end()))
    _status, _kind, seen = await engine.ask()
    assert engine.pc.ops == ["list", "list"]
    assert engine.model.calls == ["json", "stream", "stream"]
    assert _text(_records(seen)) == ANSWER


@pytest.mark.parametrize("wire", [
    _end()[:-1], _end()[:-1] + ',"action":"tool"}', _end() + json.dumps(LIST), _end()[:60]],
    ids=["no-end", "contradicts-itself", "two-objects", "length"])
async def test_an_answer_whose_object_is_broken_never_reads_as_finished(monkeypatch, wire):
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), wire))
    _status, _kind, seen = await engine.ask()
    records = _records(seen)
    assert ANSWER.startswith(_text(records)) and _text(records)
    assert records[-1]["ok"] is False and not any("orchestration" in record for record in records)
    assert engine.model.calls == ["json", "stream"]


async def test_a_stream_that_breaks_off_ends_the_answer_unfinished(monkeypatch):
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), _end(), cut=60))
    records = _records((await engine.ask())[2])
    assert _text(records) and records[-1]["ok"] is False
    assert engine.model.calls == ["json", "stream"]  # the model is not asked again


async def test_a_reader_that_leaves_stops_the_model(monkeypatch):
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), _end()))
    _status, _kind, seen = await engine.ask(stop_after=2)
    assert engine.model.closed == 1 and engine.model.finished_at is None
    assert not any("orchestration" in record for record in _records(seen))
    assert set(engine.usage) <= {"cancelled"} and len(engine.usage) <= 1
    assert len(engine.metrics) == 1


async def test_a_model_server_without_the_stream_route_is_asked_the_ordinary_way_once(monkeypatch):
    engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), _end(), stream_status=404))
    status, kind, seen = await engine.ask()
    assert (status, kind.split(";")[0]) == (200, "application/json")
    assert json.loads(seen[0][1])["orchestration"]["execution"]["answer"] == ANSWER
    assert engine.model.calls == ["json", "stream", "json"]


async def test_a_model_that_refuses_the_stream_fails_as_it_did_and_is_not_asked_again(monkeypatch):
    ends = []
    for live in (True, False):
        engine = Engine(monkeypatch, ModelServer(json.dumps(LIST), stream_status=503))
        if not live:
            async def refused(request, server=engine.model):
                server.calls.append("json")
                return (httpx.Response(503, json={"error": {"code": "x"}}) if len(server.calls) > 1 else
                        httpx.Response(200, json={"id": "r", "model": "m", "business14": {"route_mode": "s"}, "choices": [
                            {"index": 0, "message": {"role": "assistant", "content": json.dumps(LIST)}}]}))
            engine.model.__class__ = type("Refusing", (ModelServer,), {"__call__": lambda self, request: refused(request)})
        status, kind, seen = await engine.ask(live=live)
        ends.append((status, kind, json.loads(seen[0][1])["error"]))
        assert len(engine.model.calls) == 2
    assert ends[0] == ends[1]


async def test_a_change_on_the_pc_is_answered_whole_after_it_was_checked(monkeypatch):
    steps = json.dumps(DELETE), _end("지웠습니다.")
    engine = Engine(monkeypatch, ModelServer(*steps), _WritePcEndpoint())
    status, kind, seen = await engine.ask(_action_payload([{"role": "user", "content": "notes.txt 파일을 지워줘"}]))
    assert (status, kind.split(";")[0], len(seen)) == (200, "application/json", 1)
    assert engine.model.calls == ["json", "json"] and engine.pc.ops == ["delete"]
