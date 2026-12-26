"""A model connection that breaks in the middle fails as one that was never there, on every stream lane.

A real loopback server answers through the host binding and breaks where the test says.
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from padiem_ai_core import ExecutionRequest, StreamingExecutionRuntime
from padiem_ai_core.b14_execution import B14ChatRequest, B14ExecutionConfig, B14ExecutionError
from padiem_ai_core.b14_streaming import B14StreamingClient
from padiem_ai_core.contracts import AgentProfile
from padiem_ai_core.execution_runtime import ExecutionRuntimeError

from app import local_runtime
from app.cloudflare_transport import CloudflareB14ServiceBindingTransport


def _frame(text):
    payload = {"id": "r", "model": "m", "object": "chat.completion.chunk", "business14": {"route_mode": "s"},
               "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
    data = ("data: " + json.dumps(payload) + "\n\n").encode()
    return b"%x\r\n%s\r\n" % (len(data), data)


HEAD = b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"


class Server:
    """``breaks``: before the headers, after them, or after the first text; ``silent`` never speaks again."""

    def __init__(self, breaks):
        self.breaks, self.asked, self.left = breaks, 0, asyncio.Event()

    async def __aenter__(self):
        self.server = await asyncio.start_server(self._answer, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc):
        self.server.close()

    async def _answer(self, reader, writer):
        self.asked += 1
        await reader.readuntil(b"\r\n\r\n")
        if self.breaks != "before":
            writer.write(HEAD + (b"" if self.breaks == "headers" else _frame("가")))
            await writer.drain()
        if self.breaks == "silent":
            try:
                while await reader.read(65536):
                    pass
            except ConnectionError:
                pass
            self.left.set()
        writer.transport.abort()


def _client(server, *, timeout=30.0, wait=30.0):
    binding = local_runtime.LocalB14Binding(
        "http://127.0.0.1:%d" % server.port,
        values={local_runtime.B14_PROOF_SECRET_ENV: "synthetic-test-" + "x" * 40},
        client=httpx.AsyncClient(timeout=wait))
    return B14StreamingClient(
        B14ExecutionConfig(base_url="https://b14.internal", timeout_seconds=timeout),
        transport=CloudflareB14ServiceBindingTransport(binding=binding, request_factory=local_runtime.LocalRequest))


async def _read(client):
    texts = []
    with pytest.raises(B14ExecutionError) as error:
        async for event in client.stream(B14ChatRequest(model="m", messages=({"role": "user", "content": "q"},))):
            texts.append(event.delta_content)
    return texts, (error.value.code, error.value.retryable, error.value.upstream_status_code)


@pytest.mark.parametrize("breaks, texts", [("before", []), ("headers", []), ("text", ["가"])])
async def test_a_broken_connection_is_the_same_failure_wherever_it_breaks(breaks, texts):
    async with Server(breaks) as server:
        assert await _read(_client(server)) == (texts, ("upstream_unavailable", True, None))
        assert server.asked == 1


async def test_a_socket_wait_that_runs_out_in_the_answer_is_that_failure_too():
    async with Server("silent") as server:
        assert await _read(_client(server, wait=0.3)) == (["가"], ("upstream_unavailable", True, None))
        await asyncio.wait_for(server.left.wait(), 5)


async def test_a_model_that_falls_silent_is_a_timeout_and_its_connection_is_closed():
    async with Server("silent") as server:
        assert await _read(_client(server, timeout=1.0)) == (["가"], ("upstream_timeout", True, None))
        await asyncio.wait_for(server.left.wait(), 5)


@pytest.mark.parametrize("breaks", ["before", "headers", "text"])
async def test_the_ordinary_chat_stream_ends_with_the_same_error(breaks):
    async with Server(breaks) as server:
        runtime = StreamingExecutionRuntime(app_id="padiem-chat", b14_stream_client=_client(server))
        request = ExecutionRequest(
            agent=AgentProfile(
                id="chat", title="t", description="d", system_instruction=None, task_type="general",
                optimize_for="balanced", max_tokens=None, model_policy={"model": "m"}),
            messages=({"role": "user", "content": "q"},))
        finished = []
        with pytest.raises(ExecutionRuntimeError) as error:
            async for event in runtime.stream(request):
                finished.append(event.done)
        assert (error.value.code, error.value.retryable) == ("upstream_unavailable", True)
        assert True not in finished and server.asked == 1
