"""#261202: a restart does not wait out the requests that are only waiting.

Three days of restarts on the production host: 5 of 54 ended with the service manager killing
the process at its 90 second limit and 10 more took 10 to 57 seconds. All five kills and most of
the others had a connector tool call open that was only waiting, of two kinds.

- Chat was waiting for the Engine while the Engine's own call back into Chat sat unanswered: the
  workers had stopped serving, but the supervisor still held the port open, so the call was taken
  by the system and answered by nobody. Each side waited for the other until the kill, or until
  the Engine's own 70 second response window.
- Chat was waiting for a shell job's output, with nothing to do but wait: today that wait is the
  20 second long poll of a shell read.

A stop now closes the port for good and tells the long poll to answer with what it has. The
real-process cases start the launcher with two workers, open one such request, send the stop the
way a service manager does and require the whole service to be gone within a few seconds.
"""
from __future__ import annotations

import http.server
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import local_server, stop_notice
from app import mcp_gateway_shell as shell

CHAT_DIR = Path(__file__).resolve().parents[1]
JOB = "dsp_" + "a" * 32
#: The whole service must be gone this soon after the stop. The waits it used to sit out are
#: several times longer: 20 seconds for the read, CALLBACK_SECONDS for the unanswered call.
STOP_SECONDS = 10
CALLBACK_SECONDS = 40
#: The Engine calls back this long after the stop, when no worker serves the port any more.
CALLBACK_AFTER_STOP_SECONDS = 1.5

_APP = '''
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import mcp_gateway_shell as shell


async def _never_ends(request, **params):
    Path(os.environ["STOP_FIXTURE_ENTERED"]).touch()
    return {"status": "running", "job_id": params["job_id"], "output": "", "bytes_returned": 0,
            "committed_bytes": 0, "next_offset": 0}


shell._job_snapshot = _never_ends


async def read(request):
    # The connector's shell read as the product runs it, on a job that never ends.
    return JSONResponse(await shell.execute_pc_shell_read(
        SimpleNamespace(state=SimpleNamespace()), identity={}, subject_id="s",
        arguments={"job_id": request.query_params["job_id"]}))


async def tool(request):
    # Chat waits for the Engine with no limit of its own, as an administrator's tool call does.
    async with httpx.AsyncClient(timeout=None) as client:
        answer = await client.post(os.environ["STOP_FIXTURE_ENGINE"])
    return JSONResponse(answer.json())


async def ok(request):
    return JSONResponse({"ok": True})


app = Starlette(routes=[Route("/read", read), Route("/tool", tool, methods=["POST"]),
                        Route("/callback", ok, methods=["POST"]), Route("/health", ok)])
'''

_SERVE = '''
import os
from pathlib import Path

import uvicorn

from app.local_server import _listener, serve_listeners

if __name__ == "__main__":
    listener = _listener("127.0.0.1", 0)
    port = listener.getsockname()[1]
    Path(os.environ["STOP_FIXTURE_PORT"]).write_text(str(port), encoding="utf-8")
    raise SystemExit(serve_listeners([listener], "127.0.0.1", port, 2, app="stop_fixture_app:app",
                                     factory=False, log_config=uvicorn.config.LOGGING_CONFIG))
'''

#: Starts the service, stops it when the test says so and reports how long the stop took.
_RUNNER = '''
import json
import os
import signal
import subprocess
import sys
import time

WINDOWS = os.name == "nt"
if WINDOWS:
    # The supervisor stops its workers with a console event that every process on the console
    # receives; this runner has a console of its own and lets the event pass.
    signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    own_group = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
else:
    own_group = {"start_new_session": True}
service = subprocess.Popen([sys.executable, sys.argv[1]], stdin=subprocess.DEVNULL, stdout=sys.stderr,
                           **own_group)
sys.stdin.readline()
started = time.monotonic()
if WINDOWS:
    service.send_signal(signal.CTRL_BREAK_EVENT)
else:
    # Every process of the service at once, as a service manager stops a unit.
    os.killpg(service.pid, signal.SIGTERM)
try:
    service.wait(timeout=float(sys.argv[2]))
    report = {"stopped": True, "seconds": round(time.monotonic() - started, 1)}
except subprocess.TimeoutExpired:
    report = {"stopped": False}
    if WINDOWS:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(service.pid)], capture_output=True)
    else:
        os.killpg(service.pid, signal.SIGKILL)
print(json.dumps(report), flush=True)
'''


class _Engine:
    """The Engine as Chat sees it: it takes the tool call and, after the stop, calls Chat back."""

    def __init__(self, port_file: Path) -> None:
        self.entered = threading.Event()
        self.stop_sent = threading.Event()
        self.callback: dict = {}
        engine = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("content-length") or 0))
                engine.entered.set()
                engine.stop_sent.wait(120)
                time.sleep(CALLBACK_AFTER_STOP_SECONDS)
                started = time.monotonic()
                url = "http://127.0.0.1:%s/callback" % port_file.read_text(encoding="utf-8")
                try:
                    urllib.request.urlopen(urllib.request.Request(url, data=b"{}", method="POST"),
                                           timeout=CALLBACK_SECONDS).read()
                    engine.callback["answered"] = True
                except OSError:
                    engine.callback["answered"] = False
                engine.callback["seconds"] = time.monotonic() - started
                body = json.dumps({"chat_answered": engine.callback["answered"]}).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = "http://127.0.0.1:%d/orchestrate" % self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def _wait_for(ready, seconds: float, what: str) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


def _answers(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=2).read()
        return True
    except OSError:
        return False


def _stop_with_one_request_open(tmp_path: Path, request_path: str, method: str) -> dict:
    """Open the request, stop the service while it waits, and say what each side saw."""
    for name, source in (("stop_fixture_app.py", _APP), ("serve.py", _SERVE), ("runner.py", _RUNNER)):
        (tmp_path / name).write_text(source, encoding="utf-8")
    port_file, entered_file = tmp_path / "port", tmp_path / "entered"
    engine = _Engine(port_file)
    env = dict(os.environ, STOP_FIXTURE_ENGINE=engine.url, STOP_FIXTURE_PORT=str(port_file),
               STOP_FIXTURE_ENTERED=str(entered_file),
               PYTHONPATH=os.pathsep.join([str(tmp_path), str(CHAT_DIR), *filter(None, sys.path)]))
    with open(tmp_path / "service.log", "w", encoding="utf-8") as log:
        runner = subprocess.Popen(
            [sys.executable, str(tmp_path / "runner.py"), str(tmp_path / "serve.py"), str(STOP_SECONDS)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env, text=True,
            # A console of its own and no window: see the runner.
            creationflags=0x08000000 if os.name == "nt" else 0)
        answer: dict = {}
        try:
            _wait_for(lambda: port_file.exists() and port_file.read_text(encoding="utf-8").isdigit(),
                      120, "the service did not start")
            origin = "http://127.0.0.1:" + port_file.read_text(encoding="utf-8")
            _wait_for(lambda: _answers(origin + "/health"), 120, "the service did not answer")

            def call() -> None:
                try:
                    request = urllib.request.Request(origin + request_path, method=method,
                                                     data=b"{}" if method == "POST" else None)
                    with urllib.request.urlopen(request, timeout=120) as response:
                        answer.update(status=response.status, body=json.loads(response.read()))
                except (OSError, ValueError) as exc:
                    answer.update(status=None, error=type(exc).__name__)

            caller = threading.Thread(target=call, daemon=True)
            caller.start()
            _wait_for(lambda: engine.entered.is_set() or entered_file.exists(), 60,
                      "the request never reached its wait")
            engine.stop_sent.set()
            printed, _ = runner.communicate(input="stop\n", timeout=STOP_SECONDS + 60)
            caller.join(60)
            return {"stop": json.loads(printed.strip().splitlines()[-1]), "answer": answer,
                    "callback": engine.callback}
        finally:
            if runner.poll() is None:
                # The runner owns the service: let it stop the service, or kill what will not stop.
                try:
                    runner.communicate(input="stop\n", timeout=STOP_SECONDS + 60)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    runner.kill()
            engine.close()


def test_stop_ends_while_a_tool_call_waits_on_an_engine_that_calls_back(tmp_path):
    seen = _stop_with_one_request_open(tmp_path, "/tool", "POST")
    assert seen["stop"]["stopped"] is True, seen
    assert seen["stop"]["seconds"] < STOP_SECONDS
    # The Engine's call was turned away at once instead of sitting on a port nobody served ...
    assert seen["callback"] == {"answered": False, "seconds": pytest.approx(0, abs=5)}
    # ... so the open tool call got the Engine's answer, and was not cut off by a kill.
    assert seen["answer"] == {"status": 200, "body": {"chat_answered": False}}


def test_stop_ends_while_a_shell_read_is_in_its_long_poll(tmp_path):
    seen = _stop_with_one_request_open(tmp_path, "/read?job_id=" + JOB, "GET")
    assert seen["stop"]["stopped"] is True, seen
    assert seen["stop"]["seconds"] < STOP_SECONDS < shell.PC_SHELL_READ_LONG_POLL_SECONDS
    # The reader is told what a read at its limit is told: still running, read this job again.
    assert seen["answer"]["status"] == 200
    assert seen["answer"]["body"]["status"] == "running"
    assert seen["answer"]["body"]["job_id"] == JOB
    assert seen["answer"]["body"]["next_offset"] == 0


def _refused(address) -> bool:
    try:
        socket.create_connection(address, timeout=10).close()
        return False
    except ConnectionRefusedError:
        return True


@pytest.fixture
def signal_handlers_put_back():
    """The supervisor takes the process signals when it is built; a test gives them back."""
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("signal handlers belong to the main thread")
    numbers = [getattr(signal, "SIG" + name) for name in
               "INT TERM BREAK HUP QUIT TTIN TTOU USR1 USR2 WINCH".split() if hasattr(signal, "SIG" + name)]
    before = {number: signal.getsignal(number) for number in numbers}
    yield
    for number, handler in before.items():
        if handler is not None:
            signal.signal(number, handler)


def test_the_supervisor_closes_the_port_before_it_stops_its_workers(signal_handlers_put_back):
    import uvicorn

    listener = local_server._listener("127.0.0.1", 0)
    listener.listen()
    address = listener.getsockname()
    supervisor = local_server._supervisor(
        uvicorn.Config("stop_fixture_app:app", workers=2, log_config=None), [listener])
    port_closed_when_stopped = []
    supervisor.processes = [
        SimpleNamespace(terminate=lambda: port_closed_when_stopped.append(_refused(address)))
        for _ in range(2)]
    try:
        # While the service runs the port stays open, whatever the supervisor does to a worker.
        supervisor.terminate_all()
        assert port_closed_when_stopped == [False, False]
        supervisor.should_exit.set()
        supervisor.terminate_all()
        assert port_closed_when_stopped == [False, False, True, True]
        assert listener.fileno() == -1
    finally:
        listener.close()


def _reader(deadline=None):
    return SimpleNamespace(state=SimpleNamespace(mcp_response_deadline=deadline))


def _running(**fields):
    return {"status": "running", "job_id": JOB, "output": "", "bytes_returned": 0,
            "committed_bytes": 0, "next_offset": 0, **fields}


async def test_a_shell_read_answers_as_soon_as_its_server_is_told_to_stop(monkeypatch):
    now, reads, stopping = [0.0], [], [False]

    async def sleep(seconds):
        now[0] += seconds
        stopping[0] = now[0] >= 3.0

    async def snapshot(*args, **kwargs):
        reads.append(now[0])
        return _running()

    monkeypatch.setattr(shell, "_NOW", lambda: now[0])
    monkeypatch.setattr(shell.asyncio, "sleep", sleep)
    monkeypatch.setattr(shell, "_job_snapshot", snapshot)
    monkeypatch.setattr(shell, "server_stopping", lambda: stopping[0])
    answer = await shell.execute_pc_shell_read(_reader(), identity={}, subject_id="s",
                                               arguments={"job_id": JOB})
    assert answer == _running()
    assert now[0] == 3.0 and reads == [0.0, 1.0, 2.0]


async def test_a_shell_read_on_a_stopping_server_does_not_start_to_wait(monkeypatch):
    async def no_sleep(seconds):
        raise AssertionError("unexpected wait")

    async def snapshot(*args, **kwargs):
        return _running()

    monkeypatch.setattr(shell.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(shell, "_job_snapshot", snapshot)
    monkeypatch.setattr(shell, "server_stopping", lambda: True)
    assert await shell.execute_pc_shell_read(_reader(), identity={}, subject_id="s",
                                             arguments={"job_id": JOB}) == _running()


async def test_the_read_after_the_restart_continues_the_same_job(monkeypatch):
    """What the cut read returned is all the next read needs; nothing is started again."""
    asked = []

    async def snapshot(request, **params):
        asked.append((params["job_id"], params["offset"]))
        return _running() if len(asked) == 1 else {
            "status": "completed", "job_id": JOB, "output": "done", "bytes_returned": 4,
            "committed_bytes": 4, "next_offset": 4}

    async def sleep(seconds):
        pass

    monkeypatch.setattr(shell.asyncio, "sleep", sleep)
    monkeypatch.setattr(shell, "_job_snapshot", snapshot)
    monkeypatch.setattr(shell, "server_stopping", lambda: len(asked) == 1)
    cut = await shell.execute_pc_shell_read(_reader(), identity={}, subject_id="s",
                                            arguments={"job_id": JOB})
    again = await shell.execute_pc_shell_read(
        _reader(), identity={}, subject_id="s",
        arguments={"job_id": cut["job_id"], "offset": cut["next_offset"]})
    assert again["status"] == "completed" and again["output"] == "done"
    assert asked == [(JOB, 0), (JOB, 0)]


async def test_the_notice_reads_the_stop_the_server_recorded_on_itself():
    """The notice depends on how the server keeps its stop; a server that changes that fails here."""
    import asyncio

    import uvicorn

    if threading.current_thread() is not threading.main_thread():
        pytest.skip("a server takes the stop signal only on the main thread")

    async def app(scope, receive, send):
        pass

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off",
                                           log_config=None))
    assert stop_notice.server_stopping() is False
    serving = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        assert stop_notice.server_stopping() is False
        server.should_exit = True
        assert stop_notice.server_stopping() is True
    finally:
        server.should_exit = True
        await serving
    assert stop_notice.server_stopping() is False
