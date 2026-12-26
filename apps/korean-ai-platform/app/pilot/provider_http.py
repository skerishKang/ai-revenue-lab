"""Connection ownership for the native ASGI host. Never cache caller credentials."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, nullcontext
from contextvars import ContextVar
from hashlib import sha256
from http.cookiejar import CookieJar
import os
from typing import Any
from urllib.request import getproxies

import httpx


class ConnectionNote:
    """One request or rank, including child tasks. Record the last wire attempt."""

    value = "unknown"

    def __enter__(self):
        self.token = _note.set(self)
        return self

    def __exit__(self, *exc):
        _note.reset(self.token)


_note: ContextVar[ConnectionNote | None] = ContextVar("provider_connection", default=None)


def connection_status() -> str:
    note = _note.get()
    return note.value if note is not None else "unknown"


def mark_connection(request: httpx.Request) -> None:
    note = _note.get()
    if note is None or "trace" in request.extensions:
        return
    note.value = "unknown"
    fresh = False

    async def observe(event, info):
        nonlocal fresh
        if event == "connection.connect_tcp.started":
            fresh = True
        elif event == "http11.send_request_headers.started":
            note.value = "first" if fresh else "reused"

    request.extensions["trace"] = observe


class _NoCookies(CookieJar):
    def extract_cookies(self, response, request) -> None:
        # Ignore Set-Cookie at extraction, not after another request can see it.
        return None


class _ResponseStream(httpx.AsyncByteStream):
    """Keep access to the raw iterator when SSE ends before HTTP framing."""

    def __init__(self, stream: httpx.AsyncByteStream) -> None:
        self.stream = stream
        self.iterator = stream.__aiter__()

    def __aiter__(self):
        return self.iterator

    async def aclose(self) -> None:
        await self.stream.aclose()


async def _track_stream(response: httpx.Response) -> None:
    if isinstance(response.stream, httpx.AsyncByteStream):
        response.stream = _ResponseStream(response.stream)


async def finish_sse(response: httpx.Response) -> None:
    """Consume an immediately available HTTP end marker, never drain a body.

    The consumer may stop on the terminal event. HTTP/1.1 needs its own end
    marker before close to release a reusable socket. If another read would
    block, there is more data, or the peer is gone, discard the socket instead.
    """
    stream = response.stream
    if response.is_closed or not isinstance(stream, _ResponseStream):
        return
    try:
        async with asyncio.timeout_at(asyncio.get_running_loop().time()):
            await anext(stream.iterator, None)
    except (TimeoutError, httpx.RequestError, OSError):
        # A completed SSE answer must not become a retry on a late disconnect.
        return
    finally:
        await response.aclose()


class ProviderPool:
    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.clients: dict[tuple, httpx.AsyncClient] = {}
        self.stack = AsyncExitStack()
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True
        self.clients.clear()
        await self.stack.aclose()


_current: ContextVar[ProviderPool | None] = ContextVar("provider_pool", default=None)


class ProviderConnections:
    """ASGI lifespan and HTTP run in sibling tasks. Only the latter binds a pool."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.pools: dict[asyncio.AbstractEventLoop, ProviderPool] = {}

    async def __call__(self, scope, receive, send):
        loop = asyncio.get_running_loop()
        if scope["type"] == "lifespan":
            pool = self.pools[loop] = ProviderPool()

            async def close_pool():
                if self.pools.get(loop) is pool:
                    del self.pools[loop]
                if not pool.closed:
                    await pool.aclose()

            async def send_lifespan(message):
                if message["type"] == "lifespan.shutdown.complete":
                    await close_pool()
                await send(message)

            try:
                await self.app(scope, receive, send_lifespan)
            finally:
                await close_pool()
            return

        token = _current.set(self.pools.get(loop))
        try:
            with ConnectionNote():
                await self.app(scope, receive, send)
        finally:
            _current.reset(token)


def _connection_key(provider, url, timeout):
    # Only registered endpoints reach here. Include the entire path/query and
    # the same system proxy/bypass and CA inputs used by the default client.
    # Do not retain URLs (including proxy userinfo) in the index.
    inputs = (url, sorted(getproxies().items()), os.getenv("SSL_CERT_FILE"), os.getenv("SSL_CERT_DIR"))
    return provider, tuple(timeout.as_dict().items()), sha256(repr(inputs).encode()).digest()


def provider_client(provider: str | None, url: str, *, timeout: httpx.Timeout,
                    transport=None, **options):
    """Only share the default verified, no-redirect profile during host lifespan.

    Caller keys, injected transports, custom proxy/TLS/redirect settings and
    standalone calls keep their own short-lived client. No default auth/headers.
    """
    pool = _current.get()
    if (not provider or transport is not None or options or pool is None
            or pool.closed or pool.loop is not asyncio.get_running_loop()):
        client = httpx.AsyncClient(timeout=timeout, transport=transport, **options)
        client.cookies.jar = _NoCookies()
        return client

    key = _connection_key(provider, url, timeout)
    # No await between lookup and publication on the owning loop.
    if key not in pool.clients:
        client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
        client.cookies.jar = _NoCookies()
        client.event_hooks["response"].append(_track_stream)
        pool.stack.push_async_callback(client.aclose)
        pool.clients[key] = client
    return nullcontext(pool.clients[key])
