"""The host hands a model answer on while it is still being written.

``LocalB14Binding`` read the whole answer before returning, so the first letter
reached Chat only when the last one was ready. These tests hold the model's
second letter back until the first has been read.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app import local_runtime as rt
from app.cloudflare_transport import CloudflareReadableByteStream

ORIGIN = "http://127.0.0.1:8789"
STREAM_URL = "https://b14.internal/api/pilot/v1/chat/completions/stream-preview"
COMPLETED_URL = "https://b14.internal/api/pilot/v1/chat/completions"


class _SlowAnswer(httpx.AsyncByteStream):
    def __init__(self, chunks, *, error: Exception | None = None) -> None:
        self.chunks, self.error = chunks, error
        self.gate = asyncio.Event()
        self.sent: list[bytes] = []
        self.closed = 0

    async def __aiter__(self):
        for index, chunk in enumerate(self.chunks):
            if index:
                await self.gate.wait()
            self.sent.append(chunk)
            yield chunk
        if self.error is not None:
            raise self.error

    async def aclose(self) -> None:
        self.closed += 1


def _binding(answer, *, status: int = 200) -> rt.LocalB14Binding:
    def handler(request):
        return httpx.Response(status, headers={"content-type": "text/event-stream"}, stream=answer)

    return rt.LocalB14Binding(
        ORIGIN, values={rt.B14_PROOF_SECRET_ENV: "synthetic-test-" + "x" * 40},
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def _request(url: str = STREAM_URL) -> rt.LocalRequest:
    return rt.LocalRequest(url, method="POST", body=b'{"stream":true}')


@pytest.mark.asyncio
async def test_first_letter_is_readable_before_the_answer_ends() -> None:
    answer = _SlowAnswer([b"one", b"two"])
    response = await asyncio.wait_for(_binding(answer).fetch(_request()), 2)
    body = aiter(CloudflareReadableByteStream(response.body))
    assert await asyncio.wait_for(anext(body), 2) == b"one"
    assert answer.sent == [b"one"]
    answer.gate.set()
    assert [chunk async for chunk in body] == [b"two"]
    assert answer.closed == 1


@pytest.mark.asyncio
async def test_stopping_mid_answer_closes_the_model_connection() -> None:
    answer = _SlowAnswer([b"one", b"two"])
    response = await asyncio.wait_for(_binding(answer).fetch(_request()), 2)
    stream = CloudflareReadableByteStream(response.body)
    assert await asyncio.wait_for(anext(aiter(stream)), 2) == b"one"
    await stream.aclose()
    assert answer.sent == [b"one"] and answer.closed == 1


@pytest.mark.asyncio
async def test_an_answer_nobody_reads_does_not_hold_its_connection() -> None:
    answer = _SlowAnswer([b"busy", b"more"])
    response = await asyncio.wait_for(_binding(answer, status=503).fetch(_request()), 2)
    assert response.status == 503
    await CloudflareReadableByteStream(response.body).aclose()
    assert answer.closed == 1


@pytest.mark.asyncio
async def test_a_connection_lost_mid_answer_is_an_error_not_an_end() -> None:
    answer = _SlowAnswer([b"one"], error=httpx.ReadError("lost"))
    response = await _binding(answer).fetch(_request())
    received = []
    with pytest.raises(httpx.HTTPError):
        async for chunk in CloudflareReadableByteStream(response.body):
            received.append(chunk)
    assert received == [b"one"] and answer.closed >= 1


@pytest.mark.asyncio
async def test_a_completed_answer_is_still_read_whole() -> None:
    answer = _SlowAnswer([b"{", b"}"])
    answer.gate.set()
    response = await _binding(answer).fetch(_request(COMPLETED_URL))
    assert isinstance(response.body, rt.LocalByteStream)
    assert (await response.body.getReader().read()).value == b"{}"
    assert answer.closed == 1
