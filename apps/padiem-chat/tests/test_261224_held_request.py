"""A held request on a real socket ends when its caller leaves and when its server is told to stop."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from app.held_request import CallerGone, ServerStopping, answer_while_connected
from app.queue_store_proxy import QueueStoreClient


class Held:
    def __init__(self):
        self.ends, self.started, self.go = [], asyncio.Event(), asyncio.Event()

    async def work(self):
        self.started.set()
        try:
            await self.go.wait()
            return "job"
        except asyncio.CancelledError:
            self.ends.append("work cancelled")
            raise

    async def route(self, request):
        await request.body()
        try:
            return JSONResponse(await answer_while_connected(request, self.work()))
        except CallerGone:
            self.ends.append("caller gone")
        except ServerStopping:
            self.ends.append("stopping")
        return JSONResponse(None)


async def ask(port):
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
    await writer.drain()
    return reader, writer


@pytest.mark.parametrize("end", ["answer", "caller", "stop"])
async def test_a_held_request_on_a_real_server(end):
    if threading.current_thread() is not threading.main_thread():
        pytest.skip("a server takes the stop signal only on the main thread")
    held = Held()
    app = Starlette(routes=[Route("/", held.route, methods=["POST"])])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, lifespan="off", log_config=None))
    serving = asyncio.create_task(server.serve())
    try:
        async with asyncio.timeout(20):
            while not server.started:
                await asyncio.sleep(0.01)
            reader, writer = await ask(server.servers[0].sockets[0].getsockname()[1])
            await held.started.wait()
            if end == "answer":
                held.go.set()
                assert (await reader.read()).endswith(b'"job"') and held.ends == []
            elif end == "caller":
                writer.close()
                while len(held.ends) < 2:
                    await asyncio.sleep(0.01)
                assert held.ends == ["work cancelled", "caller gone"]
            else:
                asked = time.monotonic()
                server.should_exit = True
                assert (await reader.read()).endswith(b"null")
                await serving
                assert time.monotonic() - asked < 3 and held.ends == ["work cancelled", "stopping"]
            writer.close()
    finally:
        server.should_exit = True
        await serving


async def test_waiting_calls_never_share_a_pool_with_the_others():
    client = QueueStoreClient(origin="https://queue.invalid", service_secret="s" * 40)
    usual, waiting = client._loop_client(8.0), client._loop_client(28.0, waiting=True)
    try:
        assert usual is not waiting and client._loop_client(28.0, waiting=True) is waiting
        assert waiting._transport._pool._max_connections > 10**6
        assert usual._transport._pool._max_connections == 100
    finally:
        await client.aclose()
