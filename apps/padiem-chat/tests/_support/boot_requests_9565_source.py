"""Shipped static paths and a local server helper for the #9565 boot-request and font tests.

Raw path knowledge lives here; the test modules assert on what the browser does.
"""
from __future__ import annotations

import random
from http.server import ThreadingHTTPServer
from pathlib import Path

_STATIC = Path(__file__).resolve().parents[2] / "static"


def static_dir() -> Path:
    return _STATIC


def static_path(name: str) -> str:
    return str(_STATIC / name)


def bind_local_server(handler) -> ThreadingHTTPServer:
    """A local server on a port Chromium accepts.

    Chromium refuses a fixed list of ports (6665-6669, 10080, ...) with ERR_UNSAFE_PORT, and an
    operating-system chosen port lands on one of them now and then. A port from 20000-29999 never
    does.
    """
    for _ in range(50):
        try:
            return ThreadingHTTPServer(("127.0.0.1", random.randint(20000, 29999)), handler)
        except OSError:
            continue
    raise RuntimeError("no free local port in 20000-29999")
