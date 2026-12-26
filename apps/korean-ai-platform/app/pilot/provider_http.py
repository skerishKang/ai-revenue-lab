"""Connection ownership for the native ASGI host. Never cache caller credentials."""
from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, nullcontext
from contextvars import ContextVar
from copy import copy
from dataclasses import dataclass
from functools import partial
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


@dataclass
class _WireAttempt:
    note: ConnectionNote | None
    caller_trace: Any
    fresh: bool = False
    posting: bool = False
    sent: bool = False

    async def __call__(self, event, info):
        if event == "connection.connect_tcp.started":
            self.fresh = True
        elif event == "http11.send_request_headers.started":
            # A proxy CONNECT is not the caller's POST.
            self.posting = getattr(info.get("request"), "method", None) == b"POST"
            if self.posting and self.note is not None:
                self.note.value = "first" if self.fresh else "reused"
        elif event == "http11.send_request_body.complete":
            self.sent = self.posting
        if self.caller_trace is not None:
            await self.caller_trace(event, info)


def mark_connection(request: httpx.Request) -> None:
    note = _note.get()
    if note is not None:
        note.value = "unknown"
    request.extensions["trace"] = _WireAttempt(note, request.extensions.get("trace"))


def post_sent(source: httpx.Request | httpx.Response | httpx.RequestError | None) -> bool:
    try:
        request = source if isinstance(source, httpx.Request) else getattr(source, "request", None)
    except RuntimeError:
        # A response or transport error may have no attached request.
        return False
    attempt = request.extensions.get("trace") if request is not None else None
    return isinstance(attempt, _WireAttempt) and attempt.sent


def lost_post_reply(error: BaseException) -> bool:
    """A complete POST followed by a broken read is unsafe to repeat on this route."""
    cause = error.__cause__
    timeout = error if isinstance(error, TimeoutError) else cause
    if isinstance(timeout, TimeoutError):
        return getattr(timeout, "lost_post_reply", False)
    if isinstance(cause, (httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError)):
        return post_sent(cause)
    return False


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


def _connection_key(provider, url):
    # Use the same origin normalization as the transport, including default ports.
    # Paths and queries are request data. Never retain proxy credentials here.
    target = httpx.URL(url)
    origin = (target.scheme, target.raw_host, target.port)
    inputs = (origin, sorted(getproxies().items()), os.getenv("SSL_CERT_FILE"), os.getenv("SSL_CERT_DIR"))
    return provider, sha256(repr(inputs).encode()).digest()


@dataclass(frozen=True)
class ProviderBorrow:
    """A request timeout override, never a mutation of the shared client."""

    client: httpx.AsyncClient
    timeout: httpx.Timeout


def _buffered_close(entry) -> bool:
    # A paused asyncio transport can already have taken the TLS close
    # notice off the socket. Never read or retry to discover a disconnect.
    stream = getattr(getattr(entry, "_connection", None), "_network_stream", None)
    socket = getattr(getattr(stream, "_stream", None), "transport_stream", None)
    transport = getattr(socket, "_transport", None)
    ready = getattr(getattr(socket, "_protocol", None), "read_event", None)
    # On the Windows proactor -1 means no pending read, 0 means EOF.
    return getattr(transport, "_pending_data_length", -1) >= 0 or (ready is not None and ready.is_set())


def _checked_connection(create, origin):
    """Check the assigned connection when the waiter resumes, before any write."""
    entry = create(origin)
    send = entry.handle_async_request

    async def handle(request):
        if entry.is_idle() and (entry.has_expired() or _buffered_close(entry)):
            from httpcore import ConnectionNotAvailable

            await entry.aclose()
            # Let the original pool reassign this unsent request.
            raise ConnectionNotAvailable()
        return await send(request)

    entry.handle_async_request = handle
    return entry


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

    key = _connection_key(provider, url)
    # No await between lookup and publication on the owning loop.
    if key not in pool.clients:
        from httpx._config import DEFAULT_LIMITS

        # Limits() alone would remove both of the client's connection caps.
        limits = copy(DEFAULT_LIMITS)
        limits.keepalive_expiry = 30.0  # tier-limit-keep: 3 호출 간격을 덮되 서버의 유휴 종료보다 짧게 유지
        client = httpx.AsyncClient(timeout=timeout, follow_redirects=False, limits=limits)
        client.cookies.jar = _NoCookies()
        select = getattr(client, "_transport_for_url", None)
        if select is not None:
            connections = getattr(select(httpx.URL(url)), "_pool", None)
            if connections is not None:
                connections.create_connection = partial(_checked_connection, connections.create_connection)
        client.event_hooks["response"].append(_track_stream)
        pool.stack.push_async_callback(client.aclose)
        pool.clients[key] = client
    client = pool.clients[key]
    if timeout != client.timeout:
        return nullcontext(ProviderBorrow(client, httpx.Timeout(timeout)))
    return nullcontext(client)
