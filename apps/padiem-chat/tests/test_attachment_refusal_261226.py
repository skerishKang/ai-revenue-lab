"""A smaller answer request, not another turn, after an unambiguous refusal."""
import asyncio
import json
from types import SimpleNamespace
from typing import Callable
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from _support.attachment_followup import CHAT, STREAM, ask, first, upload, world
from _support.turn_save import ANSWER, body, last_sse, post, saved_turns
from app import b14_client, chat_routes
from app.b14_client import ChatRuntimeError, ChatStreamEvent
from app.config import Settings
from app.dispatch_quota import DispatchAwareB14Client, DispatchAwareUsageCounterStore
from app.evidence import Evidence
from app.model_policy import DEFAULT_B14_MODEL_ID
from app.usage_gate import InMemoryUsageCounterStore, UsageGate


class Wire:
    """Keep the real dispatch, status translation and stream parser on both paths."""

    def __init__(self, marker, *, status=502, code="upstream_client_error", rejected: bool | None = True):
        self.marker = marker
        self.status = status
        self.error: dict[str, object] = {"code": code}
        if rejected is not None:
            self.error["request_rejected"] = rejected
        self.calls = []
        self.always = False
        self.on_rejection: Callable | None = None

    async def reply(self, request):
        payload = json.loads(request.content)
        snapshot = json.dumps(payload, ensure_ascii=False)
        self.calls.append(snapshot)
        if self.always or self.marker in snapshot:
            if self.on_rejection:
                self.on_rejection()
            if self.status is None:
                raise httpx.ConnectError("offline", request=request)
            headers = {"X-B14-Request-Error": "input_too_long"} if self.status == 422 else {}
            return httpx.Response(self.status, json={"error": self.error}, headers=headers)
        meta = {"request_id": "test_answer", "route_mode": "manual",
                "selected_model": DEFAULT_B14_MODEL_ID, "selected_provider": "example"}
        if payload.get("stream"):
            frame = {"object": "chat.completion.chunk", "model": DEFAULT_B14_MODEL_ID,
                     "choices": [{"index": 0, "delta": {"content": ANSWER}}], "business14": meta}
            data = "data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n"
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=data)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": ANSWER}}],
                                         "business14": meta})

    async def post_json(self, url, payload, **kwargs):
        response = await self.reply(httpx.Request("POST", url, json=payload))
        return response.status_code, response.content

    def install(self, world):
        settings = Settings(runtime_mode="b14", b14_base_url="https://example.test", quota_salt=uuid4().hex)
        transport = httpx.MockTransport(self.reply)
        self.client = DispatchAwareB14Client(settings, service_transport=self, stream_transport=transport,
                                              require_service_binding=True)
        self.store = InMemoryUsageCounterStore()
        self.consume = AsyncMock(wraps=self.store.consume)
        self.store.consume = self.consume
        state = world.app.state
        state.b14_client = self.client
        state.usage_gate = UsageGate(settings, DispatchAwareUsageCounterStore(self.store))
        state.usage_gate_enforced = True

    def assert_one_charge(self):
        self.consume.assert_awaited_once()
        assert sorted(self.store.counts.values()) == [1, 1, 1]


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("failure", [(502, "upstream_client_error"), (422, "input_too_long")])
async def test_retry_keeps_new_document_and_charges_once(world, path, failure):
    old, new = uuid4().hex, uuid4().hex
    cid = await first(world, await upload(world, old.encode(), "이전.txt"))
    extra: dict = {"attachments": [await upload(world, new.encode(), "현재.txt")]} if path == CHAT else {}
    status, code = failure
    wire = Wire(old, status=status, code=code, rejected=True if status == 502 else None)
    wire.install(world)
    status, raw = await asyncio.wait_for(post(world.app, path, body(cid, **extra)), timeout=10)
    assert status == 200
    if path == STREAM:
        event, result = last_sse(raw)
        assert event == "done", (len(wire.calls), result.get("error", {}).get("code"))
    else:
        result = json.loads(raw)
    original, retry = wire.calls
    assert old in original and old not in retry
    assert "이전.txt" in retry and "본문은 제공되지 않았습니다" in retry
    assert path != CHAT or (new in original and new in retry)
    assert old not in json.dumps(result, ensure_ascii=False)
    assert len(saved_turns(world.db)[0]) == 4
    wire.assert_one_charge()


async def expect_error(world, path, cid, **extra):
    status, raw = await asyncio.wait_for(post(world.app, path, body(cid, **extra)), timeout=10)
    if path == STREAM:
        event, payload = last_sse(raw)
        assert event == "error"
    else:
        assert status >= 400
        payload = json.loads(raw)
    assert "request_rejected" not in raw
    return payload["error"]["code"]


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize(("status", "code", "flag"), [
    (502, "upstream_client_error", None),  # no signal: quota or old server
    (502, "upstream_client_error", "true"),
    (502, "upstream_server_error", True),
    (502, "upstream_auth_failed", None),
    (504, "upstream_timeout", True),
    (429, "upstream_rate_limited", None),
    (401, "unauthorized", None),
    (403, "forbidden", None),
    (400, "invalid_request", None),
    (None, "connection_error", None),
])
async def test_other_errors_never_remove_prior_documents(world, path, status, code, flag):
    old = uuid4().hex
    cid = await first(world, await upload(world, old.encode()))
    wire = Wire(old, status=status, code=code, rejected=flag)
    wire.install(world)
    await expect_error(world, path, cid)
    assert len(wire.calls) == 1 and old in wire.calls[0]
    wire.assert_one_charge()


@pytest.mark.parametrize("path", [CHAT, STREAM])
@pytest.mark.parametrize("kind", ["quota", "unknown", "truncated", "malformed"])
async def test_no_replay_without_a_complete_final_refusal(world, path, kind, monkeypatch):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    wire = Wire(marker, rejected=None)
    if kind in ("truncated", "malformed"):
        prefix = json.dumps({"error": {"code": "upstream_client_error", "request_rejected": True}}).encode()
        if kind == "truncated":
            monkeypatch.setattr(b14_client, "MAX_B14_RESPONSE_BYTES", len(prefix))

        async def invalid(request):
            wire.calls.append(request.content.decode())
            return httpx.Response(502, content=prefix + b"{")

        monkeypatch.setattr(wire, "reply", invalid)
    else:
        # Both causes arrive as the same non-replayable public gateway error.
        wire.error["message"] = "Provider request refused"
        if kind == "quota":
            wire.error["reason_codes"] = ["upstream_insufficient_quota"]
    wire.install(world)
    assert await expect_error(world, path, cid) == "provider_server_error"
    assert len(wire.calls) == 1 and marker in wire.calls[0]
    wire.assert_one_charge()


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_the_second_refusal_is_final_and_removed_files_are_not_named(world, path):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode(), "revoked.txt"))
    wire = Wire(marker)
    wire.always = True
    wire.on_rejection = lambda: world.db.execute("DELETE FROM chat_attachment_links")
    wire.install(world)
    assert await expect_error(world, path, cid) == "provider_server_error"
    initial, retry = wire.calls
    assert marker in initial and "revoked.txt" in initial
    assert marker not in retry and "revoked.txt" not in retry
    wire.assert_one_charge()


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_omission_only_is_not_an_excuse_to_retry(world, path, monkeypatch):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode(), "skipped.txt"))
    monkeypatch.setattr("app.chat_attachment_followup.max_attachments_per_message", lambda: 0)
    wire = Wire(marker)
    wire.always = True
    wire.install(world)
    assert await expect_error(world, path, cid) == "provider_server_error"
    assert len(wire.calls) == 1 and marker not in wire.calls[0] and "skipped.txt" in wire.calls[0]
    wire.assert_one_charge()


async def test_current_document_alone_is_not_removed(world):
    marker = uuid4().hex
    current = await upload(world, marker.encode())
    wire = Wire(marker)
    wire.install(world)
    assert await expect_error(world, CHAT, None, attachments=[current]) == "provider_server_error"
    assert len(wire.calls) == 1 and marker in wire.calls[0]
    wire.assert_one_charge()


@pytest.mark.parametrize("kind", ["delta", "thought", "continuation"])
async def test_stream_never_retries_after_text_even_in_another_round(world, kind, monkeypatch):
    marker = uuid4().hex
    cid = await first(world, await upload(world, marker.encode()))
    attempts = []

    async def stream(messages, **kwargs):
        attempts.append(kwargs["additional_system_context"])
        if len(attempts) == 1:
            if kind == "continuation":
                yield ChatStreamEvent(delta_content=ANSWER + "\n[turn-status: in-progress] next: 계속")
                yield ChatStreamEvent(done=True)
                return
            if kind == "delta":
                yield ChatStreamEvent(delta_content=ANSWER)
            else:
                yield ChatStreamEvent(delta_thought=ANSWER)
        raise ChatRuntimeError(422, "input_too_long", "refused")

    monkeypatch.setattr(world.model, "stream_text_auto", stream)
    if kind == "continuation":
        # The first round was a whole answer: its extra round is not retried, and the answer stands.
        status, raw = await asyncio.wait_for(post(world.app, STREAM, body(cid)), timeout=10)
        assert status == 200 and last_sse(raw)[0] == "done"
        assert "event: error" not in raw and ANSWER in raw
    else:
        assert await expect_error(world, STREAM, cid) == "input_too_long"
    assert len(attempts) == (2 if kind == "continuation" else 1)
    assert all(marker in context for context in attempts)


@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_search_is_not_repeated_or_stripped_from_retry(world, path):
    marker, web = uuid4().hex, uuid4().hex
    cid = await first(world, await upload(world, marker.encode(), "old.txt"))
    wire = Wire(marker)
    wire.install(world)
    evidence = Evidence(id="ev_1", title="합성 자료", url="https://example.test/article", snippet=web,
                        provider="mock", retrieved_at="2000-01-01T00:00:00Z", source_type="search")
    if path == CHAT:
        search = AsyncMock(return_value=[evidence])
        world.app.state.grounded_chat = chat_routes.GroundedChatService(wire.client, SimpleNamespace(search=search))
        result = await ask(world, path, cid, tool="web_search")
    else:
        prepared = SimpleNamespace(context=web, evidence=[evidence])
        search = AsyncMock(return_value=SimpleNamespace(prepared=prepared, error=None))
        world.app.state.auto_grounding = SimpleNamespace(prepare=search)
        result = await ask(world, path, cid, web_search=True)
    search.assert_awaited_once()
    original, retry = [call for call in wire.calls if web in call]
    assert marker in original and marker not in retry and "old.txt" in retry
    assert all(web in call or marker not in call for call in wire.calls)
    assert result["evidence"]
    wire.assert_one_charge()

@pytest.mark.parametrize("path", [CHAT, STREAM])
async def test_repeated_refusal_stops_after_one_names_only_request(world, path, monkeypatch):
    old, recent = uuid4().hex, uuid4().hex
    cid = await first(world, await upload(world, old.encode(), "old.txt"),
                      await upload(world, recent.encode(), "recent.txt"))
    monkeypatch.setattr("app.chat_attachment_followup.max_attachments_per_message", lambda: 1)
    wire = Wire(recent)
    wire.always = True
    wire.install(world)
    assert await expect_error(world, path, cid) == "provider_server_error"
    initial, retry = wire.calls
    assert old not in initial and recent in initial
    assert old not in retry and recent not in retry
    assert "old.txt" in retry and "recent.txt" in retry
    assert retry.count("본문은 제공되지 않았습니다") == 1
    wire.assert_one_charge()
