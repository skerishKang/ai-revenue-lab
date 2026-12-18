"""#10034: deletion failures keep honest counts and leave the cause in the log."""
from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest

from app import connector_retention, project_file_routes

USER = "usr_" + "a" * 32
PROJECT = "proj_" + "b" * 32
FILE_ID = "file_" + "c" * 32
CHAT_ID = "chat_" + "d" * 32
BODY = "synthetic-private-delete-reason"


def _warnings(caplog, logger_name):
    return [record for record in caplog.records if record.name == logger_name]


def _entry(caplog, logger_name, *, event, stage, exception):
    records = _warnings(caplog, logger_name)
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    message = records[0].getMessage()
    assert BODY not in message
    data = json.loads(message)
    assert set(data) == {"event", "stage", "exception", "at"}
    assert (data["event"], data["stage"], data["exception"]) == (event, stage, exception)
    return data


class _Listing:
    def __init__(self, keys):
        self.objects = [SimpleNamespace(key=key) for key in sorted(keys)]
        self.truncated = False
        self.cursor = None


class _OriginalsBucket:
    def __init__(self, keys, *, fail=()):
        self.objects = set(keys)
        self.fail = set(fail)
        self.delete_calls = {}

    async def list(self, options):
        prefix = options["prefix"]
        return _Listing(key for key in self.objects if key.startswith(prefix))

    async def delete(self, key):
        self.delete_calls[key] = self.delete_calls.get(key, 0) + 1
        if key in self.fail:
            raise RuntimeError(BODY)
        self.objects.remove(key)


def _original_keys():
    prefix = connector_retention._original_prefix(CHAT_ID)
    assert prefix
    return prefix, prefix + "one", prefix + "two"


async def test_drop_originals_normal_counts_only_deleted_originals(caplog):
    _, one, two = _original_keys()
    bucket = _OriginalsBucket([one, two])
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        result = await connector_retention._drop_originals(bucket, CHAT_ID)
    assert result == (2, 0)
    assert bucket.objects == set()
    assert _warnings(caplog, connector_retention._LOG.name) == []


async def test_drop_originals_failure_is_counted_separately_and_retried_later(caplog):
    _, one, two = _original_keys()
    bucket = _OriginalsBucket([one, two], fail={two})
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        result = await connector_retention._drop_originals(bucket, CHAT_ID)
    assert result == (1, 1)
    assert bucket.objects == {two}
    assert bucket.delete_calls == {one: 1, two: 1}
    entry = _entry(caplog, connector_retention._LOG.name,
                   event="connector_retention", stage="drop_originals",
                   exception="RuntimeError")
    assert entry["at"].endswith(":delete")

    caplog.clear()
    bucket.fail.clear()
    with caplog.at_level(logging.WARNING, logger=connector_retention._LOG.name):
        retried = await connector_retention._drop_originals(bucket, CHAT_ID)
    assert retried == (1, 0)
    assert bucket.objects == set()
    assert bucket.delete_calls[two] == 2
    assert _warnings(caplog, connector_retention._LOG.name) == []


class _HeadBucket:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error

    async def head(self, key):
        if self.error is not None:
            raise self.error
        return self.result


class _ListBucket:
    def __init__(self, objects=None, error=None):
        self.objects = objects or []
        self.error = error

    async def list(self, options):
        if self.error is not None:
            raise self.error
        return {"objects": self.objects}


class _GetBucket:
    def __init__(self, result=None, error=None):
        self.result = result
        self.error = error

    async def get(self, key):
        if self.error is not None:
            raise self.error
        return self.result


def _original_key():
    return project_file_routes._project_original_object_key(USER, PROJECT, FILE_ID)


@pytest.mark.parametrize("bucket, expected", [
    (_HeadBucket(result=object()), True),
    (_HeadBucket(result=None), False),
    (_ListBucket([{"key": _original_key()}]), True),
    (_ListBucket([]), False),
    (_GetBucket(result=object()), True),
    (_GetBucket(result=None), False),
])
async def test_original_exists_normal_answers_without_a_warning(bucket, expected, caplog):
    with caplog.at_level(logging.WARNING, logger=project_file_routes._LOG.name):
        result = await project_file_routes._original_exists(bucket, USER, PROJECT, FILE_ID)
    assert result is expected
    assert _warnings(caplog, project_file_routes._LOG.name) == []


@pytest.mark.parametrize("bucket, method", [
    (_HeadBucket(error=RuntimeError(BODY)), ":head"),
    (_ListBucket(error=RuntimeError(BODY)), ":list"),
    (_GetBucket(error=RuntimeError(BODY)), ":get"),
])
async def test_original_exists_failure_logs_and_returns_unknown(bucket, method, caplog):
    with caplog.at_level(logging.WARNING, logger=project_file_routes._LOG.name):
        result = await project_file_routes._original_exists(bucket, USER, PROJECT, FILE_ID)
    assert result is None
    entry = _entry(caplog, project_file_routes._LOG.name,
                   event="project_file_routes", stage="original_exists",
                   exception="RuntimeError")
    assert entry["at"].endswith(method)
