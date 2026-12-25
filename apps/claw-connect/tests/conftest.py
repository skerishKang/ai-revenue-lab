"""What a test here starts, and what it writes, is looked at first: none may change a real scheduled task, a real
service or the real install folders of the PC that runs it.

See _support/real_pc_guard.py. The folder of shared test parts is put on the import path here, once.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_SUPPORT = str(Path(__file__).resolve().parent / "_support")
if _SUPPORT not in sys.path:
    sys.path.insert(0, _SUPPORT)

import real_pc_guard  # noqa: E402

real_pc_guard.install()


@pytest.fixture
def throwaway_runner_folders():
    """For the few tests that stage the helper's own folder: it is lent on a throw-away CI runner that has nothing
    installed, and nowhere else (real_pc_guard.throwaway_runner). True when it was lent."""
    with real_pc_guard.throwaway_runner() as lent:
        yield lent


@pytest.fixture(scope="session", autouse=True)
def _begun_with_the_session(request, tmp_path_factory):
    """A test that mostly waits for something outside this process can begin it with the session, so that the wait goes
    by while the other tests run: its function carries ``starts_early``, which is given a folder of its own and
    returns what the test reads later (``started_early``) and what is closed when the session ends."""
    begun = {}
    for item in request.session.items:
        begin = getattr(getattr(item, "function", None), "starts_early", None)
        if begin is not None:
            begun[item.nodeid] = begin(tmp_path_factory.mktemp("early"))
    yield begun
    for work in begun.values():
        if work is not None:
            work.close()


@pytest.fixture
def started_early(request, _begun_with_the_session):
    return _begun_with_the_session[request.node.nodeid]
