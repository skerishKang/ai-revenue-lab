"""#9705: a stop of the Chat unit ends inside the service manager's limit.

The unit is killed at TimeoutStopSec. uvicorn spends the stop in this order: stop listening,
wait for open requests (timeout_graceful_shutdown), run the app's shutdown hooks (the drain of
document conversions is the long one). The three numbers have to fit in the limit, so this file
reads them from the three places they live and fails when they stop fitting.
"""
from __future__ import annotations

import ast
import inspect
import re
import socket
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import document_convert_routes, local_server

REPO = Path(__file__).resolve().parents[3]
UNIT = REPO / "deploy" / "host-com2" / "chat" / "padiem-chat-com2.service"
#: uvicorn sleeps this long between asking connections to close and waiting for them.
UVICORN_PAUSE_SECONDS = 0.1  # tier-limit-keep: 6 시험 값: uvicorn Server.shutdown 안의 고정 대기
#: Room for the hooks that are not the drain: closing readers, stopping the checkpoint task.
OTHER_HOOKS_MARGIN_SECONDS = 1.5  # tier-limit-keep: 6 시험 값: 종료 훅 여유
DEADLINE_SECONDS = 60  # tier-limit-keep: 4 시험 한 번이 끝나는 조건(제한 시간)


def _unit_stop_seconds() -> int:
    found = re.findall(r"^TimeoutStopSec=(\d+)$", UNIT.read_text(encoding="utf-8"), re.MULTILINE)
    assert len(found) == 1, "the unit must name exactly one TimeoutStopSec"
    return int(found[0])


def test_the_unit_names_a_stop_limit_of_thirty_seconds():
    assert _unit_stop_seconds() == 30  # tier-limit-keep: 6 시험 값: 대표 결정 12-10의 정지 제한


def test_the_graceful_wait_the_drain_and_the_other_hooks_fit_in_the_stop_limit():
    graceful = local_server.GRACEFUL_SHUTDOWN_SECONDS
    drain = document_convert_routes.SHUTDOWN_DRAIN_SECONDS
    worst = UVICORN_PAUSE_SECONDS + graceful + drain + OTHER_HOOKS_MARGIN_SECONDS
    assert 0 < graceful < _unit_stop_seconds()
    assert worst <= _unit_stop_seconds(), (
        "stop budget: %s + %s + %s + %s = %s > %s" % (
            UVICORN_PAUSE_SECONDS, graceful, drain, OTHER_HOOKS_MARGIN_SECONDS, worst,
            _unit_stop_seconds()))


def test_a_long_answer_gets_the_larger_share_of_the_stop_and_conversions_the_smaller():
    # Owner decision 12-11: answer streams are constant and are waited for up to 20 s; document
    # conversions are rare and get 7 s. The fit test above caps the sum, this one pins the split.
    assert local_server.GRACEFUL_SHUTDOWN_SECONDS == 20  # tier-limit-keep: 6 시험 값: 대표 결정 12-11의 답변 대기
    assert document_convert_routes.SHUTDOWN_DRAIN_SECONDS == 7  # tier-limit-keep: 6 시험 값: 대표 결정 12-11의 변환 대기


def test_uvicorn_still_waits_for_requests_before_it_runs_the_shutdown_hooks():
    # The sum above is only right while that is the order. If uvicorn changes it, the
    # budget has to be thought through again, so this fails instead of drifting.
    source = inspect.getsource(uvicorn.Server.shutdown)
    assert source.index("timeout_graceful_shutdown") < source.index("lifespan.shutdown()")


def test_both_launch_paths_hand_the_limit_to_uvicorn():
    tree = ast.parse(Path(local_server.__file__).read_text(encoding="utf-8"))
    carriers = 0
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "timeout_graceful_shutdown":
            assert isinstance(node.value, ast.Name) and node.value.id == "GRACEFUL_SHUTDOWN_SECONDS"
            carriers += 1
    assert carriers == 2, "uvicorn.run and uvicorn.Config must both carry the limit"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_a_request_that_never_ends_does_not_hold_the_stop_past_the_limit():
    release = threading.Event()

    async def hang(request):
        # A request that only waits, as a streaming answer or a long poll does.
        import asyncio
        while not release.is_set():
            await asyncio.sleep(0.05)
        return JSONResponse({"late": True})

    app = Starlette(routes=[Route("/hang", hang)])
    port = _free_port()
    listener = local_server._listener("127.0.0.1", port)
    held = {}

    def serve():
        held["code"] = local_server.serve_listeners(
            [listener], "127.0.0.1", port, 1, app=app, factory=False,
            on_server=lambda server: held.setdefault("server", server))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + DEADLINE_SECONDS
        while not getattr(held.get("server"), "started", False):
            assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
            time.sleep(0.05)
        assert held["server"].config.timeout_graceful_shutdown == local_server.GRACEFUL_SHUTDOWN_SECONDS

        def ask():
            try:
                httpx.get("http://127.0.0.1:%d/hang" % port, timeout=DEADLINE_SECONDS, trust_env=False)
            except httpx.HTTPError:
                pass

        client = threading.Thread(target=ask, daemon=True)
        client.start()
        time.sleep(0.5)
        began = time.monotonic()
        held["server"].should_exit = True
        thread.join(local_server.GRACEFUL_SHUTDOWN_SECONDS + 15)  # tier-limit-keep: 6 시험 값: 한도 뒤 여유
        took = time.monotonic() - began
        assert not thread.is_alive(), "the stop was still waiting for the open request"
        # The wait is the limit, not much more: an unbounded wait would still be here.
        assert took < local_server.GRACEFUL_SHUTDOWN_SECONDS + 8, took  # tier-limit-keep: 6 시험 값: 한도 뒤 여유
    finally:
        release.set()
        if "server" in held:
            held["server"].should_exit = True
