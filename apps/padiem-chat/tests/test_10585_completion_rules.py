"""#10585: 채팅이 모델에 보내는 글에는 완료 규칙이 붙지 않는다. PC 일의 첫 호출도 도구를 고르기만 하므로 같다.

채팅 주소로 보내고, 실제 클라이언트와 Core가 만든 요청을 모델로 나가는 마지막 자리에서 읽는다. 모델은 대역이다.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import pytest

import app.model_policy as model_policy_module
from _support.attachment_followup import CHAT, STREAM, ask, first, upload, world  # noqa: F401
from _support.turn_save import ANSWER, body, post
from app import chat_pc_drive, chat_routes
from app.attachments import ImageAttachment
from app.auto_grounding import AutoGroundingService
from app.b14_client import B14Client
from app.chat_connector_tools import CONNECTOR_TOOL_DECLARATIONS
from app.chat_pc_drive import pc_tools_for_turn
from app.config import Settings
from app.evidence import Evidence
from padiem_ai_core.dispatch_preinstruction import COMPLETION_RULES, PREINSTRUCTION_VERSION

MODEL = "test-fixture/completion-route"
PLAIN = "20개에 3만 원씩이면 모두 얼마야?"
SEARCH = "오늘 서울 날씨 어때?"
FILE = "이 파일에 적힌 기한이 언제야?"
WORK = "내 PC D 드라이브의 메모.txt 파일에 오늘 할 일을 저장해 줘"
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


def _route(**extra) -> dict:
    return {"request_id": "r", "route_mode": "manual", "selected_provider": "p", "selected_model": MODEL,
            "selected_upstream_model": MODEL, "selected_route_id": "platform:" + MODEL, "fallback_used": False,
            "attempt_count": 1, "reason_codes": ["manual_selection"], **extra}


class _Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"data: " + json.dumps({
            "id": "s", "object": "chat.completion.chunk", "model": MODEL,
            "choices": [{"index": 0, "delta": {"content": ANSWER}, "finish_reason": None}],
            "business14": _route(route_evidence_status="live_streaming_router_preview"),
        }).encode() + b"\n\n"
        yield b"data: [DONE]\n\n"


@pytest.fixture
def sent(world, monkeypatch):
    """모델로 나간 요청을 차례로 적는다. 웹 검색은 대역이고 PC 도구는 ``pc``를 켠 때에만 건넨다."""
    seen = SimpleNamespace(calls=[], world=world, pc=False, connector=False)

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        seen.calls.append(payload)
        if payload.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=_Chunks())
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": ANSWER}}], "business14": _route()})

    async def search(query, **_kwargs):
        return [Evidence(id="ev_1", title="자료", url="https://example.com/a", snippet="글", provider="test",
                         retrieved_at="2000-01-01T00:00:00Z", source_type="search")]

    async def pc_tools(_request, *, uid, model_id, user_text=None):
        return pc_tools_for_turn(user_text) if seen.pc else ()

    async def connector_tools(_request, *, uid, intent, model_id):
        return CONNECTOR_TOOL_DECLARATIONS if seen.connector else ()

    async def native_tools(_request, _model_id):
        return True

    monkeypatch.setattr(model_policy_module, "EXECUTABLE_B14_MODEL_IDS",
                        frozenset({model_policy_module.DEFAULT_B14_MODEL_ID}))
    client = B14Client(Settings(runtime_mode="b14", b14_base_url="https://b14.example", live_enabled=True),
                       transport=httpx.MockTransport(handler), stream_transport=httpx.MockTransport(handler))
    provider = SimpleNamespace(search=search, fetch=None)
    world.app.state.b14_client = seen.client = client
    world.app.state.auto_grounding = AutoGroundingService(provider)
    world.app.state.grounded_chat = chat_routes.GroundedChatService(client, provider)
    monkeypatch.setattr(chat_pc_drive, "chat_pc_route_declares_tools", native_tools)
    monkeypatch.setattr(chat_routes, "_chat_pc_tools_for_turn", pc_tools)
    monkeypatch.setattr(chat_routes, "_chat_connector_tools_for_turn", connector_tools)
    return seen


def system_of(payload: dict) -> str:
    [text] = [item["content"] for item in payload["messages"] if item["role"] == "system"]
    assert text.count(PREINSTRUCTION_VERSION) == 1
    return text


def rules_in(payload: dict) -> list[int]:
    return [system_of(payload).count(rule) for rule in COMPLETION_RULES]


def assert_no_rules(sent, calls: int = 1) -> None:
    assert len(sent.calls) == calls
    for payload in sent.calls:
        assert rules_in(payload) == [0, 0, 0]
        assert "완료 규칙" not in system_of(payload)


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_an_ordinary_question_carries_no_rules(sent, path):
    await ask(sent.world, path, text=PLAIN)
    assert_no_rules(sent)
    names = [tool["function"]["name"] for tool in sent.calls[0].get("tools") or []]
    assert names in ([], ["web_search"])
    assert "[Tool rules]" not in system_of(sent.calls[0])


async def test_an_ordinary_question_with_a_connected_pc_carries_tools_but_no_rules(sent):
    sent.pc = True
    await ask(sent.world, STREAM, text=PLAIN)
    assert_no_rules(sent)
    # 파일을 쓰는 도구까지 함께 간다. 도구가 있느냐로는 가를 수 없다.
    assert "files_write" in [tool["function"]["name"] for tool in sent.calls[0]["tools"]]
    assert sent.calls[0]["tool_choice"] == "auto"


async def test_the_call_that_only_picks_a_pc_tool_carries_no_rules(sent):
    sent.pc = True
    await post(sent.world.app, STREAM, body(text=WORK))
    assert_no_rules(sent)
    assert sent.calls[0]["tool_choice"] == "required"


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_an_answer_from_the_web_carries_no_rules(sent, path):
    result = await ask(sent.world, path, text=SEARCH)
    assert result["evidence"]
    assert "example.com" in system_of(sent.calls[-1])
    assert_no_rules(sent, len(sent.calls))


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("pc", [False, True])
async def test_a_question_about_an_attached_file_carries_no_rules(sent, path, pc):
    sent.pc = pc
    ref = await upload(sent.world, "기한은 3월입니다".encode(), "메모.txt")
    cid = await first(sent.world, ref)
    await ask(sent.world, path, cid, FILE)
    assert "기한은 3월입니다" in json.dumps(sent.calls[-1], ensure_ascii=False)
    assert_no_rules(sent, len(sent.calls))


async def test_a_question_about_a_picture_carries_no_rules(sent, monkeypatch):
    monkeypatch.setattr("app.b14_client.model_supports", lambda _model, _kind: True)
    picture = ImageAttachment(name="a.png", media_type="image/png", base64_data=PNG)
    await sent.client.complete([{"role": "user", "content": "무슨 사진이야?"}], attachments=(picture,))
    assert_no_rules(sent)
    assert "image_url" in json.dumps(sent.calls[0]["messages"])


async def test_a_connector_turn_carries_no_rules(sent):
    sent.connector = True
    await ask(sent.world, STREAM, text="구글 드라이브에서 회의록 찾아줘")
    assert_no_rules(sent)
    assert "drive_read" in [tool["function"]["name"] for tool in sent.calls[0]["tools"]]


async def test_an_answer_that_is_carried_on_carries_no_rules(sent):
    async for _event in sent.client.stream_text_auto([{"role": "user", "content": PLAIN}], continuation="모두 6"):
        pass
    assert_no_rules(sent)


async def test_b66_carries_no_rules(sent):
    ask_b66 = [{"role": "user", "content": "안녕"}]
    await sent.client.complete_registered_b66_chat_model(ask_b66, model=MODEL)
    await sent.client.complete_registered_quote_model(ask_b66, model=MODEL, additional_system_context="뽑기")
    assert_no_rules(sent, 2)
