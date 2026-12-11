"""Continuation over both mounted response surfaces, with offline candidates."""
import asyncio
from dataclasses import replace
import json
import time

import httpx
import pytest

from app.local_runtime import create_local_app
from app.pilot import continuation, platform, stream_gateway
from app.pilot.b14_runtime_config import runtime_config
from app.pilot.service_proof import PROOF_HEADER, PROOF_TIME_HEADER, compute_service_proof
from app.pilot.stream_types import StreamEvent
from _pilot_lane_paths import by_tail, chat_surface
from test_b14_paid_tier_fallback_261209 import (
    WALK_FIRST_FALLBACK, WALK_GRADE, WALK_PRIMARY, WALK_ROSTER,
    _ok_payload, _present_credentials, _ready,
)

PARTIAL = "오늘은 이어"
PROMPT = {"role": "user", "content": "짧은 이야기를 써 주세요."}


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(runtime_config, "provider_mode", "live")
    _present_credentials(monkeypatch, (WALK_PRIMARY, *WALK_ROSTER))
    _ready(monkeypatch)


async def request(stream, partial, proof_secret):
    surface = by_tail(("completion" + "s", "stream-preview")) if stream else chat_surface()
    async with asyncio.timeout(5), httpx.AsyncClient(  # tier-limit-keep: 4 bound offline test runtime
        transport=httpx.ASGITransport(app=create_local_app()), base_url="http://test"
    ) as client:
        outgoing = client.build_request("POST", surface, json={
            "model": WALK_PRIMARY,
            "messages": [PROMPT],
            "business14": {"product_tier": WALK_GRADE, "continuation": partial},
            "stream": stream,
        })
        timestamp = str(int(time.time()))
        outgoing.headers[PROOF_TIME_HEADER] = timestamp
        outgoing.headers[PROOF_HEADER] = compute_service_proof(
            proof_secret, timestamp, outgoing.content,
        )
        return await client.send(outgoing)


def install_attempts(monkeypatch, primary_chunks, backup_chunks):
    calls = []

    def record(model_id, messages):
        calls.append((model_id, messages))
        if model_id == WALK_PRIMARY:
            return primary_chunks
        assert model_id == WALK_FIRST_FALLBACK
        return backup_chunks

    async def complete(**kwargs):
        chunks = record(kwargs["model_id"], kwargs["messages"])
        result = _ok_payload(kwargs["upstream_model"])
        result["choices"][0]["message"]["content"] = "".join(chunks)
        return result

    async def stream(**kwargs):
        chunks = record(kwargs["model_id"], kwargs["messages"])
        for chunk in chunks:
            yield StreamEvent(delta_content=chunk)
        yield StreamEvent(done=True)

    monkeypatch.setattr(platform, "call_platform_chat_completions", complete)
    monkeypatch.setattr(stream_gateway, "stream_platform_chat_completions", stream)
    return calls


def answer_and_meta(response, stream):
    assert response.status_code == 200, response.text
    if not stream:
        data = response.json()
        return data["choices"][0]["message"]["content"], data["business14"]
    assert response.text.endswith("data: [DONE]\n\n")
    frames = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ") and line != "data: [DONE]"
    ]
    assert all(frame["business14"]["continuation"] is True for frame in frames)
    answer = "".join(frame["choices"][0]["delta"].get("content", "") for frame in frames)
    return answer, frames[-1]["business14"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("chunks", [("이", "어", "집니다."), ("집니다.",)])
def test_append_exactly_at_mid_sentence(monkeypatch, offline, stream, chunks, b14_service_proof_secret):
    calls = install_attempts(monkeypatch, chunks, ())
    answer, meta = answer_and_meta(asyncio.run(request(stream, PARTIAL, b14_service_proof_secret)), stream)
    assert PARTIAL + answer == "오늘은 이어집니다."
    assert meta["continuation"] is True
    assert calls == [(WALK_PRIMARY, [
        PROMPT, {"role": "assistant", "content": PARTIAL},
        {"role": "user", "content": "바로 앞 답변의 마지막 글자 뒤에서 이어서 쓰세요. 앞부분을 반복하거나 "
                                    "설명을 덧붙이지 말고, 끊긴 문장과 서식을 유지해 새 부분만 출력하세요."},
    ])]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("primary_chunks", [(), ("오늘은 ", "이어")])
def test_empty_or_all_echo_falls_back_with_the_same_partial(
    monkeypatch, offline, stream, primary_chunks, b14_service_proof_secret,
):
    get_model = continuation.get_catalog_by_id

    def catalog(model_id):
        model = get_model(model_id)
        if model_id == WALK_FIRST_FALLBACK:
            return replace(model, capabilities=model.capabilities | {"assistant_prefill"})
        return model

    monkeypatch.setattr(continuation, "get_catalog_by_id", catalog)
    calls = install_attempts(monkeypatch, primary_chunks, (" 집니다.",))
    answer, meta = answer_and_meta(asyncio.run(request(stream, PARTIAL, b14_service_proof_secret)), stream)
    assert answer == " 집니다."
    assert meta["continuation"] is True
    assert meta["fallback_used"] is True
    assert calls[0][1][-2] == {"role": "assistant", "content": PARTIAL}
    assert calls[0][1][-1]["role"] == "user"
    assert calls[1] == (WALK_FIRST_FALLBACK, [PROMPT, {"role": "assistant", "content": PARTIAL}])


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("partial", "code"), [
    pytest.param("가" * (continuation.MAX_CONTINUATION_CHARS + 1), "continuation_too_long", id="too-long"),
    pytest.param(None, "invalid_continuation", id="null"),
])
def test_bad_partial_is_rejected_before_dispatch(
    monkeypatch, offline, stream, partial, code, b14_service_proof_secret,
):
    calls = install_attempts(monkeypatch, (), ())
    response = asyncio.run(request(stream, partial, b14_service_proof_secret))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == code
    assert calls == []
