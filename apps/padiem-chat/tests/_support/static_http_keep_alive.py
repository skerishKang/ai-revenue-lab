"""Keep-alive for test static servers (#261223).

Test ``SimpleHTTPRequestHandler`` subclasses default to HTTP/1.0, which closes
the TCP connection after every response. A browser page load against
``static/index.html`` makes hundreds of requests, so the repeated closes use
up every local ephemeral port (``net::ERR_ADDRESS_IN_USE``). This helper is
installed once in ``tests/conftest.py`` and makes those test handlers speak
HTTP/1.1 and reuse connections.

A response without ``Content-Length`` or ``Transfer-Encoding`` cannot end by a
length under HTTP/1.1, so it gets ``Connection: close`` and the server closes
after it, exactly as before (204, 304, HEAD and 1xx keep their no-body
semantics). A request whose body was not fully read also gets
``Connection: close``; the unread body can then never be parsed as the next
request.
"""
from __future__ import annotations

import http.server

_INSTALLED_ATTR = "_padiem_static_keep_alive_installed"


class _CountingReader:
    """Delegate reads to the socket reader and report the bytes consumed."""

    def __init__(self, reader, on_read):
        self._reader = reader
        self._on_read = on_read

    def read(self, size=-1):
        data = self._reader.read(size)
        if data:
            self._on_read(len(data))
        return data

    def read1(self, size=-1):
        data = self._reader.read1(size)
        if data:
            self._on_read(len(data))
        return data

    def readline(self, size=-1):
        data = self._reader.readline(size)
        if data:
            self._on_read(len(data))
        return data

    def readlines(self, hint=-1):
        lines = self._reader.readlines(hint)
        for line in lines:
            self._on_read(len(line))
        return lines

    def readinto(self, target):
        count = self._reader.readinto(target)
        if count:
            self._on_read(count)
        return count

    def readinto1(self, target):
        count = self._reader.readinto1(target)
        if count:
            self._on_read(count)
        return count

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if not line:
            raise StopIteration
        return line

    def __getattr__(self, name):
        return getattr(self._reader, name)


def _body_unread(handler) -> bool:
    if getattr(handler, "_padiem_body_chunked", False):
        return True
    expected = getattr(handler, "_padiem_body_expected", 0)
    return expected > getattr(handler, "_padiem_body_read", 0)


def _response_heads(handler) -> tuple[int | None, set[str]]:
    status = None
    names: set[str] = set()
    for raw_line in getattr(handler, "_headers_buffer", ()):
        line = raw_line.decode("latin-1", "replace") if isinstance(raw_line, bytes) else str(raw_line)
        if status is None and line.startswith("HTTP/"):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    status = int(parts[1])
                except ValueError:
                    status = None
            continue
        if ":" in line:
            names.add(line.split(":", 1)[0].strip().lower())
    return status, names


def _add_connection_close(handler) -> None:
    for raw_line in getattr(handler, "_headers_buffer", ()):
        line = raw_line.decode("latin-1", "replace") if isinstance(raw_line, bytes) else str(raw_line)
        if line.lower().startswith("connection:") and "close" in line.lower():
            handler.close_connection = True
            return
    handler.send_header("Connection", "close")
    handler.close_connection = True


def install() -> None:
    """Install the keep-alive behaviour on SimpleHTTPRequestHandler once."""
    handler_cls = http.server.SimpleHTTPRequestHandler
    if getattr(handler_cls, _INSTALLED_ATTR, False):
        return

    original_parse_request = handler_cls.parse_request
    original_end_headers = handler_cls.end_headers
    original_handle_one_request = handler_cls.handle_one_request

    def parse_request(self):
        ok = original_parse_request(self)
        if not ok:
            return ok
        raw_length = self.headers.get("Content-Length")
        try:
            self._padiem_body_expected = max(0, int(raw_length or 0))
        except (TypeError, ValueError):
            self._padiem_body_expected = 0
        self._padiem_body_read = 0
        transfer = self.headers.get("Transfer-Encoding")
        self._padiem_body_chunked = bool(transfer and transfer.strip())
        self._padiem_original_rfile = self.rfile
        if self._padiem_body_expected > 0 or self._padiem_body_chunked:
            self.rfile = _CountingReader(self.rfile, self._count_body_read)
        return True

    def _count_body_read(self, count: int) -> None:
        self._padiem_body_read = getattr(self, "_padiem_body_read", 0) + count

    def end_headers(self):
        status, header_names = _response_heads(self)
        if status is not None and not 100 <= status < 200:
            no_body = status in (204, 304) or getattr(self, "command", None) == "HEAD"
            if not no_body and "content-length" not in header_names and "transfer-encoding" not in header_names:
                _add_connection_close(self)
            if _body_unread(self):
                _add_connection_close(self)
        return original_end_headers(self)

    def handle_one_request(self):
        self._padiem_body_expected = 0
        self._padiem_body_read = 0
        self._padiem_body_chunked = False
        self.raw_requestline = b""
        try:
            return original_handle_one_request(self)
        except ConnectionError:
            # A browser may reset an idle reused connection after the test
            # server already answered. That is not a request-handling error;
            # keep the same exception for errors raised while replying.
            if self.raw_requestline:
                raise
            self.close_connection = True
            return None
        finally:
            if _body_unread(self):
                self.close_connection = True
            original_rfile = getattr(self, "_padiem_original_rfile", None)
            if original_rfile is not None:
                self.rfile = original_rfile
                self._padiem_original_rfile = None

    handler_cls.protocol_version = "HTTP/1.1"
    handler_cls.parse_request = parse_request
    handler_cls._count_body_read = _count_body_read
    handler_cls.end_headers = end_headers
    handler_cls.handle_one_request = handle_one_request
    setattr(handler_cls, _INSTALLED_ATTR, True)
