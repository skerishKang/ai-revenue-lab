"""The direct path's asks and reports go over kept connections (helper_kept_post).

A real TLS server on 127.0.0.1 counts what reached it: the connections that were opened and every
request it read. Nothing here leaves this computer.
"""
from __future__ import annotations

import datetime
import http.client
import ipaddress
import json
import logging
import socket
import ssl
import threading
import time
from types import SimpleNamespace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from claw_connect import helper_direct_jobs as direct
from claw_connect import helper_door_client as door_client
from claw_connect import helper_kept_post as kept
from claw_connect.enrollment_http import DEFAULT_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_door_client import DoorAnswer
from claw_connect.helper_file_wire import READ_LENGTH_MAX

WAIT = 10
NOW = 1_765_000_000


def _certificate(folder):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "kept-post-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = folder / "cert.pem", folder / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert_path, key_path


class Server:
    """Answers a POST by its path. /silent is read and never answered; /drop is answered and then
    closed without a word; /close says it closes; /large answers more than a door answer holds;
    /hold answers when it is let go."""

    def __init__(self, folder):
        cert, key = _certificate(folder)
        self.trust = ssl.create_default_context(cafile=str(cert))
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.tls.load_cert_chain(cert, key)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.connections, self.read, self.hold = 0, [], threading.Event()
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self._serve, args=(raw,), daemon=True).start()

    def _serve(self, raw):
        try:
            with self.tls.wrap_socket(raw, server_side=True) as sock:
                reader = sock.makefile("rb")
                while line := reader.readline():
                    path, length = line.split()[1].decode(), 0
                    while (header := reader.readline()) not in (b"\r\n", b""):
                        if header.lower().startswith(b"content-length:"):
                            length = int(header.split(b":")[1])
                    reader.read(length)
                    self.read.append(path)
                    if path == "/silent":
                        return
                    if path == "/hold":
                        self.hold.wait(WAIT)
                    body = (b"x" * (MAX_RESPONSE_BYTES + 1) if path == "/large"
                            else json.dumps({"ok": True, "path": path}).encode())
                    closing = "Connection: close\r\n" if path == "/close" else ""
                    sock.sendall(("HTTP/1.1 200 OK\r\nContent-Length: %d\r\n%s\r\n" % (len(body), closing)).encode()
                                 + body)
                    if path in ("/close", "/drop"):
                        return
        except OSError:
            pass

    def stop(self):
        self.hold.set()
        self.listener.close()


@pytest.fixture
def server(tmp_path):
    server = Server(tmp_path)
    yield server
    server.stop()


def _post(server, **options):
    """A kept post to the server, and every connection it asked for: (host, port, options, connection)."""
    made = []

    def connect(host, port, **given):
        made.append((host, port, given, http.client.HTTPSConnection("127.0.0.1", server.port, **given)))
        return made[-1][3]

    return kept.kept_https_post("door.invalid", **{"context": server.trust, "connect": connect, **options}), made


def _path(answer):
    assert isinstance(answer, DoorAnswer) and answer.status == 200
    return json.loads(answer.body)["path"]


def test_requests_that_follow_one_another_share_one_connection(server):
    post, made = _post(server)
    answers = [post("/a", {"Content-Type": "application/json"}, b"{}") for _ in range(5)]
    assert [_path(answer) for answer in answers] == ["/a"] * 5
    assert answers[0].headers["content-length"] == str(len(answers[0].body))
    assert server.connections == len(made) == 1 and server.read == ["/a"] * 5


def test_a_resting_connection_the_server_closed_is_replaced_before_anything_is_written(server):
    post, made = _post(server)
    assert _path(post("/drop", {}, b"")) == "/drop"
    end = time.monotonic() + WAIT
    while kept._quiet(made[0][3]) and time.monotonic() < end:
        time.sleep(0.01)
    assert _path(post("/a", {}, b"")) == "/a"
    assert server.connections == 2 and server.read == ["/drop", "/a"]


def test_a_request_that_was_written_and_not_answered_is_not_sent_again(server):
    post, made = _post(server)
    assert _path(post("/a", {}, b"")) == "/a"
    with pytest.raises((OSError, http.client.HTTPException)):
        post("/silent", {}, b"written once")
    assert server.read == ["/a", "/silent"] and server.connections == 1
    # The next request is a new one on a new connection; the lost one stays lost.
    assert _path(post("/b", {}, b"")) == "/b"
    assert server.read == ["/a", "/silent", "/b"] and server.connections == 2


def test_a_connection_that_rested_longer_than_one_first_wait_is_not_used_again(server):
    now = [0.0]
    post, made = _post(server, clock=lambda: now[0])
    post("/a", {}, b"")
    now[0] += kept.RESTS_AT_MOST
    post("/a", {}, b"")
    assert server.connections == 1
    now[0] += kept.RESTS_AT_MOST + 1
    post("/a", {}, b"")
    assert server.connections == 2 and made[0][3].sock is None
    assert kept.RESTS_AT_MOST == door_client.FIRST_WAIT == 60


def test_one_request_never_waits_for_anothers_answer(server):
    post, made = _post(server)
    held = threading.Thread(target=post, args=("/hold", {}, b""), daemon=True)
    held.start()
    end = time.monotonic() + WAIT
    while "/hold" not in server.read and time.monotonic() < end:
        time.sleep(0.01)
    assert _path(post("/a", {}, b"")) == "/a" and held.is_alive()
    server.hold.set()
    held.join(WAIT)
    assert not held.is_alive() and server.connections == 2
    post("/a", {}, b"")
    assert server.connections == 2


def test_an_answer_that_ends_the_connection_or_is_too_large_does_not_rest(server):
    post, made = _post(server)
    assert _path(post("/close", {}, b"")) == "/close"
    with pytest.raises(OSError, match="too large"):
        post("/large", {}, b"")
    assert _path(post("/a", {}, b"")) == "/a"
    assert server.connections == 3


def test_the_settings_are_built_once_and_every_connection_gets_the_usual_time(server, monkeypatch):
    built = []
    monkeypatch.setattr(kept.ssl, "create_default_context", lambda: built.append(1) or server.trust)
    post, made = _post(server, context=None, waits=direct.HELD_TAKE)
    for _ in range(3):
        post("/close", {}, b"")
    assert len(built) == 1 and server.connections == 3
    assert [(host, port, given) for host, port, given, _ in made] == [
        ("door.invalid", 443, {"timeout": DEFAULT_TIMEOUT_SECONDS + 20, "context": server.trust})] * 3


def test_a_server_that_is_not_there_is_an_error_and_nothing_is_left_open():
    closed = []

    class Refused:
        def __init__(self, host, port, **given):
            pass

        def connect(self):
            raise ConnectionRefusedError("nobody listens")

        def close(self):
            closed.append(1)

    post = kept.kept_https_post("door.invalid", context=ssl.create_default_context(), connect=Refused)
    for _ in range(2):
        with pytest.raises(ConnectionRefusedError):
            post("/a", {}, b"")
    assert closed == [1, 1]


def test_opening_says_one_line_without_the_host_or_the_request(server, caplog):
    post, made = _post(server, name="report")
    with caplog.at_level(logging.INFO, logger=kept.__name__):
        post("/a", {"X-Told": "header-value"}, b"body-value")
        post("/a", {}, b"")
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1 and lines[0].startswith("helper_post opened=report settings_ms=")
    assert not any(word in caplog.text for word in ("door.invalid", "/a", "header-value", "body-value"))


def test_the_direct_path_keeps_the_connections_of_its_asks_and_reports(monkeypatch, tmp_path):
    for name in ("LOCALAPPDATA", "ProgramData"):
        monkeypatch.setenv(name, str(tmp_path))
    kept_ones, plain_ones = [], []

    def answering(seen, **body):
        def factory(host, **options):
            seen.append((host, options))
            return lambda path, headers, sent: DoorAnswer(
                200, {}, json.dumps({"ok": True, "server_time": NOW, **body}).encode())
        return factory

    monkeypatch.setattr(kept, "kept_https_post", answering(kept_ones, job=None))
    monkeypatch.setattr(door_client, "https_post", answering(plain_ones, connected=True, pc="123456"))
    handle = direct.start_direct_helper(
        secret_file=str(tmp_path / "helper.secret"), secret=b"f" * 64,
        read_settings=lambda folder: SimpleNamespace(door_host="door.invalid", report_host="chat.invalid"),
        load_key=lambda _: DeviceKey(node="node//fixture", seed=bytes(range(3, 35))), limit=1)
    handle.stop()
    assert kept_ones == [("door.invalid", {"answer_bytes": READ_LENGTH_MAX, "waits": direct.HELD_TAKE}),
                         ("chat.invalid", {"name": "report"})]
    # The knock, and the pause after a failed one, are the door client's as before.
    assert plain_ones == [("door.invalid", {})]
