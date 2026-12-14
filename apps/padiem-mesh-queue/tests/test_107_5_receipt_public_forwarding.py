"""The receipt capability must travel across public-only store wrappers."""
import asyncio
import inspect
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.routing import Route

sys.path.insert(0, str(Path(__file__).resolve().parent / "_support"))
from queue_result_attempt_support import QUEUE_PROOF, _attempts, _claim, _wire, result_stack
from app.oracle_mesh_result_receipt import receive_result_attempt
from internal_store import make_internal_handler


class PublicForwarder:
    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self.inner, name)


def test_direct_receipt_capability_is_explicit_on_existing_public_operation(result_stack):
    with result_stack() as system:
        parameters = inspect.signature(system.history.consume_oracle_mesh_dispatch).parameters
        assert "image_receipt_mode" in parameters
        assert not hasattr(system.history, "supports_oracle_mesh_image_receipts")
        assert not hasattr(system.history, "consume_oracle_mesh_image_receipt")


@pytest.mark.parametrize("flag", [True, False])
def test_receipt_survives_public_only_forwarding(result_stack, flag):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            history = PublicForwarder(system.chat.state.history_store)
            wire = {**_wire(dispatch_id, "forwarded"), "content_is_image": flag}
            response, attempt, _ = await receive_result_attempt(
                history, wire, {"summary": "ok", "desktop_blob": None, "desktop_note": None})
            assert response is None
            assert attempt is not None
            assert _attempts(system)[0]["content_is_image"] == int(flag)
    asyncio.run(scenario())


@pytest.mark.parametrize("result_stack", ["queue"], indirect=True)
def test_internal_receipt_rpc_uses_public_only_queue_wrapper(result_stack):
    async def scenario():
        with result_stack() as system:
            dispatch_id = await _claim(system, kind="read")
            state = SimpleNamespace(history_store=PublicForwarder(system.queue))
            names = ("supports_oracle_mesh_image_receipts", "consume_oracle_mesh_image_receipt")
            handler = make_internal_handler(
                state=state, service_secret=QUEUE_PROOF,
                resolvers={name: lambda state: state.history_store for name in names})
            app = Starlette(routes=[Route("/internal/store", handler, methods=["POST"])])
            proxy = system.chat.state.history_store
            proxy._client._client_factory = lambda **kwargs: httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), **kwargs)

            wire = {**_wire(dispatch_id, "wrapped queue"), "content_is_image": False}
            response, attempt, _ = await receive_result_attempt(
                proxy, wire, {"summary": "ok", "desktop_blob": None, "desktop_note": None})
            assert response is None
            assert attempt["content_is_image"] == 0
            assert _attempts(system)[0]["content_is_image"] == 0
    asyncio.run(scenario())
