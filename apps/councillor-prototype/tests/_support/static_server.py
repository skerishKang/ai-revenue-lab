"""Shared local static HTTP server for councillor-prototype browser tests.

Every test uses an OS-assigned ephemeral port. An explicit IMR_BASE_URL serves
as a read-only browser target without starting any local HTTP listener.
"""
from __future__ import annotations

from contextlib import contextmanager
import http.server
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from typing import Iterator


def configured_base_url() -> str | None:
    """Return a normalized browser origin, or None for a local test server."""
    value = os.environ.get("IMR_BASE_URL", "").strip()
    if not value:
        return None
    if not value.startswith(("https://", "http://")):
        raise ValueError("IMR_BASE_URL must use http:// or https://")
    return value.rstrip("/") + "/"


@contextmanager
def serve_static_site(directory: Path | str | None) -> Iterator[str]:
    """Serve a built directory on port zero; never bind in remote-URL mode."""
    external_url = configured_base_url()
    if external_url is not None:
        yield external_url
        return
    if directory is None:
        raise ValueError("A built directory is required without IMR_BASE_URL")

    class QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(directory), **kwargs)

        def translate_path(self, path: str) -> str:
            # Pages supports /activity as an alias for /activity.html.
            local = super().translate_path(path)
            if not Path(local).exists() and Path(local + ".html").is_file():
                return local + ".html"
            return local

        def guess_type(self, path: str) -> str:
            if path.endswith(".html"):
                return "text/html; charset=utf-8"
            return super().guess_type(path)

        def log_message(self, _format: str, *args: object) -> None:
            pass

    class EphemeralStaticServer(http.server.ThreadingHTTPServer):
        request_queue_size = 256
        daemon_threads = True

    server = EphemeralStaticServer(("127.0.0.1", 0), QuietStaticHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@contextmanager
def serve_built_site(root: Path) -> Iterator[str]:
    """Build a distinct temporary dist per fixture, unless remote URL is set."""
    if configured_base_url() is not None:
        with serve_static_site(None) as base:
            yield base
        return
    with tempfile.TemporaryDirectory(prefix="imr-browser-") as temp_dir:
        subprocess.run(
            [sys.executable, str(root / "scripts" / "build-dist"), "--out", temp_dir],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        with serve_static_site(temp_dir) as base:
            yield base
