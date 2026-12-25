"""Keep the HTTPS connection to one pinned host open between the direct path's requests.

``https_post`` (helper_door_client) opens a connection, sends one request and closes it, and it
builds the TLS settings anew every time. One job is four to six such requests (the ask, the stop
read, started, each output piece, final), so a job paid for as many TCP and TLS handshakes and as
many readings of the certificate store. Here the settings are built once, and a connection that
has answered completely rests until the next request to the same host.

What stays as it was: the pinned host on 443, verified TLS, no proxy, no redirect, a bounded
answer, the same time allowed for one request, and one answer per call or an error.

* **A request that may have reached the server is never sent again here.** Once a request has
  begun to be written, any failure closes the connection and is raised to the caller, exactly as
  ``https_post`` does; the caller signs a new request if it wants one. Only what is known before
  the first byte is acted on: a resting connection the other side has closed, or one that has
  rested for longer than one first wait, is put away and a new one is opened in its place.
* **Several at once.** A request never waits for another one's answer: it takes a resting
  connection or opens its own, and lets it rest afterwards.
* Opening a connection says one line with the time it took, and nothing of the request.
"""
from __future__ import annotations

import http.client
import logging
import select
import ssl
import threading
import time
from typing import Callable

from .enrollment_http import DEFAULT_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES
from .helper_door_client import FIRST_WAIT, DoorAnswer, Post

_LOG = logging.getLogger(__name__)

#: A connection that has rested for longer than this is not used again. It is far inside the time
#: an edge or a home router keeps a silent connection, so a request is rarely written to one that
#: is already gone; what it costs is one handshake for the first request after a quiet minute.
RESTS_AT_MOST = FIRST_WAIT


def _quiet(connection: http.client.HTTPSConnection) -> bool:
    """Whether a resting connection is open and has nothing to say; a close is something said."""
    sock = connection.sock
    if sock is None:
        return False
    try:
        readable, _, _ = select.select([sock], [], [], 0)
    except (OSError, ValueError):
        return False
    return not readable


def kept_https_post(host: str, *, context: ssl.SSLContext | None = None,
                    answer_bytes: int = MAX_RESPONSE_BYTES, waits: float = 0, name: str = "door",
                    connect: Callable[..., http.client.HTTPSConnection] | None = None,
                    clock: Callable[[], float] = time.monotonic) -> Post:
    """``https_post`` with the same arguments and the same answer, over connections that are kept.

    ``name`` is the word the opening line says instead of the host. ``connect`` and ``clock`` are
    for tests.
    """
    lock = threading.Lock()
    resting: list[tuple[http.client.HTTPSConnection, float]] = []
    settings: list[ssl.SSLContext | None] = [context]

    def rested() -> http.client.HTTPSConnection | None:
        while True:
            now = clock()
            with lock:
                old = [kept for kept, since in resting if now - since > RESTS_AT_MOST]
                resting[:] = [(kept, since) for kept, since in resting if now - since <= RESTS_AT_MOST]
                connection = resting.pop()[0] if resting else None
            for kept in old:
                kept.close()
            if connection is None or _quiet(connection):
                return connection
            connection.close()

    def opened() -> http.client.HTTPSConnection:
        began = clock()
        with lock:
            if settings[0] is None:
                settings[0] = ssl.create_default_context()
            tls = settings[0]
        built = clock()
        connection = (connect or http.client.HTTPSConnection)(
            host, 443, timeout=DEFAULT_TIMEOUT_SECONDS + waits, context=tls)
        try:
            connection.connect()
        except BaseException as failed:
            connection.close()
            if isinstance(failed, ssl.SSLCertVerificationError) and context is None:
                # The certificate store may have changed since the settings were built: read it again.
                with lock:
                    settings[0] = None
            raise
        _LOG.info("helper_post opened=%s settings_ms=%d connect_ms=%d", name,
                  (built - began) * 1000, (clock() - built) * 1000)
        return connection

    def post(path: str, headers: dict[str, str], body: bytes) -> DoorAnswer:
        connection = rested() or opened()
        rests = False
        try:
            connection.request("POST", path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read(answer_bytes + 1)
            names = {key.lower(): value for key, value in response.getheaders()}
            status = response.status
            # Only after a whole answer, and only when the server keeps the connection too.
            rests = len(raw) <= answer_bytes and response.isclosed() and not response.will_close
        finally:
            if rests:
                with lock:
                    resting.append((connection, clock()))
            else:
                connection.close()
        if len(raw) > answer_bytes:
            raise OSError("door answer too large")
        return DoorAnswer(status, names, raw)

    return post
