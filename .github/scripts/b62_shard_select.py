#!/usr/bin/env python3
"""Collect only the B62 Chat pytest files named in one shard list.

The B62 Chat full pytest job runs the whole tests directory in four shards.
Each shard writes its files, one path per line, to a list file and names it
with the B62_CHAT_SHARD_LIST environment variable. This plugin skips any
test_*.py file that is not in that list, so pytest scans the tests directory
once instead of once per file argument. It fails closed when the list is
missing, empty, or names a file that collection never reaches.

Usage:
    B62_CHAT_SHARD_LIST=shard-files.txt PYTHONPATH=../../.github/scripts \\
        python -m pytest -p b62_shard_select tests
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

LIST_ENV = "B62_CHAT_SHARD_LIST"


def _read_list() -> frozenset[str]:
    raw = os.environ.get(LIST_ENV, "").strip()
    if not raw:
        raise pytest.UsageError(f"B62_CHAT_SHARD_LIST_MISSING: {LIST_ENV} is not set")
    path = Path(raw)
    if not path.is_file():
        raise pytest.UsageError(f"B62_CHAT_SHARD_LIST_MISSING: {path}")
    names = {
        line.strip().replace("\\", "/")
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    if not names:
        raise pytest.UsageError(f"B62_CHAT_SHARD_LIST_EMPTY: {path}")
    return frozenset(names)


def _relative_to_start(path: Path, config) -> str | None:
    base = Path(config.invocation_params.dir)
    for candidate, root in ((path, base), (path.resolve(), base.resolve())):
        try:
            return candidate.relative_to(root).as_posix()
        except ValueError:
            continue
    return None


def pytest_configure(config) -> None:
    config._b62_shard_files = _read_list()
    config._b62_shard_seen = set()


def pytest_ignore_collect(collection_path, config) -> bool | None:
    if not collection_path.is_file():
        return None
    name = collection_path.name
    if not (name.startswith("test_") and name.endswith(".py")):
        return None
    relative = _relative_to_start(collection_path, config)
    files = getattr(config, "_b62_shard_files", frozenset())
    if relative is not None and relative in files:
        config._b62_shard_seen.add(relative)
        return None
    return True


def pytest_collection_modifyitems(session, config, items) -> None:
    files = getattr(config, "_b62_shard_files", frozenset())
    seen = getattr(config, "_b62_shard_seen", set())
    missing = sorted(files - seen)
    if missing:
        raise pytest.UsageError("B62_CHAT_SHARD_LIST_UNSEEN: " + ", ".join(missing))
