"""Exercise the host's real request boundary against a loopback TLS peer only."""
import asyncio
from contextlib import aclosing, asynccontextmanager
from contextvars import ContextVar
import json
import secrets
import ssl
import subprocess
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import local_runtime
from app.pilot import platform
from app.pilot.platform_secrets import CredentialSource


@pytest.fixture(scope="module")
def certificate(tmp_path_factory):
    root = tmp_path_factory.mktemp("provider-tls")
    cert, key = root / "cert.pem", root / "key.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
         "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
         "-keyout", str(key), "-out", str(cert)],
        timeout=15, check=True, capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    return ctx, str(cert)


class Peer:
    def __init__(self):
        self.origin = ""
        self.keys: dict[str, str] = {}
        self.sockets = []
        self.posts = []
        self.handled = set()
        self.mode = "normal"

    async def accept(self, reader, writer):
        number = len(self.sockets)
        self.sockets.append(writer)
        self.handled.add(asyncio.current_task())
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                headers = httpx.Headers([
                    (name, value.strip()) for name, value in
                    (line.split(b":", 1) for line in head.splitlines()[1:] if line)
                ])
                body = json.loads(await reader.readexactly(int(headers["content-length"])))
                self.posts.append((number, headers, body))
                if self.mode == "disconnect":
                    return
                if self.mode in {"stall", "stall_body"}:
                    if self.mode == "stall_body":
                        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
                        await writer.drain()
                    await reader.read()
                    return
                if self.mode == "unavailable":
                    self.mode = "normal"
                    writer.write(b"HTTP/1.1 503 Unavailable\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    continue
                if self.mode == "reject":
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: %d\r\n\r\n"
                                 % (platform.MAX_RESPONSE_BYTES + 1))
                    await writer.drain()
                    continue
                stream = body.get("stream") or "contents" in body
                if "contents" in body:
                    payload = b'data: {"candidates":[{"content":{"parts":[{"text":"ok"}]},"finishReason":"STOP"}]}\n\n'
                elif stream:
                    payload = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
                    if self.mode != "pause":
                        payload += b"data: [DONE]\n\n"
                else:
                    payload = b'{"choices":[{"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}'
                writer.write(b"HTTP/1.1 200 OK\r\nSet-Cookie" + b": local=value; Path=/\r\n")
                if stream:
                    writer.write(b"Content-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")
                    writer.write(b"%x\r\n" % len(payload) + payload + b"\r\n")
                    if self.mode == "normal":
                        writer.write(b"0\r\n\r\n")
                else:
                    writer.write(b"Content-Length: %d\r\n\r\n" % len(payload) + payload)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        finally:
            writer.close()
            self.handled.discard(asyncio.current_task())

    @property
    def ids(self):
        return [number for number, _, _ in self.posts]

    def args(self, supplier="one") -> dict[str, Any]:
        return dict(model_id="probe", upstream_model="probe", provider=supplier,
                    platform_provider_id=supplier, messages=[{"role": "user", "content": "local"}])

    async def complete(self, supplier="one", **options):
        result = await platform.call_platform_chat_completions(**self.args(supplier), **options)
        assert result["choices"][0]["message"]["content"] == "ok"

    async def stream(self, **options):
        async with aclosing(platform.stream_platform_chat_completions(**self.args(), **options)) as events:
            async for event in events:
                if event.done:
                    return
        pytest.fail("missing terminal frame")


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(local_runtime, "build_local_env", SimpleNamespace)
    monkeypatch.setattr(local_runtime, "credential_binding_names", lambda: ())

    async def endpoint(scope, receive, send):
        if scope["type"] == "lifespan":
            await receive()
            await send({"type": "lifespan.startup.complete"})
            await receive()
            await send({"type": "lifespan.shutdown.complete"})
        else:
            await scope["call"]()

    return local_runtime.LocalRequestScopeMiddleware(endpoint)


@asynccontextmanager
async def running(host, *, clients=()):
    incoming, outgoing = asyncio.Queue(), asyncio.Queue()

    async def send(message):
        if message["type"] == "lifespan.shutdown.complete":
            assert all(client.is_closed for client in clients)
        await outgoing.put(message)

    await incoming.put({"type": "lifespan.startup"})
    task = asyncio.create_task(host({"type": "lifespan"}, incoming.get, send))

    async def invoke(call):
        await host({"type": "http", "path": "/test", "call": call}, incoming.get, outgoing.put)

    try:
        assert (await outgoing.get())["type"] == "lifespan.startup.complete"
        yield invoke
    finally:
        await incoming.put({"type": "lifespan.shutdown"})
        await task
        assert outgoing.get_nowait()["type"] == "lifespan.shutdown.complete"


@asynccontextmanager
async def loopback(certificate, monkeypatch):
    ctx, cert = certificate
    peer = Peer()
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setenv("SSL_CERT_FILE", cert)
    monkeypatch.setattr(platform, "_provider_mode", lambda: "live")
    peer.keys = {name: secrets.token_hex() for name in ("one", "two")}
    monkeypatch.setattr(platform, "resolve_secret", lambda spec: peer.keys[spec.provider_id])
    async with asyncio.timeout(15), await asyncio.start_server(peer.accept, "127.0.0.1", 0, ssl=ctx) as server:
        peer.origin = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1"
        monkeypatch.setattr(platform, "get_platform_provider", lambda name: SimpleNamespace(
            provider_id=name, credential_source=CredentialSource.PLATFORM_SECRET,
            credential_binding_name="TEST_ONLY", base_origin=peer.origin,
            extra_headers=(), stream_done_on_finish=False,
        ))
        try:
            yield peer
        finally:
            for writer in peer.sockets:
                writer.close()
            await asyncio.gather(*peer.handled)


@pytest.mark.asyncio
async def test_stream_and_tool_selection_share_completed_connections(host, certificate, monkeypatch):
    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        tools = [{"type": "function", "function": {"name": "probe", "parameters": {"type": "object"}}}]
        await invoke(lambda: peer.complete(tools=tools, tool_choice="auto"))
        assert peer.posts[0][2]["tools"] == tools
        await invoke(peer.stream)
        await invoke(peer.stream)
        await invoke(peer.complete)
        assert peer.ids == [0, 0, 0, 0]


@pytest.mark.asyncio
@pytest.mark.parametrize("byok", ["completed", "stream", "legacy"])
async def test_member_is_never_on_a_service_or_another_members_socket(host, certificate, monkeypatch, byok):
    from app.pilot import provider
    from app.pilot.user_credential import UserCredential

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        messages = peer.args()["messages"]
        members = [secrets.token_hex() for _ in range(2)]

        async def personal(key):
            if byok == "legacy":
                await provider.call_chat_completions(key, messages, base_url=peer.origin.removesuffix("/v1"),
                                                     upstream_model="probe", response_model="probe")
                return
            credential = UserCredential("one", "probe", peer.origin, ("127.0.0.1",), "chat/completions", key)
            args: dict[str, Any] = dict(credential=credential, messages=messages)
            if byok == "completed":
                await platform.call_user_credential_chat_completions(**args)
            else:
                async with aclosing(platform.stream_user_credential_chat_completions(**args)) as events:
                    assert any(event.done for event in [item async for item in events])

        await invoke(peer.complete)
        for member in members:
            await invoke(lambda key=member: personal(key))
        await invoke(peer.complete)
        assert peer.ids == [0, 1, 2, 0]
        check_credentials(peer, [peer.keys["one"], *members, peer.keys["one"]])


def check_credentials(peer, expected):
    actual = [headers.get_list("authorization") for _, headers, _ in peer.posts]
    match = actual == [[f"Bearer {value}"] for value in expected]
    assert match, "incorrect or multiple authorization headers"
    assert all("cookie" not in headers for _, headers, _ in peer.posts)


@pytest.mark.asyncio
async def test_rotated_service_key_other_supplier_and_request_headers(host, certificate, monkeypatch):
    clients = []
    async with loopback(certificate, monkeypatch) as peer, running(host, clients=clients) as invoke:
        original = peer.keys["one"]
        native = httpx.AsyncClient

        def track(**options):
            client = native(**options)
            clients.append(client)
            return client

        monkeypatch.setattr(httpx, "AsyncClient", track)
        with monkeypatch.context() as once:
            make = platform._request_headers
            once.setattr(platform, "_request_headers", lambda *a, **kw: {**make(*a, **kw), "X-Only": "once"})
            await invoke(peer.complete)
        peer.keys["one"] = secrets.token_hex()
        await invoke(peer.stream)
        await invoke(lambda: peer.complete("two"))
        await invoke(peer.complete)
        assert peer.ids == [0, 0, 1, 0]
        check_credentials(peer, [original, peer.keys["one"], peer.keys["two"], peer.keys["one"]])
        assert [h.get("X-Only") for _, h, _ in peer.posts] == ["once", None, None, None]
        assert len(clients) == 2
        assert all(not client.cookies and client.auth is None for client in clients)
        assert all(not {"authorization", "x-only", "cookie"}.intersection(client.headers) for client in clients)
    assert all(client.is_closed for client in clients)


@pytest.mark.asyncio
@pytest.mark.parametrize("option", ["completed", "stream_options", "reasoning_effort", "response_format"])
async def test_oversized_rejection_releases_socket_before_shutdown(host, certificate, monkeypatch, option):
    from app.pilot import reasoning_policy
    from app.pilot.errors import UpstreamResponseTooLarge

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        peer.mode = "reject"
        effort = "low" if option in {"completed", "reasoning_effort"} else None
        monkeypatch.setattr(reasoning_policy, "reasoning_effort_for_model", lambda _: effort)
        monkeypatch.setattr(platform, "stream_usage_option_enabled", lambda _: option == "stream_options")
        responses = []
        send = platform.send_provider_request

        async def capture(*args, **kwargs):
            response, started = await send(*args, **kwargs)
            responses.append(response)
            return response, started

        monkeypatch.setattr(platform, "send_provider_request", capture)
        with pytest.raises(UpstreamResponseTooLarge):
            if option == "completed":
                await invoke(peer.complete)
            elif option == "response_format":
                await invoke(lambda: peer.stream(response_format={"type": "json_object"}))
            else:
                await invoke(peer.stream)
        assert peer.ids == [0]
        assert (reasoning_policy.REASONING_FIELD if effort else option) in peer.posts[0][2]
        assert responses[0].is_closed
        await peer.sockets[0].wait_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [True, False])
async def test_lost_reply_is_not_replayed(host, certificate, monkeypatch, stream):
    from app.pilot.errors import UpstreamServerError
    from app.pilot.prestream_retry import is_prestream_retryable

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        await invoke(peer.complete)
        peer.mode = "disconnect"
        with pytest.raises(UpstreamServerError) as lost:
            await invoke(peer.stream if stream else peer.complete)
        assert peer.ids == [0, 0]
        assert lost.value.code == "upstream_server_error"
        assert not is_prestream_retryable(lost.value)
        assert is_prestream_retryable(UpstreamServerError())
        peer.mode = "normal"
        await invoke(peer.complete)
        assert peer.ids == [0, 0, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["cancel", "unread", "missing_end"])
async def test_abandoned_socket_released_without_waiting_for_more(host, certificate, monkeypatch, mode):
    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        peer.mode = "pause" if mode != "missing_end" else mode
        if mode == "unread":
            async def stop():
                async with aclosing(platform.stream_platform_chat_completions(**peer.args())) as events:
                    assert (await anext(events)).delta_content == "ok"

            await invoke(stop)
        elif mode == "cancel":
            delivered = asyncio.Event()

            async def listen():
                async with aclosing(platform.stream_platform_chat_completions(**peer.args())) as events:
                    assert (await anext(events)).delta_content == "ok"
                    delivered.set()
                    await anext(events)

            pending = asyncio.create_task(invoke(listen))
            await delivered.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            await invoke(peer.stream)
        peer.mode = "normal"
        await invoke(peer.complete)
        await invoke(peer.complete)
        assert peer.ids == [0, 1, 1]


async def deliver_close(writer, stream):
    socket = stream._stream.transport_stream
    writer.close()
    # A graceful TLS close waits for its peer; wait for delivery of
    # the notice on the client, not for that handshake to finish.
    while not (stream.get_extra_info("is_readable") or socket._protocol.read_event.is_set()
               or getattr(socket._transport, "_pending_data_length", -1) >= 0):
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["close_notify", "buffered", "assigned", "assigned_raw"])
async def test_queued_post_checks_connection_at_reuse(host, certificate, monkeypatch, ending):
    from app.pilot.provider_http import provider_client

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        url = peer.origin + "/chat/completions"

        async def hold_slot():
            async with provider_client("one", url, timeout=platform.build_provider_http_timeout()) as client:
                assert isinstance(client, httpx.AsyncClient)
                pool = getattr(client._transport_for_url(httpx.URL(url)), "_pool")
                monkeypatch.setattr(pool, "_max_connections", 1)
                async with asyncio.TaskGroup() as tasks, client.stream("POST", url, json={}) as response:
                    # Finish the HTTP frame but hold the slot until context exit.
                    assert isinstance(response.stream, httpx.AsyncByteStream)
                    received = b"".join([part async for part in response.stream])
                    assert len(received) == int(response.headers["content-length"])
                    entry, = pool.connections
                    tasks.create_task(peer.complete())
                    while not any(r.is_queued() for r in pool._requests):
                        await asyncio.sleep(0)
                    assert not entry.is_idle() and peer.ids == [0]
                    stream = entry._connection._network_stream
                    queued = pool._requests[-1]
                    if ending == "close_notify":
                        await deliver_close(peer.sockets[0], stream)
                    elif ending == "assigned_raw":
                        original = stream.get_extra_info
                        assert not original("is_readable")

                        def get_extra_info(name):
                            if name == "is_readable":
                                return entry.is_idle() and not queued.is_queued()
                            return original(name)

                        monkeypatch.setattr(stream, "get_extra_info", get_extra_info)
                    else:
                        # Keep TCP live. Only the idle asyncio signal changes.
                        assert not stream.get_extra_info("is_readable")
                        ready = stream._stream.transport_stream._protocol.read_event
                        monkeypatch.setattr(ready, "is_set", lambda: entry.is_idle() and (
                            ending == "buffered" or not queued.is_queued()))

        await invoke(hold_slot)
        assert peer.ids == [0, 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["abort", "close_notify"])
async def test_idle_close_and_deferred_log_observe_real_connections(
    host, certificate, monkeypatch, caplog, ending,
):
    from app.pilot import gateway, stream_gateway
    from app.pilot.provider_http import provider_client

    async def save(record):
        return "ok"

    caplog.set_level("INFO")
    for module in (gateway, stream_gateway):
        monkeypatch.setattr(module, "record_call", save)
    record = SimpleNamespace(request_id="local", log_id="local", outcome="ok", attempt_count=1)
    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        async def one():
            await asyncio.wait_for(peer.complete(), timeout=5)
            gateway._write_ledger_record("local", record)

        async def two():
            await peer.stream()
            stream_gateway._enqueue_ledger(record)

        async def close_idle():
            writer = peer.sockets[0]
            if ending == "abort":
                writer.transport.abort()
                await writer.wait_closed()
                return
            url = peer.origin + "/chat/completions"
            async with provider_client("one", url, timeout=platform.build_provider_http_timeout()) as client:
                transport = getattr(client, "_transport")
                entry, = transport._pool.connections
                await deliver_close(writer, entry._connection._network_stream)

        await invoke(one)
        await invoke(two)
        await invoke(close_idle)
        await invoke(one)
        await peer.sockets[0].wait_closed()
        assert peer.ids == [0, 0, 1]
        rows = [r.getMessage() for r in caplog.records if r.getMessage().startswith("b14_ledger ")]
        assert rows == ["b14_ledger request_id=local log_id=local outcome=ok attempts=1 status=ok connection=" + v
                        for v in ("first", "reused", "first")]


def test_same_host_two_event_loops_shutdown_and_restart(host, certificate, monkeypatch):
    async def cycle():
        async with loopback(certificate, monkeypatch) as peer:
            for _ in range(2):
                async with running(host) as invoke:
                    await invoke(peer.complete)
                    await invoke(peer.complete)
                await asyncio.gather(*peer.handled)
            assert peer.ids == [0, 0, 1, 1]

    asyncio.run(cycle())
    asyncio.run(cycle())


@pytest.mark.asyncio
async def test_idle_window_preserves_connection_caps(host, certificate, monkeypatch):
    from httpx._config import DEFAULT_LIMITS
    from app.pilot.provider_http import connection_status

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        actual = []
        original = httpx.AsyncClient
        defaults = (DEFAULT_LIMITS.max_connections, DEFAULT_LIMITS.max_keepalive_connections,
                    DEFAULT_LIMITS.keepalive_expiry)

        def track(**options):
            actual.append(options.get("limits", DEFAULT_LIMITS))
            return original(**options)

        async def call(operation, expected):
            await operation()
            assert connection_status() == expected

        monkeypatch.setattr(httpx, "AsyncClient", track)
        await invoke(lambda: call(peer.stream, "first"))
        await asyncio.sleep(6)
        await invoke(lambda: call(peer.complete, "reused"))
        await invoke(lambda: call(peer.stream, "reused"))
        assert peer.ids == [0, 0, 0]
        limits, = actual
        assert limits.keepalive_expiry == 30
        assert (limits.max_connections, limits.max_keepalive_connections) == defaults[:2]
        assert DEFAULT_LIMITS.keepalive_expiry == defaults[2]


@pytest.mark.asyncio
async def test_request_timeouts_and_connection_profiles(host, certificate, monkeypatch):
    from app.pilot.b14_timeout_policy import build_provider_http_timeout, send_provider_request
    from app.pilot.provider_http import provider_client

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        timeout = build_provider_http_timeout()
        url = peer.origin + "/chat/completions"

        async def check():
            async with provider_client("one", url, timeout=timeout) as original:
                assert isinstance(original, httpx.AsyncClient)
                for profile in (timeout, httpx.Timeout(timeout)):
                    async with provider_client("one", url, timeout=profile) as shared:
                        assert shared is original
                        response, _ = await send_provider_request(shared, "POST", url, json={})
                        async with aclosing(response):
                            await response.aread()
                            assert response.cookies.get("local") == "value"
                            assert response.request.extensions["timeout"] == profile.as_dict()
                        assert not shared.cookies
                for field in timeout.as_dict():
                    other = httpx.Timeout(**{**timeout.as_dict(), field: None})
                    async with provider_client("one", url, timeout=other) as different:
                        assert different is not original
                        response, _ = await send_provider_request(different, "POST", url, json={})
                        async with aclosing(response):
                            await response.aread()
                            assert response.request.extensions["timeout"] == other.as_dict()
                        assert original.timeout.as_dict() == timeout.as_dict()
                override = httpx.Timeout(3, read=4, write=5, pool=6)
                async with provider_client("one", url, timeout=httpx.Timeout(2)) as borrowed:
                    response, _ = await send_provider_request(
                        borrowed, "POST", url, json={}, timeout=override,
                    )
                    async with aclosing(response):
                        await response.aread()
                        assert response.request.extensions["timeout"] == override.as_dict()
                    assert original.timeout.as_dict() == timeout.as_dict()
                for same_origin in (url + "/other", url + "?q=private"):
                    async with provider_client("one", same_origin, timeout=timeout) as shared:
                        assert shared is original
                for other_url in (url.replace("127.0.0.1", "localhost"),
                                  url.replace("https:", "http:"), "https://127.0.0.1/other"):
                    async with provider_client("one", other_url, timeout=timeout) as different:
                        assert different is not original
                async with provider_client("one", "https://EXAMPLE.test:443/a", timeout=timeout) as first:
                    async with provider_client("one", "https://example.test/b", timeout=timeout) as second:
                        assert second is first
                assert not original.follow_redirects
                for option in ({"follow_redirects": True}, {"proxy": peer.origin},
                               {"verify": ssl.create_default_context(cafile=certificate[1])},
                               {"trust_env": False}):
                    async with provider_client("one", url, timeout=timeout, **option) as isolated:
                        assert isinstance(isolated, httpx.AsyncClient)
                        assert isolated is not original
                    assert isolated.is_closed
                for name, value in (("https_proxy", peer.origin), ("SSL_CERT_DIR", str(certificate[1]))):
                    with monkeypatch.context() as env:
                        env.setenv(name, value)
                        async with provider_client("one", url, timeout=timeout) as different:
                            assert different is not original

        await invoke(check)
        assert peer.ids == [0, 0] + [0] * len(timeout.as_dict()) + [0]


@pytest.mark.asyncio
async def test_overlapping_borrows_keep_independent_deadlines(host, certificate, monkeypatch):
    from app.pilot.b14_timeout_policy import send_provider_request
    from app.pilot.provider_http import provider_client

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        url = peer.origin + "/chat/completions"
        both = asyncio.Barrier(2)

        async def borrow(profile):
            async with provider_client("one", url, timeout=profile) as client:
                await both.wait()
                response, _ = await send_provider_request(client, "POST", url, json={})
                async with aclosing(response):
                    await response.aread()
                    assert response.request.extensions["timeout"] == profile.as_dict()

        await asyncio.gather(
            invoke(lambda: borrow(httpx.Timeout(2))),
            invoke(lambda: borrow(httpx.Timeout(3, read=4, write=5, pool=6))),
        )
        assert sorted(peer.ids) == [0, 1]
        await invoke(peer.complete)
        assert len(peer.sockets) == 2


@pytest.mark.asyncio
async def test_short_read_deadline_on_reused_socket(host, certificate, monkeypatch):
    from app.pilot.b14_timeout_policy import ProviderAttemptTimeout, send_provider_request
    from app.pilot.provider_http import provider_client

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        url = peer.origin + "/chat/completions"

        async def limited():
            async with provider_client("one", url, timeout=httpx.Timeout(2, read=0.2)) as client:
                with pytest.raises(ProviderAttemptTimeout) as error:
                    await send_provider_request(client, "POST", url, json={})
                assert error.value.timeout_phase == "read"

        await invoke(peer.complete)
        peer.mode = "stall"
        await invoke(limited)
        peer.mode = "normal"
        await invoke(peer.complete)
        assert peer.ids == [0, 0, 1]


@pytest.mark.asyncio
async def test_concurrent_request_headers_isolated(host, certificate, monkeypatch):
    from app.pilot.provider_http import connection_status

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        service_key: ContextVar[str] = ContextVar("service_key")
        monkeypatch.setattr(platform, "resolve_secret", lambda spec: service_key.get())
        seen = []

        async def call(key):
            service_key.set(key)
            await peer.complete()
            seen.append(connection_status())

        left, right = secrets.token_hex(), secrets.token_hex()
        await asyncio.gather(invoke(lambda: call(left)), invoke(lambda: call(right)))
        assert sorted(peer.ids) == [0, 1]
        assert seen == ["first", "first"]
        sent = sorted(h["authorization"] for _, h, _ in peer.posts)
        match = sent == sorted([f"Bearer {left}", f"Bearer {right}"])
        assert match, "overlapping authorizations mixed"
        assert connection_status() == "unknown"


@pytest.mark.asyncio
async def test_generic_rank_logs_only_connection_state(host, certificate, monkeypatch, caplog):
    from app.pilot import router_core, tier_fallback, platform_secrets
    from app.pilot.generic_task_runtime import FormalFreeGenericTaskClient

    async def prepare(*args, **kwargs):
        return None

    monkeypatch.setattr(platform_secrets, "ensure_route_secrets", prepare)
    monkeypatch.setattr(tier_fallback, "effective_tier_default", lambda: "probe")
    monkeypatch.setattr(router_core, "resolve_manual_route", lambda *a, **kw: SimpleNamespace(
        selected_model="probe", selected_upstream_model="probe", selected_provider="one",
        platform_provider_id="one", eligible_fallback=[],
    ))
    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        question = secrets.token_hex()

        async def rank():
            client = FormalFreeGenericTaskClient()
            answer = await client.complete(system=question, messages=peer.args()["messages"])
            assert answer == "ok"

        await invoke(rank)
        await invoke(rank)
        assert peer.ids == [0, 0]
        rows = [r.getMessage() for r in caplog.records if r.getMessage().startswith("generic_task_attempt ")]
        assert [row.split()[-1] for row in rows] == ["connection=first", "connection=reused"]
        leaked = any(value in line for value in (question, peer.keys["one"], peer.origin) for line in rows)
        assert not leaked


@pytest.mark.asyncio
async def test_alternate_tool_wire_shares_only_its_own_connection(host, certificate, monkeypatch):
    from app.pilot import opencode_go_wire as alternate

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        async def headers(*args):
            return {"Authorization": f"Bearer {peer.keys['two']}"}

        monkeypatch.setattr(alternate, "prepare_go_request", lambda **kw: (
            "chat/completions", {"stream": kw.get("streaming", False)}, {},
        ))
        monkeypatch.setattr(alternate, "_authorization_gate", lambda *args: None)
        monkeypatch.setattr(alternate, "_go_url", lambda wire: f"{peer.origin}/{wire}")
        monkeypatch.setattr(alternate, "_authenticated_headers", headers)

        async def stream():
            async with aclosing(platform.stream_platform_chat_completions(**peer.args("opencode-go"))) as events:
                assert [e.delta_content async for e in events if e.delta_content] == ["ok"]

        await invoke(peer.complete)
        await invoke(lambda: peer.complete("opencode-go"))
        await invoke(stream)
        await invoke(stream)
        assert peer.ids == [0, 1, 1, 1]
        check_credentials(peer, [peer.keys["one"], *[peer.keys["two"]] * 3])


@pytest.mark.asyncio
async def test_native_header_is_request_local(host, certificate, monkeypatch):
    from app.pilot import catalog, google_provider as native

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        monkeypatch.setattr(native, "GOOGLE_ALLOWED_HOST", peer.origin.split("/")[2])
        monkeypatch.setattr(catalog, "get_catalog_by_id", lambda _: SimpleNamespace(
            platform_provider_id=native.GOOGLE_PROVIDER_ID, upstream_model="probe"))

        async def stream(supplier="one"):
            spec = SimpleNamespace(**vars(platform._require_spec(supplier)))
            spec.base_origin = native.GOOGLE_BASE_ORIGIN
            events = native.stream_google_tool_calls(
                model_id="probe", upstream_model="probe", messages=peer.args()["messages"], spec=spec, tools=[],
            )
            assert [e.delta_content async for e in events if e.delta_content] == ["ok"]

        old = peer.keys["one"]
        await invoke(stream)
        peer.keys["one"] = secrets.token_hex()
        await invoke(stream)
        assert peer.ids == [0, 0]
        match = [h.get("x-goog-api-key") for _, h, _ in peer.posts] == [old, peer.keys["one"]]
        assert match
        await invoke(lambda: stream("two"))
        await invoke(stream)
        await invoke(lambda: stream("two"))
        assert peer.ids == [0, 0, 1, 0, 1]
        assert all("authorization" not in h and "cookie" not in h for _, h, _ in peer.posts)

        # Change wire format and credential together, not the credential owner.
        peer.keys["one"] = secrets.token_hex()
        await invoke(peer.complete)
        await invoke(peer.stream)
        await invoke(stream)
        assert peer.ids[-3:] == [0, 0, 0]
        completed, streamed, native_reply = [h for _, h, _ in peer.posts[-3:]]
        current = peer.keys["one"]
        for headers in (completed, streamed):
            match = headers.get_list("authorization") == [f"Bearer {current}"]
            assert match and "x-goog-api-key" not in headers
        match = native_reply.get_list("x-goog-api-key") == [current]
        assert match and "authorization" not in native_reply
        assert all("cookie" not in h for _, h, _ in peer.posts)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, phase", [
    ("disconnect", None), ("stall", "read"), ("stall_body", "read"),
    ("stall", None), ("stall_body", None), ("unavailable", None),
])
async def test_lost_native_post_is_not_reissued_on_compatible_path(host, certificate, monkeypatch, mode, phase):
    from app.pilot import catalog, google_provider as native
    from app.pilot.b14_timeout_policy import FIRST_BYTE_TIMEOUT_ENV
    from app.pilot.errors import UpstreamServerError, UpstreamTimeout
    from app.pilot.prestream_retry import is_prestream_retryable
    from app.pilot.provider_http import lost_post_reply

    async with loopback(certificate, monkeypatch) as peer, running(host) as invoke:
        monkeypatch.setattr(native, "GOOGLE_ALLOWED_HOST", peer.origin.split("/")[2])
        monkeypatch.setattr(native, "GOOGLE_BASE_ORIGIN", peer.origin)
        monkeypatch.setattr(catalog, "get_catalog_by_id", lambda _: SimpleNamespace(
            platform_provider_id=native.GOOGLE_PROVIDER_ID, upstream_model="probe"))
        await invoke(peer.complete)
        peer.mode = mode
        if mode == "unavailable":
            await invoke(lambda: peer.stream(native_plain_first=True))
            assert peer.ids == [0, 0, 0]
            assert "contents" in peer.posts[1][2] and "messages" in peer.posts[2][2]
            return
        if phase == "read":
            monkeypatch.setattr(platform, "build_provider_http_timeout", lambda _: httpx.Timeout(2, read=0.2))
        elif mode != "disconnect":
            monkeypatch.setenv(FIRST_BYTE_TIMEOUT_ENV, "0.2")
        with pytest.raises(UpstreamServerError if mode == "disconnect" else UpstreamTimeout) as lost:
            await invoke(lambda: peer.stream(native_plain_first=True))
        assert peer.ids == [0, 0]
        assert "contents" in peer.posts[-1][2]
        assert lost_post_reply(lost.value)
        assert not is_prestream_retryable(lost.value)
        if mode != "disconnect":
            assert lost.value.timeout_reason == "first_byte"
            assert lost.value.timeout_phase == phase


@pytest.mark.asyncio
async def test_post_evidence_without_logging_preserves_caller_trace(certificate, monkeypatch):
    from app.pilot.b14_timeout_policy import ProviderAttemptTimeout, send_provider_request
    from app.pilot.provider_http import connection_status, lost_post_reply

    seen = []

    async def observe(event, info):
        seen.append(event)

    async with (loopback(certificate, monkeypatch) as peer,
                httpx.AsyncClient(timeout=httpx.Timeout(2, read=0.2)) as client):
        peer.mode = "stall"
        with pytest.raises(ProviderAttemptTimeout) as lost:
            await send_provider_request(client, "POST", peer.origin, json={}, extensions={"trace": observe})
        assert peer.ids == [0]
        assert connection_status() == "unknown"
        assert seen.count("http11.send_request_body.complete") == 1
        assert lost_post_reply(lost.value)


@pytest.mark.asyncio
async def test_proxy_handshake_is_not_a_sent_post():
    from app.pilot.errors import UpstreamServerError
    from app.pilot.prestream_retry import is_prestream_retryable
    from app.pilot.provider_http import ConnectionNote, connection_status, mark_connection

    async with asyncio.timeout(2):
        with ConnectionNote():
            request = httpx.Request("POST", "https://example.test/")
            mark_connection(request)
            trace = request.extensions["trace"]
            error = UpstreamServerError()
            error.__cause__ = httpx.ReadError("no response", request=request)
            await trace("connection.connect_tcp.started", {})
            await trace("http11.send_request_headers.started", {"request": SimpleNamespace(method=b"CONNECT")})
            await trace("http11.send_request_body.complete", {})
            assert connection_status() == "unknown"
            assert is_prestream_retryable(error)
            await trace("http11.send_request_headers.started", {"request": SimpleNamespace(method=b"POST")})
            assert connection_status() == "first"
            assert is_prestream_retryable(error)
            await trace("http11.send_request_body.complete", {})
            assert not is_prestream_retryable(error)
