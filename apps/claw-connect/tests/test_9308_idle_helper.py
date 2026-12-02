"""#9308 - an idle helper keeps announcing that it is ready and hears the updater's request to stop.

The listening pipe used to be blocking: ConnectNamedPipe ignored the accept window, so a helper nobody connected to
sat inside that call and never came back to its loop. The loop is where it tells the updater it is ready and where
it notices the updater's drain request, so an idle helper could not finish (or be replaced by) an update.
Windows only; real named pipe, real serve loop.
"""
from __future__ import annotations

import ctypes
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
CLAW_CONNECT = ROOT / "apps" / "claw-connect"
for path in (str(CLAW_CONNECT), str(ROOT / "apps" / "korean-ai-code-agent" / "src"),
             str(ROOT / "packages" / "padiem-ai-core"), str(ROOT / "packages" / "padiem-control-plane")):
    if path not in sys.path:
        sys.path.insert(0, path)

from claw_connect import user_helper_service as service  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="named pipes exist on Windows only")


def _device() -> str:
    return "dev_9308_" + uuid.uuid4().hex


def _client(device: str):
    kernel = service._kernel32()
    handle = kernel.CreateFileW("\\\\.\\pipe\\" + service.pipe_name(device), 0xC0000000, 0, None, 3, 0, None)
    assert not service._is_invalid_handle(handle), ctypes.get_last_error()
    return kernel, handle


def test_accept_gives_control_back_when_nobody_connects():
    listener = service.WindowsPipeListener(_device())
    try:
        started = time.monotonic()
        assert listener.accept(0.3) is None
        elapsed = time.monotonic() - started
        assert 0.25 <= elapsed < 2.0, elapsed
        # Still usable afterwards, and the window can be asked again.
        assert listener.accept(0.1) is None
    finally:
        listener.close()


def test_a_client_that_connects_is_accepted_and_its_connection_blocks_like_before():
    device = _device()
    listener = service.WindowsPipeListener(device)
    accepted: list = []

    def _accept():
        accepted.append(listener.accept(5))

    thread = threading.Thread(target=_accept, daemon=True)
    thread.start()
    time.sleep(0.3)                                  # the server is already waiting inside accept
    kernel, handle = _client(device)
    try:
        written = ctypes.c_ulong(0)
        assert kernel.WriteFile(handle, b"ping", 4, ctypes.byref(written), None)
        thread.join(5)
        connection = accepted[0]
        assert connection is not None
        # A blocking read waits for data that arrives later instead of failing at once.
        late = threading.Timer(0.4, lambda: kernel.WriteFile(handle, b"pong", 4, ctypes.byref(ctypes.c_ulong(0)), None))
        late.start()
        assert connection.read_exact(4) == b"ping"
        started = time.monotonic()
        assert connection.read_exact(4) == b"pong"
        assert time.monotonic() - started >= 0.2
        connection.close()
        late.join()
    finally:
        kernel.CloseHandle(handle)
        listener.close()


def test_a_client_that_connected_before_accept_is_not_lost():
    device = _device()
    listener = service.WindowsPipeListener(device)
    kernel, handle = _client(device)
    try:
        connection = listener.accept(2)
        assert connection is not None
        connection.close()
    finally:
        kernel.CloseHandle(handle)
        listener.close()


def test_an_idle_serve_loop_announces_ready_again_and_again_and_stops_when_asked():
    device = _device()
    listener = service.WindowsPipeListener(device)
    announced = [0]
    stop = [False]
    result: list = []

    def _announce():
        announced[0] += 1

    thread = threading.Thread(
        target=lambda: result.append(service.serve_pipe(
            device_id=device, secret=b"fixture", listener=listener,
            update_requested=lambda: stop[0], announce_ready=_announce)),
        daemon=True)
    thread.start()
    try:
        time.sleep(2.0)                              # nobody connects
        assert announced[0] >= 3, announced[0]       # it came back to the loop several times while idle
        stop[0] = True                               # the updater's drain request
        thread.join(5)
        assert not thread.is_alive(), "an idle helper must end its loop when the updater asks"
        assert result and result[0].served == 0
    finally:
        stop[0] = True
        listener.close()
