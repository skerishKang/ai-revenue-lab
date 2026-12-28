from __future__ import annotations

import json

import httpx
import pytest


@pytest.fixture(autouse=True)
def _signed_in_chat(monkeypatch):
    """These Chat behavior tests run as a signed-in member."""
    from app import chat_routes

    monkeypatch.setattr(chat_routes, "auth_ready", lambda request: True)
    monkeypatch.setattr(chat_routes, "current_user_id", lambda request: "usr_" + "7" * 32)

from app.auto_grounding import AutoGroundingService
from app.chat_search_dates import dated_search_query
from app.config import Settings
from app.evidence import Evidence
from app.grounding import GroundedChatService
from app.main import create_app
import app.model_policy as model_policy_module
from app.model_policy import DEFAULT_B14_MODEL_ID
from app.task_modes import get_task_mode
from padiem_ai_core.dispatch_preinstruction import render_product_identity_instruction


@pytest.fixture(autouse=True)
def _selected_model_for_grounding_contract(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        model_policy_module,
        "EXECUTABLE_B14_MODEL_IDS",
        frozenset({DEFAULT_B14_MODEL_ID}),
    )


CURRENT = [{"role": "user", "content": "오늘 공개된 AI 정책을 찾아서 알려줘"}]
STABLE = [{"role": "user", "content": "중력의 원리를 쉽게 설명해줘"}]


def completion_payload(answer: str = "근거 [1]에 따르면 확인된 내용입니다.") -> dict:
    return {
        "choices": [{"message": {"role": "assistant", "content": answer}}],
        "business14": {
            "request_id": "b14req_auto_grounded",
            "route_mode": "manual",
            "selected_model": DEFAULT_B14_MODEL_ID,
            "selected_provider": "Poolside",
        },
    }


class RecordingProvider:
    def __init__(self):
        self.search_calls: list[tuple[str, int]] = []

    async def search(self, query: str, limit: int = 5):
        self.search_calls.append((query, limit))
        return [
            Evidence(
                id=f"auto_{index}",
                title=f"Verified source {index}",
                url=f"https://example.com/source/{index}",
                snippet=f"Verified current fact {index}",
                retrieved_at="2026-09-01T00:00:00Z",
                provider="test",
                source_type="search",
            )
            for index in range(1, limit + 1)
        ]

    async def fetch(self, url: str):
        raise AssertionError("automatic simple search must not fetch pages")


def install_provider(app, provider) -> None:
    app.state.web_provider = provider
    app.state.grounded_chat = GroundedChatService(app.state.b14_client, provider)
    app.state.auto_grounding = AutoGroundingService(provider)


class ChunkStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[bytes]):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk

    async def aclose(self) -> None:
        return None


def stream_frame(text: str) -> bytes:
    payload = {
        "id": "stream_auto_grounded",
        "object": "chat.completion.chunk",
        "model": DEFAULT_B14_MODEL_ID,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
        "business14": {
            "request_id": "b14req_auto_grounded",
            "route_mode": "manual",
            "selected_provider": "Poolside",
            "selected_model": DEFAULT_B14_MODEL_ID,
            "selected_upstream_model": "poolside/laguna-s-2.1",
            "fallback_used": False,
            "attempt_count": 1,
        },
    }
    return b"data: " + json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n\n"


def parse_public_sse(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for frame in text.replace("\r\n", "\n").split("\n\n"):
        if not frame.strip():
            continue
        event = "message"
        data = None
        for line in frame.splitlines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                data = line.split(":", 1)[1].strip()
        if data is not None:
            events.append((event, json.loads(data)))
    return events


@pytest.mark.asyncio
async def test_current_question_auto_searches_once_and_returns_grounded_envelope() -> None:
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=completion_payload())

    app = create_app(
        Settings(
            runtime_mode="b14",
            b14_base_url="https://b14.example",
            web_provider="mock",
        ),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = RecordingProvider()
    install_provider(app, provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": CURRENT})

    assert response.status_code == 200
    body = response.json()
    assert body["answer_status"] == "answered_with_evidence"
    assert body["tool"] == {"id": "web_search", "title": "웹 검색"}
    assert len(body["evidence"]) == 5
    assert "provider" not in body["evidence"][0]
    assert provider.search_calls == [(dated_search_query(CURRENT[0]["content"])[0], 5)]
    assert len(seen) == 1
    system = seen[0]["messages"][0]["content"]
    assert "웹 근거 사용 규칙" in system
    assert "근거에 없는 사실을 확인된 것처럼 단정하지 마세요" in system


@pytest.mark.asyncio
async def test_stable_concept_does_not_over_search() -> None:
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=completion_payload("중력은 질량 사이의 상호작용입니다."))

    app = create_app(
        Settings(
            runtime_mode="b14",
            b14_base_url="https://b14.example",
            web_provider="mock",
        ),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = RecordingProvider()
    install_provider(app, provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": STABLE, "skill": "plan"})

    assert response.status_code == 200
    body = response.json()
    assert "answer_status" not in body
    assert "evidence" not in body
    assert provider.search_calls == []
    assert len(seen) == 1
    assert seen[0]["messages"][0]["role"] == "system"
    # #5347: the Chat identity instruction names the request's server-authorized
    # tier. The route bound the default "free" tier for this request, so the
    # neutral brand sentence is not the whole instruction any more and the grade
    # must reach the dispatch.
    assert render_product_identity_instruction("chat", "free") in seen[0]["messages"][0]["content"]
    assert "PADIEM Chat의 PADIEM Free 모드" in seen[0]["messages"][0]["content"]
    assert seen[0]["messages"][1:] == STABLE
    assert "max_tokens" not in seen[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prompt", "expected_search"),
    [
        ("거래처 담당자 님께 볼 연말 감사 인사 메일 초안 써줘", False),
        ("오늘 환율로 견적 메일 써줘", True),
    ],
)
async def test_writing_grounding_controls_the_provider_and_evidence_boundary(
    prompt: str, expected_search: bool,
) -> None:
    provider = RecordingProvider()
    service = AutoGroundingService(provider)

    plan = await service.prepare(
        [{"role": "user", "content": prompt}], skill=get_task_mode(),
        additional_system_context=None, official_supplement=False,
    )

    assert plan.searched is expected_search
    assert plan.error is None
    assert provider.search_calls == ([(dated_search_query(prompt)[0], 5)] if expected_search else [])
    # Only a prepared search can later attach evidence / a web_search envelope.
    if expected_search:
        assert plan.prepared is not None and plan.prepared.evidence
    else:
        assert plan.decision.reason == "writing_request_no_search"
        assert plan.prepared is None


@pytest.mark.asyncio
async def test_required_search_with_web_off_continues_with_a_notice() -> None:
    b14_calls = 0

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        nonlocal b14_calls
        b14_calls += 1
        return httpx.Response(200, json=completion_payload())

    app = create_app(
        Settings(runtime_mode="b14", b14_base_url="https://b14.example", web_provider="off"),
        transport=httpx.MockTransport(b14_handler),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat", json={"messages": CURRENT})

    assert response.status_code == 200
    assert response.json()["metadata"]["web_grounding_error"] == "web_grounding_unavailable"
    assert response.json()["notice"] == "웹 검색을 사용할 수 없어 근거 없이 답변합니다"
    assert b14_calls == 1


@pytest.mark.asyncio
async def test_current_question_streams_after_search_and_done_exposes_safe_evidence() -> None:
    seen: list[dict] = []

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        # The stream route streams SSE frames from B14. A completed JSON body on
        # the streaming endpoint is not a valid upstream stream, so the fixture
        # answers with the frames the route consumes.
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=ChunkStream([
                stream_frame(completion_payload()["choices"][0]["message"]["content"]),
                b"data: [DONE]\n\n",
            ]),
        )

    app = create_app(
        Settings(
            runtime_mode="b14",
            b14_base_url="https://b14.example",
            web_provider="mock",
        ),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = RecordingProvider()
    install_provider(app, provider)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat/stream", json={"messages": CURRENT})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = parse_public_sse(response.text)
    deltas = [payload["delta"] for event, payload in events if event == "delta"]
    assert deltas == [completion_payload()["choices"][0]["message"]["content"]]
    done = [payload for event, payload in events if event == "done"][-1]
    assert done["done"] is True
    assert done["answer_status"] == "answered_with_evidence"
    assert done["tool"] == {"id": "web_search", "title": "웹 검색"}
    assert len(done["evidence"]) == 5
    assert "provider" not in done["evidence"][0]
    assert provider.search_calls == [(dated_search_query(CURRENT[0]["content"])[0], 5)]
    assert len(seen) == 1
    # A default turn omits the model so B14 follows the free grade order.
    assert "model" not in seen[0]
    assert seen[0]["business14"]["product_tier"] == "free"
    # B5: the retired fallback knob no longer travels on the wire.
    assert "allow_external_fallback" not in seen[0]["business14"]
    assert "max_attempts" not in seen[0]["business14"]
    assert "웹 근거 사용 규칙" in seen[0]["messages"][0]["content"]


class EmptyProvider:
    async def search(self, query: str, limit: int = 5):
        return []

    async def fetch(self, url: str):
        raise AssertionError("fetch must not run")


@pytest.mark.asyncio
async def test_stream_required_search_with_no_evidence_continues_with_a_notice() -> None:
    b14_calls = 0

    async def b14_handler(request: httpx.Request) -> httpx.Response:
        nonlocal b14_calls
        b14_calls += 1
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream_frame("모델 답변") + b"data: [DONE]\n\n")

    app = create_app(
        Settings(
            runtime_mode="b14",
            b14_base_url="https://b14.example",
            web_provider="mock",
        ),
        transport=httpx.MockTransport(b14_handler),
    )
    provider = EmptyProvider()
    install_provider(app, provider)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/chat/stream", json={"messages": CURRENT})

    assert response.status_code == 200
    done = [data for event, data in parse_public_sse(response.text) if event == "done"][-1]
    assert done["metadata"]["web_grounding_error"] == "web_grounding_no_evidence"
    assert done["notice"] == "웹 근거를 찾지 못해 근거 없이 답변합니다"
    assert "evidence" not in done
    assert b14_calls == 1
