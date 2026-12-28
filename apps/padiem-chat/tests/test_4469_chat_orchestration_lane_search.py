"""#4469: Chat SSE 검색 근거·공개 필드와 검색 실패 시 한 번만 답하는 계약."""
from __future__ import annotations

import asyncio
import json
import re
import subprocess

import pytest
from pathlib import Path

# R5 0단계(R-01): 함수 본문은 app.js든 분리 모듈이든 같은 도우미로 찾는다.
from _r5_function_source import definition_source
from _r5_streaming_harness import run_streaming_scenario
from _r2_chat_transport_harness import observe
from _support.orchestration_lane_search import (
    app_source,
    conversation_module_source,
    search_sources_js,
    streaming_module_source,
    transport_source,
)
from types import SimpleNamespace

from _support.pc_http_boundary import RecordingModel, chat_request, sse_frames, stream_body
from app import chat_routes as routes

OWNER = "usr_" + "a" * 32
SEARCH_QUESTION = "오늘 Meta의 최신 실적을 웹에서 확인해 줘"
GREETING = "안녕"

STATIC = Path(__file__).resolve().parents[1] / "static"

class _PreparedEvidence:
    def __init__(self, context: str, evidence: list) -> None:
        self.context = context
        self.evidence = evidence


class _FakeAutoGrounding:
    """The recorded auto-grounding service of the Chat stream route."""

    def __init__(self, prepared: _PreparedEvidence | None) -> None:
        self._prepared = prepared
        self.calls: list[dict] = []

    def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
        from _support.grounding_decision import decide
        return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

    def can_search(self, messages):
        return True

    async def prepare(self, messages, *, skill, additional_system_context=None,
                    explicit_search=False, util_scope=None):
        self.calls.append({
            "messages": messages,
            "skill": skill,
            "additional_system_context": additional_system_context,
            "explicit_search": explicit_search,
        })
        plan = SimpleNamespace(prepared=self._prepared)
        return plan


class _History:
    async def get_conversation(self, user_id, conversation_id):
        return None

    async def append_exchange(self, *args, **kwargs):
        return "chat_" + "s" * 32


def _install(monkeypatch):
    async def no_pc_context(request, *, owner_id):
        return None

    monkeypatch.setattr("app.pc_work_context.build_pc_work_context_text", no_pc_context)
    model = RecordingModel("확인했습니다.")
    monkeypatch.setattr(routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(routes, "current_user_id", lambda request: OWNER)
    return model, _History()


def _chat(payload, model, history, grounding):
    request = chat_request(payload, history, model)
    if grounding is not None:
        request.app.state.auto_grounding = grounding
    status, raw = asyncio.run(stream_body(request))
    assert status == 200, raw
    frames = sse_frames(raw)
    assert frames[-1][0] == "done", frames
    assert [v["delta"] for k, v in frames if k == "delta"] == ["확인했습니다."]
    return frames[-1][1], raw


def _payload(text: str) -> dict:
    return {"messages": [{"role": "user", "content": text}]}


def _evidence() -> list:
    from padiem_ai_core.contracts import Evidence

    return [
        Evidence(
            id="ev_1",
            title="Meta Platforms earnings",
            url="https://example.com/meta-earnings",
            snippet="reported revenue",
            retrieved_at="2026-10-22T00:00:00Z",
            provider="tinyfish",
            source_type="search",
        )
    ]


def test_a_search_turn_grounds_the_chat_stream(monkeypatch) -> None:
    """The lane that answers the turn runs the shared search."""
    prepared = _PreparedEvidence("웹 근거 사용 규칙\n[1] example", _evidence())
    auto_grounding = _FakeAutoGrounding(prepared)
    model, history = _install(monkeypatch)

    body, raw = _chat(_payload(SEARCH_QUESTION), model, history, auto_grounding)
    # The Engine received the grounded context.
    assert len(model.calls) == 1
    assert model.calls[0]["additional_system_context"] == prepared.context
    # The browser contract carries the tool marker and the public evidence.
    assert body["tool"] == {"id": "web_search", "title": "웹 검색"}
    assert body["answer_status"] == "answered_with_evidence"
    assert len(body["evidence"]) == 1
    assert body["evidence"][0]["url"] == "https://example.com/meta-earnings"
    assert body["evidence"][0]["retrieved_at"] == "2026-10-22T00:00:00Z"
    # The provider identity stays server-side.
    assert "provider" not in body["evidence"][0]


def test_a_greeting_turn_performs_no_search_and_no_grounding(monkeypatch) -> None:
    """A request that needs no current external fact calls no provider."""
    auto_grounding = _FakeAutoGrounding(None)
    model, history = _install(monkeypatch)

    body, raw = _chat(_payload(GREETING), model, history, auto_grounding)
    assert model.calls[0]["additional_system_context"] is None
    assert "evidence" not in body
    assert "tool" not in body


def test_the_lane_without_a_search_service_calls_no_provider(monkeypatch) -> None:
    """A lane that has no search service fails closed and answers normally."""
    model, history = _install(monkeypatch)

    body, raw = _chat(_payload(SEARCH_QUESTION), model, history, None)
    assert "evidence" not in body
    assert "tool" not in body


def test_chat_stream_preserves_the_bounded_auth_error(monkeypatch):
    from app.b14_client import ChatRuntimeError

    message = "AI 서비스 인증 확인에 실패했습니다. 잠시 후 다시 시도해 주세요."

    class FailedModel:
        async def stream_text_auto(self, messages, **options):
            raise ChatRuntimeError(403, "upstream_auth_error", message)
            yield

    _, history = _install(monkeypatch)
    status, raw = asyncio.run(stream_body(chat_request(_payload(GREETING), history, FailedModel())))
    assert status == 200
    name, data = sse_frames(raw)[-1]
    assert name == "error"
    assert data["error"] == {"code": "upstream_auth_error", "message": message}
    assert data["conversation_id"] == "chat_" + "s" * 32


def test_the_browser_forwards_the_grounded_evidence_into_the_stream() -> None:
    """The evidence reaches the answer surface, so the sources are shown.

    #7186 R2: the streaming half of this test used to pin two source strings in
    `chat-streaming-module.js`. It now runs the real module with a `done` frame
    that carries evidence and observes that the shared renderer was called and
    the web_search stage was recorded. The transport half now runs the real
    transport with a JSON completion and reads the done frame it produces.
    """
    # #7186 R2: 예전에는 synthetic done 프레임의 필드 대입 문자열을 찾았다.
    # 보내기 길이 /api/chat/stream 직행으로 바뀌어 synthetic 완료 래핑은 사라졌다.
    # 이제는 실제 스트림 done 프레임에 실린 필드가 브라우저까지 그대로 오는지 본다.
    completed = observe()["stream_done"]
    assert completed["contentType"].startswith("text/event-stream")
    frames = {frame["event"]: frame["data"] for frame in completed["frames"]}
    done = frames["done"]
    assert done["evidence"] == [{"url": "https://example.test/a", "title": "A"}]
    assert done["tool"] == {"name": "web_search"}
    assert done["answer_status"] == "grounded"
    assert done["memory_proposals"] == [{"id": "mem_1"}]
    assert done["conversation_id"] == "conv_1"
    assert frames["delta"]["delta"] == "답"

    observed = run_streaming_scenario("done_with_grounded_evidence")
    assert observed["ok"] is True
    assert observed["evidence"]["rendered"] == [{"url": "https://example.test/a", "title": "A"}]
    assert "web_search" in observed["article"]["events"]
    assert "evidence" in observed["article"]["events"]
    assert observed["evidence"]["taskEvidence"] == "true"

    sources = search_sources_js()
    assert "window.PadiemSearchSources = Object.freeze({" in sources


def test_the_public_evidence_projection_keeps_the_browser_contract() -> None:
    """The projection is the existing allowlisted Chat contract."""
    from app.public_chat import public_chat_result

    projected = public_chat_result({"evidence": [
        {
            "id": "ev_1",
            "title": "Meta Platforms earnings",
            "url": "https://example.com/meta-earnings",
            "snippet": "reported revenue",
            "retrieved_at": "2026-10-22T00:00:00Z",
            "provider": "tinyfish",
            "source_type": "search",
        }
    ]})
    evidence = projected["evidence"][0]
    assert evidence["url"] == "https://example.com/meta-earnings"
    assert "provider" not in evidence
    assert re.match(r"^https://", evidence["url"])


@pytest.mark.parametrize("status,code", [(403, "web_grounding_auth_error"), (502, "web_grounding_unavailable"), (404, "web_grounding_no_evidence")])
@pytest.mark.parametrize("explicit", [False, True])
def test_chat_search_failure_continues_once_without_evidence(monkeypatch, status, code, explicit):
    from app.auto_grounding import AutoGroundingService
    from app.web_tools import WebToolError
    class Provider:
        calls = 0
        async def search(self, query, limit=5):
            self.calls += 1
            if status == 404:
                return []
            raise WebToolError("upstream_auth_error" if status == 403 else "web_unavailable", "secret-provider-response", status)
    provider = Provider()
    service = AutoGroundingService(provider)
    model, history = _install(monkeypatch)
    payload = _payload(SEARCH_QUESTION)
    if explicit:
        payload["web_search"] = True
    body, raw = _chat(payload, model, history, service)
    assert body["metadata"] == {"web_grounding_error": code}
    assert body["notice"] == ("웹 근거를 찾지 못해 근거 없이 답변합니다" if status == 404 else "웹 검색을 사용할 수 없어 근거 없이 답변합니다")
    assert "error" not in body and "evidence" not in body and "tool" not in body
    assert "secret-provider-response" not in raw.decode()
    assert provider.calls == 1 and len(model.calls) == 1
    from app.chat_search_dates import resolved_search_dates, search_date_note
    context = model.calls[0]["additional_system_context"]
    assert context == search_date_note(resolved_search_dates(SEARCH_QUESTION))
    assert "웹 근거" not in context and "secret-provider-response" not in context


def test_grounding_adapter_failure_does_not_prevent_engine_turn(monkeypatch):
    from app.grounding import GroundingError
    class Failed:
        def decide(self, messages, *, skill, explicit_search=False, util_scope=None):
            from _support.grounding_decision import decide
            return decide(messages, explicit_search=explicit_search, util_scope=util_scope)

        def can_search(self, messages):
            return True

        async def prepare(self, *args, **kwargs):
            raise GroundingError(403, "upstream_auth_error", "private")
    service = Failed()
    model, history = _install(monkeypatch)
    body, raw = _chat(_payload(SEARCH_QUESTION), model, history, service)
    assert len(model.calls) == 1
    assert body["metadata"] == {"web_grounding_error": "web_grounding_auth_error"}
    assert "upstream_auth_error" not in raw.decode()
    assert "private" not in raw.decode()


def test_public_grounding_metadata_is_closed_and_does_not_expose_extra_keys():
    from app.public_chat import public_chat_result
    result = public_chat_result({"answer": "answer", "notice": "<script>private</script>",
        "metadata": {"web_grounding_error": "web_grounding_auth_error", "token": "private"}})
    assert result == {"answer": "answer", "metadata": {"web_grounding_error": "web_grounding_auth_error"}}
    assert public_chat_result({"metadata": {"web_grounding_error": "private"}}) == {}


def test_grounding_notice_crosses_chat_stream_and_renders_once_above_answer():
    app = app_source()
    conv = conversation_module_source()  # #7216 R5 step 5a
    stream = streaming_module_source()  # #7216 R5 step 5b
    transport = transport_source()
    # R5 0단계(R-01): renderWebGroundingNotice의 실제 정의가 있는 소스에서 잘라낸다.
    notice_source = definition_source("renderWebGroundingNotice")
    # B7 19차: the renderAnswer forwarder is gone from app.js; the next shipped
    # statement after renderWebGroundingNotice is the bounded-refusal copy const.
    render = notice_source[notice_source.index("  function renderWebGroundingNotice("):notice_source.index("\n  }", notice_source.index("  function renderWebGroundingNotice(")) + 4]
    # syntheticSseResponse가 사라져 실제 /api/chat/stream의 done 프레임으로 같은 계약을 본다.
    script = "global.window = globalThis;\n" + render + transport + r"""
(async () => {
  const assert = require('node:assert/strict');
  const notice = '웹 검색을 사용할 수 없어 근거 없이 답변합니다';
  const metadata = {web_grounding_error:'web_grounding_auth_error'};
  global.uiT = key => key === 'web-grounding-unavailable-notice' ? notice : '웹 근거를 찾지 못해 근거 없이 답변합니다';
  // B7 (12차, core 등록부): notice text resolves through coreModule().uiT.
  global.deps = { uiT: global.uiT };
  const payload = JSON.stringify({done:true, answer:'answer', notice, metadata});
  let requested = null;
  global.fetch = async (url, options) => {
    requested = {url, method: options && options.method, accept: options && options.headers && options.headers.Accept};
    return new Response(`event: done\ndata: ${payload}\n\n`, {
      status: 200, headers: {'content-type':'text/event-stream'},
    });
  };
  const response = await PadiemChatTransport.requestStreaming({messages:[]}, null);
  assert.equal(requested.url, '/api/chat/stream');
  assert.equal(requested.method, 'POST');
  assert.equal(requested.accept, 'text/event-stream');
  let done = null;
  await PadiemChatTransport.readSseEvents(response, async (frame) => {
    if (frame.event === 'done') done = JSON.parse(frame.data);
    return false;
  });
  assert.equal(done.notice,notice);
  assert.deepEqual(done.metadata,metadata);
  const answer = {textContent:'answer'};
  const content = {children:[answer],querySelector(){return this.children.find(x=>x.className?.includes('web-grounding-notice')) || null;},prepend(x){this.children.unshift(x);}};
  global.document = {createElement(){return {dataset:{},setAttribute(k,v){this[k]=v;}};}};
  renderWebGroundingNotice(content,done.notice,done.metadata);
  renderWebGroundingNotice(content,done.notice,done.metadata);
  renderWebGroundingNotice(content,'<img src=x onerror=alert(1)>');
  assert.equal(content.children.length,2);
  assert.equal(content.children[0].textContent,notice);
  assert.equal(content.children[0].role,'status');
  assert.equal(content.children[1],answer);
  assert.ok(appSource.includes('renderWebGroundingNotice(content, result.notice, result.metadata)'));
  assert.ok(appSource.includes('renderWebGroundingNotice(article.querySelector'));
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
    # Notice call sites moved into the conversation and streaming modules (deps. form).
    script = "const appSource=" + json.dumps(app + "\n" + conv + "\n" + stream) + ";\n" + script
    subprocess.run(["node"], input=script, check=True, capture_output=True, text=True, encoding="utf-8")
