"""Shared checks for #10034 Chat remaining batch 9 swallowed-failure tests."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

BODY = "synthetic-private-failure-marker"
USER = "usr_synthetic"


class RequestStub:
    def __init__(
        self,
        *,
        method="GET",
        headers=None,
        query_params=None,
        path_params=None,
        state=None,
        body=b"",
    ):
        self.method = method
        self.headers = headers or {}
        self.query_params = query_params or {}
        self.path_params = path_params or {}
        self.app = SimpleNamespace(
            state=state if state is not None else SimpleNamespace())
        self.state = SimpleNamespace()
        self.scope = {}
        self.client = None
        self._body = body

    async def body(self):
        return self._body


def request_stub(**kwargs):
    return RequestStub(**kwargs)


def records(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def only_entry(caplog, logger_name, *, event, stage, exception="RuntimeError"):
    found = records(caplog, logger_name)
    assert len(found) == 1
    assert found[0].levelno == logging.WARNING
    message = found[0].getMessage()
    assert BODY not in message
    entry = json.loads(message)
    assert set(entry) == {"event", "stage", "exception", "at"}
    assert (entry["event"], entry["stage"], entry["exception"]) == (
        event, stage, exception)
    return entry


def assert_silent(caplog, logger_name):
    assert records(caplog, logger_name) == []


async def broken(*args, **kwargs):
    raise RuntimeError(BODY)


def broken_sync(*args, **kwargs):
    raise RuntimeError(BODY)


def returns(value):
    async def call(*args, **kwargs):
        return value

    return call


def returns_value(value):
    def call(*args, **kwargs):
        return value

    return call
