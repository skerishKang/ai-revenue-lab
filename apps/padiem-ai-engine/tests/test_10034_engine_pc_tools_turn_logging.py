"""#10034: Engine catalog read failure keeps its answer and logs kind/place."""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

from app import pc_tools_turn

SECRET = "sk-secret-catalog-message-body"


class _Request:
    js_object = object()


def _factory(url, *, method):
    assert url == "https://b14.internal/api/pilot/models"
    assert method == "GET"
    return _Request()


class _Response:
    def __init__(self, *, status=200, payload=None, error=None):
        self.status = status
        self.body = None
        self.payload = payload
        self.error = error

    async def text(self):
        if self.error is not None:
            raise self.error
        return json.dumps(self.payload)


class _Binding:
    def __init__(self, *, response=None, error=None):
        self.response = response
        self.error = error
        self.calls = 0

    async def fetch(self, js_object):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.response


def _only_entry(caplog, *, exception, stage="model_row"):
    records = [r for r in caplog.records if r.name == pc_tools_turn.__name__]
    assert len(records) == 1
    message = records[0].getMessage()
    assert SECRET not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        "pc_tools_turn", stage, exception)
    assert entry["at"]
    return entry


def test_catalog_read_error_logs_one_line_and_keeps_none(caplog):
    capability = pc_tools_turn.CatalogToolCapabilities(
        _Binding(error=RuntimeError(SECRET)), _factory)
    with caplog.at_level(logging.WARNING, logger=pc_tools_turn.__name__):
        assert asyncio.run(capability._model_row("selected-model")) is None
    _only_entry(caplog, exception="RuntimeError")


def test_capability_answer_on_error_stays_false_with_one_log(caplog):
    capability = pc_tools_turn.CatalogToolCapabilities(
        _Binding(error=RuntimeError(SECRET)), _factory)
    with caplog.at_level(logging.WARNING, logger=pc_tools_turn.__name__):
        assert asyncio.run(capability("selected-model")) is False
    _only_entry(caplog, exception="RuntimeError")


def test_normal_catalog_read_returns_row_and_logs_nothing(caplog):
    response = _Response(payload={
        "catalog": [{
            "id": "selected-model", "pilot_available": True,
            "tags": ["tools"], "context_window": 128000,
        }],
    })
    capability = pc_tools_turn.CatalogToolCapabilities(
        _Binding(response=response), _factory)
    with caplog.at_level(logging.WARNING, logger=pc_tools_turn.__name__):
        row = asyncio.run(capability._model_row("selected-model"))
        assert asyncio.run(capability("selected-model")) is True
    assert row["id"] == "selected-model"
    assert not [r for r in caplog.records if r.name == pc_tools_turn.__name__]
