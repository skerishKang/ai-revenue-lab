"""Count accepted TLS sockets, not client objects, for concurrent signed RPCs."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import datetime
import ipaddress
import ssl

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import DataReceived, RequestReceived, StreamEnded
import httpx
import pytest

from app import local_service_bridge as bridge


@pytest.fixture
def tls(tmp_path, monkeypatch):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), critical=False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "server.pem"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM) + key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(pem)
    server.set_alpn_protocols(["h2", "http/1.1"])
    trust = ssl.create_default_context(cadata=cert.public_bytes(serialization.Encoding.PEM).decode())
    real = httpx.AsyncClient

    def local_client(**kwargs):
        return real(verify=trust, trust_env=False, **kwargs)

    monkeypatch.setattr(bridge.httpx, "AsyncClient", local_client)
    return server


class Peer:
    """The test controls reply order without clocks or sleeps."""

    def __init__(self):
        self.protocols = []
        self.requests = []
        self.inbox = asyncio.Queue()
        self.handlers = set()
        self.errors = []
        self.logs = {}
        self.binding: bridge.HttpRpcBinding
        self.calls = []

    def record(self, cid, writer, conn, stream_id, headers):
        path = headers[":path"]
        name = path.rsplit("/", 1)[-1]
        ident = headers[bridge.SERVICE_ID_HEADER]
        assert ident and headers[bridge.PROOF_HEADER].startswith("v2=")
        self.requests.append((cid, stream_id, name, ident))
        self.inbox.put_nowait((name, writer, conn, stream_id))

    async def handle(self, reader, writer):
        self.handlers.add(asyncio.current_task())
        protocol = writer.get_extra_info("ssl_object").selected_alpn_protocol()
        self.protocols.append(protocol)
        cid = len(self.protocols)
        try:
            if protocol == "h2":
                await self.http2(cid, reader, writer)
            else:
                await self.http1(cid, reader, writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            return
        except Exception as exc:
            self.errors.append(exc)
        finally:
            writer.close()
            self.handlers.discard(asyncio.current_task())

    async def http1(self, cid, reader, writer):
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            first, *lines = head.decode("latin-1").split("\r\n")
            headers = dict(line.lower().split(": ", 1) for line in lines if line)
            headers[":path"] = first.split()[1]
            await reader.readexactly(int(headers["content-length"]))
            self.record(cid, writer, None, None, headers)

    async def http2(self, cid, reader, writer):
        conn = H2Connection(config=H2Configuration(client_side=False, header_encoding="utf-8"))
        conn.initiate_connection()
        writer.write(conn.data_to_send())
        pending = {}
        while data := await reader.read(65536):
            for event in conn.receive_data(data):
                if isinstance(event, RequestReceived):
                    pending[event.stream_id] = dict(event.headers)
                elif isinstance(event, DataReceived):
                    conn.acknowledge_received_data(event.flow_controlled_length, event.stream_id)
                elif isinstance(event, StreamEnded):
                    self.record(cid, writer, conn, event.stream_id, pending.pop(event.stream_id))
            writer.write(conn.data_to_send())
            await writer.drain()

    @staticmethod
    def reply(item, *, goaway=False):
        _, writer, conn, stream_id = item
        if conn is None:
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}")
        else:
            conn.send_headers(stream_id, [(":status", "200")])
            conn.send_data(stream_id, b"{}", end_stream=True)
            if goaway:
                conn.close_connection(last_stream_id=stream_id)
            writer.write(conn.data_to_send())

    def send(self, method):
        task = asyncio.create_task(getattr(self.binding, method)({}))
        self.calls.append(task)
        return task

    async def exchange(self, name, **options):
        task = self.send(name)
        waiting = asyncio.create_task(self.inbox.get())
        try:
            done, _ = await asyncio.wait([task, waiting], return_when=asyncio.FIRST_COMPLETED)
            if task in done:
                await task
            item = await waiting
            assert item[0] == name
            self.reply(item, **options)
            assert await task == {}
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)


@asynccontextmanager
async def session(tls, monkeypatch):
    peer = Peer()

    def capture(template, *args):
        fields = dict(part.split("=", 1) for part in (template % args).split() if "=" in part)
        peer.logs[fields["method"]] = fields["reused"]

    monkeypatch.setattr(bridge._IDENTITY_RPC_LOG, "info", capture)
    async with asyncio.timeout(15):
        async with await asyncio.start_server(peer.handle, "127.0.0.1", 0, ssl=tls) as server:
            port = server.sockets[0].getsockname()[1]
            peer.binding = bridge.HttpRpcBinding(f"https://127.0.0.1:{port}", "s" * 32)
            try:
                yield peer
            finally:
                for call in peer.calls:
                    if not call.done():
                        call.cancel()
                await asyncio.gather(*peer.calls, return_exceptions=True)
                await peer.binding.aclose()
                for handler in peer.handlers.copy():
                    handler.cancel()
                await asyncio.gather(*peer.handlers, return_exceptions=True)
                assert not peer.errors


@pytest.mark.parametrize("warm", [False, True], ids=["cold", "warm"])
async def test_five_simultaneous_rpcs(tls, monkeypatch, warm):
    async with session(tls, monkeypatch) as peer:
        if warm:
            await peer.exchange("warmup")
        before = len(peer.protocols)
        tasks = {f"lookup_{i}": peer.send(f"lookup_{i}") for i in range(5)}
        # No response is sent until all five signed bodies arrived.
        batch = [await peer.inbox.get() for _ in tasks]
        involved = {cid for cid, _, name, _ in peer.requests if name in tasks}
        added = len(peer.protocols) - before
        assert len({row[3] for row in peer.requests}) == len(peer.requests)
        for item in reversed(batch):
            peer.reply(item)
        assert await asyncio.gather(*tasks.values()) == [{}] * len(tasks)
        assert peer.protocols == ["h2"]
        assert involved == {1} and added == (0 if warm else 1)
        assert len(peer.requests) == 5 + int(warm)
        for _, stream_id, method, _ in peer.requests:
            assert peer.logs[method] == ("first" if stream_id == 1 else "true")


@pytest.mark.parametrize("missing", [True, False], ids=["no-package", "no-alpn"])
async def test_http1_remains_available(tls, monkeypatch, missing):
    if missing:
        import importlib.util

        actual = importlib.util.find_spec
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == "h2" else actual(name))
    else:
        tls.set_alpn_protocols(["http/1.1"])
    async with session(tls, monkeypatch) as peer:
        await peer.exchange("initial")
        await peer.exchange("later")
        assert peer.protocols == ["http/1.1"]
        assert peer.logs == {"initial": "first", "later": "true"}


@pytest.mark.parametrize("cancel", [True, False], ids=["cancel", "reset"])
async def test_first_stream_does_not_block_others(tls, monkeypatch, cancel):
    async with session(tls, monkeypatch) as peer:
        first = peer.send("initial")
        _, writer, conn, stream_id = await peer.inbox.get()
        assert stream_id == 1
        later = peer.send("later")
        other = await peer.inbox.get()
        if cancel:
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        else:
            conn.reset_stream(stream_id)
            writer.write(conn.data_to_send())
        peer.reply(other)
        if not cancel:
            with pytest.raises(httpx.RemoteProtocolError):
                await first
        assert await later == {}
        await peer.exchange("again")
        assert peer.protocols == ["h2"]
        assert [name for _, _, name, _ in peer.requests] == ["initial", "later", "again"]
        assert peer.logs == {"later": "true", "again": "true"}


@pytest.mark.parametrize("end", ["disconnect", "goaway", "unprocessed"])
async def test_lost_connection_does_not_repeat_a_signed_post(tls, monkeypatch, end):
    async with session(tls, monkeypatch) as peer:
        await peer.exchange("initial")
        sent = peer.send("signed")
        item = await peer.inbox.get()
        _, writer, conn, stream_id = item
        assert stream_id == 3
        if end == "goaway":
            peer.reply(item, goaway=True)
            assert await sent == {}
        else:
            if end == "disconnect":
                writer.transport.abort()
            else:
                # The peer closes after accepting stream 1 but not processing 3.
                conn.close_connection(last_stream_id=1)
                writer.write(conn.data_to_send())
            received = asyncio.create_task(peer.inbox.get())
            try:
                done, _ = await asyncio.wait([sent, received], return_when=asyncio.FIRST_COMPLETED)
                assert received not in done, [row[:3] for row in peer.requests]
                with pytest.raises(httpx.TransportError):
                    await sent
            finally:
                received.cancel()
                await asyncio.gather(received, return_exceptions=True)
        await peer.exchange("next_request")
        assert peer.protocols == ["h2", "h2"]
        assert [row[:3] for row in peer.requests] == [
            (1, 1, "initial"), (1, 3, "signed"), (2, 1, "next_request"),
        ]
        assert peer.logs["next_request"] == "false"


@pytest.mark.parametrize("notice", ["eof", "goaway"])
async def test_peer_closed_while_idle(tls, monkeypatch, notice):
    async with session(tls, monkeypatch) as peer:
        initial = peer.send("initial")
        item = await peer.inbox.get()
        _, writer, conn, stream_id = item
        peer.reply(item)
        assert await initial == {}
        if notice == "eof":
            writer.transport.abort()
            await writer.wait_closed()
        else:
            conn.close_connection(last_stream_id=stream_id)
            writer.write(conn.data_to_send())
            await writer.drain()
        # Wait for evidence at the client, not just a completed server write.
        client = peer.binding._shared_client()
        pool = getattr(client._transport, "_pool")
        stream = pool.connections[0]._connection._network_stream
        socket = stream._stream.transport_stream
        while not (
            stream.get_extra_info("is_readable")
            or socket._protocol.read_event.is_set()
            or getattr(socket._transport, "_pending_data_length", 0) > 0
        ):
            await asyncio.sleep(0)
        await peer.exchange("next_request")
        assert peer.protocols == ["h2", "h2"]
        assert peer.logs == {"initial": "first", "next_request": "false"}
        assert [r[:3] for r in peer.requests] == [(1, 1, "initial"), (2, 1, "next_request")]
