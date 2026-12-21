"""#10202: a streaming reply that keeps arriving is not cut by a time wall.

Pinned here:

* a first token later than the attempt wall still arrives on the last streaming
  candidate, because it waits the generous stream first-token budget;
* after the first byte, only the gap between chunks bounds the stream: a reply
  that keeps arriving inside the idle gap completes past the attempt wall;
* a post-first-token stall still ends with the idle timeout;
* a short reply is unchanged.

No provider is contacted: MockTransport only, with scaled policy values.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.pilot.b14_timeout_policy import (
    ATTEMPT_TIMEOUT_ENV,
    CHAIN_BUDGET_ENV,
    FIRST_BYTE_TIMEOUT_ENV,
    STREAM_FIRST_TOKEN_TIMEOUT_ENV,
    STREAM_IDLE_TIMEOUT_ENV,
    ProviderAttemptTimeout,
    final_stream_attempt,
    iter_provider_response_bytes,
    send_provider_request,
)


class _DelayedStream(httpx.AsyncByteStream):
    def __init__(self, pieces: list[tuple[float, bytes]]) -> None:
        self.pieces = pieces

    async def __aiter__(self):
        for delay, chunk in self.pieces:
            if delay:
                await asyncio.sleep(delay)
            yield chunk


@pytest.fixture(autouse=True)
def _scaled_policy(monkeypatch):
    """Scaled production values: 15 s / 40 s / 120 s / 30 s -> 0.05 / 0.12 / 0.35 / 0.15."""
    monkeypatch.setenv(FIRST_BYTE_TIMEOUT_ENV, "0.05")
    monkeypatch.setenv(ATTEMPT_TIMEOUT_ENV, "0.12")
    monkeypatch.setenv(STREAM_FIRST_TOKEN_TIMEOUT_ENV, "0.35")
    monkeypatch.setenv(STREAM_IDLE_TIMEOUT_ENV, "0.15")
    monkeypatch.setenv(CHAIN_BUDGET_ENV, "0.20")


async def _read(pieces: list[tuple[float, bytes]]) -> bytes:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, stream=_DelayedStream(pieces))
    )
    async with httpx.AsyncClient(transport=transport) as client:
        response, started_at = await send_provider_request(
            client, "POST", "https://synthetic-provider.example/chat",
            json={"input": "offline fixture"},
        )
        try:
            return b"".join([
                chunk async for chunk in iter_provider_response_bytes(
                    response, started_at=started_at,
                )
            ])
        finally:
            await response.aclose()


@pytest.mark.asyncio
async def test_a_first_token_past_the_attempt_wall_is_not_cut():
    """0.18 s is past the 0.12 s attempt wall and inside the 0.35 s stream budget."""
    with final_stream_attempt(0.35):
        body = await _read([(0.18, b"data: first-token\n\n")])
    assert body == b"data: first-token\n\n"


@pytest.mark.asyncio
async def test_a_stream_that_keeps_arriving_past_the_attempt_wall_completes():
    pieces = [
        (0.0, b"data: one\n\n"),
        (0.05, b"data: two\n\n"),
        (0.05, b"data: three\n\n"),
        (0.05, b"data: four\n\n"),
    ]
    assert await _read(pieces) == (
        b"data: one\n\n" b"data: two\n\n" b"data: three\n\n" b"data: four\n\n"
    )


@pytest.mark.asyncio
async def test_a_stream_that_stalls_after_the_first_token_ends_with_idle_timeout():
    with pytest.raises(ProviderAttemptTimeout) as raised:
        await _read([(0.0, b"data: one\n\n"), (0.22, b"data: late\n\n")])
    assert raised.value.reason == "stream_idle"


@pytest.mark.asyncio
async def test_a_short_reply_is_returned_unchanged():
    assert await _read([(0.0, b"data: one\n\n"), (0.0, b"data: [DONE]\n\n")]) == (
        b"data: one\n\n" b"data: [DONE]\n\n"
    )
