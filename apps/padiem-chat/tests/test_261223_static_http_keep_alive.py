"""Tests for the test-only HTTP/1.1 keep-alive static server helper (#261223).

The helper is installed once for the whole pytest process from conftest.py.
These tests use ordinary ``SimpleHTTPRequestHandler`` subclasses so they
exercise the same path as the browser test servers.
"""
from __future__ import annotations

import http.client
import socket
import threading
import time
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


@contextmanager
def _serve(directory: Path, handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    try:
        yield server, server.server_address[1], thread
    finally:
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()


def _static_handler(directory: Path, *, read_post_body: bool = False):
    class Handler(SimpleHTTPRequestHandler):
        connections = 0
        post_bodies: list[bytes] = []

        def __init__(self, *args, **kwargs):
            type(self).connections += 1
            super().__init__(*args, directory=str(directory), **kwargs)

        def log_message(self, *_args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if read_post_body and length:
                type(self).post_bodies.append(self.rfile.read(length))
            body = b"ok"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Handler


def test_two_files_share_one_connection(tmp_path: Path):
    (tmp_path / "a.txt").write_text("first file", encoding="utf-8")
    (tmp_path / "b.txt").write_text("second file", encoding="utf-8")
    handler = _static_handler(tmp_path)
    with _serve(tmp_path, handler) as (_server, port, _thread):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/a.txt")
            first = conn.getresponse()
            first_body = first.read()
            conn.request("GET", "/b.txt")
            second = conn.getresponse()
            second_body = second.read()
        finally:
            conn.close()
    assert first.status == 200 and first_body == b"first file"
    assert second.status == 200 and second_body == b"second file"
    assert first.version == 11 and second.version == 11
    assert handler.connections == 1


def test_post_that_reads_its_body_keeps_the_connection(tmp_path: Path):
    (tmp_path / "a.txt").write_text("still here", encoding="utf-8")
    handler = _static_handler(tmp_path, read_post_body=True)
    with _serve(tmp_path, handler) as (_server, port, _thread):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("POST", "/submit", body=b"payload")
            post = conn.getresponse()
            post_body = post.read()
            conn.request("GET", "/a.txt")
            follow = conn.getresponse()
            follow_body = follow.read()
        finally:
            conn.close()
    assert post.status == 200 and post_body == b"ok"
    assert follow.status == 200 and follow_body == b"still here"
    assert handler.connections == 1
    assert handler.post_bodies == [b"payload"]


def test_lengthless_response_ends_with_connection_close(tmp_path: Path):
    class LengthlessHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            self.send_response(200)
            if self.path == "/stream":
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(b"event: done\ndata: {}\n\n")
            else:
                self.send_header("Content-Type", "text/plain")
                self.end_headers()
                self.wfile.write(b"no content length")
            self.wfile.flush()

    with _serve(tmp_path, LengthlessHandler) as (_server, port, _thread):
        for path, expected in (
            ("/plain", b"no content length"),
            ("/stream", b"event: done\ndata: {}\n\n"),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request("GET", path)
                response = conn.getresponse()
                body = response.read()
            finally:
                conn.close()
            assert response.status == 200
            assert response.version == 11
            assert (response.getheader("Connection") or "").lower() == "close"
            assert body == expected


def test_unread_post_body_closes_connection_before_next_request(tmp_path: Path):
    (tmp_path / "after.txt").write_text("fresh connection works", encoding="utf-8")
    handler = _static_handler(tmp_path)
    with _serve(tmp_path, handler) as (_server, port, _thread):
        with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
            sock.sendall(
                b"POST /submit HTTP/1.1\r\n"
                b"Host: 127.0.0.1\r\n"
                b"Content-Length: 11\r\n"
                b"\r\n"
                b"ignoredbody"
            )
            chunks = []
            while True:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
        raw = b"".join(chunks)
        head, _, body = raw.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 200")
        assert b"connection: close" in head.lower()
        assert body == b"ok"

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET", "/after.txt")
            response = conn.getresponse()
            next_body = response.read()
        finally:
            conn.close()
    assert response.status == 200
    assert next_body == b"fresh connection works"
    assert handler.connections == 2


def test_no_body_responses_and_head_do_not_force_close(tmp_path: Path):
    (tmp_path / "a.txt").write_text("kept alive", encoding="utf-8")

    class Handler(SimpleHTTPRequestHandler):
        connections = 0

        def __init__(self, *args, **kwargs):
            type(self).connections += 1
            super().__init__(*args, directory=str(tmp_path), **kwargs)

        def log_message(self, *_args):
            pass

        def do_GET(self):
            if self.path in ("/204", "/304"):
                self.send_response(int(self.path[1:]))
                self.end_headers()
                return
            super().do_GET()

        def do_HEAD(self):
            if self.path == "/head":
                self.send_response(200)
                self.end_headers()
                return
            super().do_HEAD()

    with _serve(tmp_path, Handler) as (_server, port, _thread):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            for method, path in (
                ("GET", "/204"),
                ("GET", "/304"),
                ("HEAD", "/head"),
                ("GET", "/a.txt"),
            ):
                conn.request(method, path)
                response = conn.getresponse()
                body = response.read()
                if path == "/a.txt":
                    assert response.status == 200 and body == b"kept alive"
                else:
                    assert response.version == 11
                    assert (response.getheader("Connection") or "").lower() != "close"
        finally:
            conn.close()
    assert Handler.connections == 1


def test_server_shutdown_is_not_delayed_by_an_idle_keep_alive_connection(tmp_path: Path):
    (tmp_path / "a.txt").write_text("idle connection", encoding="utf-8")
    handler = _static_handler(tmp_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        conn.request("GET", "/a.txt")
        response = conn.getresponse()
        assert response.read() == b"idle connection"
        assert response.version == 11
        assert conn.sock is not None
        time.sleep(0.05)  # let the handler finish and wait on the reused socket
        started = time.monotonic()
        server.shutdown()
        elapsed = time.monotonic() - started
        thread.join(timeout=1)
        assert elapsed < 1.0
        assert not thread.is_alive()
    finally:
        conn.close()
        server.server_close()
