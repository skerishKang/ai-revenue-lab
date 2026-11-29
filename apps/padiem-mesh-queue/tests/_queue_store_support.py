"""Build the actual mesh-queue RPC service for contract tests."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import sqlite3
import sys
from types import SimpleNamespace

QUEUE = pathlib.Path(__file__).resolve().parents[1]
CHAT = QUEUE.parents[1] / "apps" / "padiem-chat"
sys.path.insert(0, str(CHAT))
sys.path.insert(0, str(QUEUE))

from schema import apply  # noqa: E402
from internal_store import (
    INTERNAL_STORE_PATH, QUEUE_SERVICE_SECRET_HEADER,
)  # noqa: E402


def _load_queue_service():
    # Another suite may already have a top-level ``service`` module cached (the
    # broker owns one too), so this helper loads the queue's own file by path.
    spec = importlib.util.spec_from_file_location(
        "padiem_mesh_queue_service_under_test", QUEUE / "service.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


create_app = _load_queue_service().create_app

SECRET = "queue-channel-secret-value-261029"
SERVICE_SECRET = "queue-service-secret-value-261029"
OWNERSHIP = [{"account_ref": "acct-1", "device_id": "device-1", "node_ref": "node-ABC",
              "root_ref": "C:", "path_relative": "p.txt", "file_path": "C:/p.txt",
              "command_exec": True}]


class _Headers(dict):
    def get(self, key, default=None):
        return super().get(str(key).lower(), default)


class _Request:
    def __init__(self, state, wire, *, secret=SERVICE_SECRET):
        self.app = SimpleNamespace(state=state)
        body = b"{}" if wire is None else json.dumps(wire).encode("utf-8")
        self.headers = _Headers({"content-type": "application/json",
                                 "content-length": str(len(body))})
        if secret is not None:
            self.headers[QUEUE_SERVICE_SECRET_HEADER.lower()] = secret
        self._body = body

    async def body(self):
        return self._body


def _app(**kwargs):
    connection = sqlite3.connect(":memory:", isolation_level=None)
    connection.row_factory = sqlite3.Row
    apply(connection)
    kwargs.setdefault("service_secret", SERVICE_SECRET)
    return create_app(connection=connection, channel_secret=SECRET,
                      ownership_map=json.dumps(OWNERSHIP), mode="mesh", **kwargs)


def _handler(app):
    return next(route.endpoint for route in app.routes if route.path == INTERNAL_STORE_PATH)


def _call(app, wire, **kwargs):
    return asyncio.run(_handler(app)(_Request(app.state, wire, **kwargs)))


def _body(response):
    return json.loads(response.body.decode("utf-8"))
