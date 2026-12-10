"""#9662: nightly QA transient failures must not fail a green night.

Dispatch queries retry transient GitHub API statuses, session-QA
background GET aborts tied to a page unload are not product failures,
and voice-wiring console 404s record the request path. Permanent
failures keep failing immediately.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / ".github" / "scripts"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dispatch = _load("b62_nightly_dispatch", SCRIPTS / "b62_nightly_dispatch.py")


class _FakeRunner:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        return self.script.pop(0)


def _proc(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _sleeper():
    sleeps = []
    return sleeps.append, sleeps


def test_502_then_success_retries_with_backoff():
    runner = _FakeRunner([
        _proc(1, stderr="failed to get runs: HTTP 502"),
        _proc(0, stdout='[{"databaseId": 7}]'),
    ])
    sleep, sleeps = _sleeper()
    result = dispatch.run_gh(["gh", "run", "list"], runner=runner, sleeper=sleep)
    assert result.returncode == 0
    assert len(runner.calls) == 2
    assert sleeps == [dispatch.BACKOFF_BASE_SECONDS]


def test_404_retries_only_when_the_caller_allows_it():
    runner = _FakeRunner([
        _proc(1, stderr="HTTP 404: Not Found"),
        _proc(0),
    ])
    sleep, sleeps = _sleeper()
    result = dispatch.run_gh(["gh", "run", "watch", "7"], allow_404=True,
                             runner=runner, sleeper=sleep)
    assert result.returncode == 0
    assert len(runner.calls) == 2
    assert len(sleeps) == 1

    runner = _FakeRunner([_proc(1, stderr="HTTP 404: Not Found")])
    sleep, sleeps = _sleeper()
    result = dispatch.run_gh(["gh", "run", "list"], runner=runner, sleeper=sleep)
    assert result.returncode != 0
    assert len(runner.calls) == 1
    assert sleeps == []


def test_403_fails_immediately_without_retry():
    runner = _FakeRunner([_proc(1, stderr="HTTP 403: Forbidden")])
    sleep, sleeps = _sleeper()
    result = dispatch.run_gh(["gh", "run", "list"], runner=runner, sleeper=sleep)
    assert result.returncode != 0
    assert len(runner.calls) == 1
    assert sleeps == []


def test_dispatch_flow_retries_watch_404_once():
    runner = _FakeRunner([
        _proc(0, stdout='[{"databaseId": 111}]'),
        _proc(0),
        _proc(0, stdout='[{"databaseId": 222}]'),
        _proc(1, stderr="HTTP 404: run not found"),
        _proc(0, stdout="watch done\n"),
    ])
    sleep, _sleeps = _sleeper()
    assert dispatch.dispatch_and_watch(runner=runner, sleeper=sleep) == 0
    watched = [call for call in runner.calls if call[:3] == ["gh", "run", "watch"]]
    assert len(watched) == 2
    dispatched = [call for call in runner.calls if call[:3] == ["gh", "workflow", "run"]]
    assert len(dispatched) == 1


def _load_session_module():
    pytest.importorskip("playwright")
    sys.path.insert(0, str(SCRIPTS))
    return _load("b62_account_session_browser_qa",
                 SCRIPTS / "b62_account_session_browser_qa.py")


def test_background_abort_paths_are_get_only_and_exact():
    session = _load_session_module()
    aborted = "net::ERR_ABORTED"
    base = "http://127.0.0.1:8769"
    assert session._is_background_abort("GET", f"{base}/api/chat/feedback?since=1", aborted)
    assert session._is_background_abort("GET", f"{base}/api/chat/news/unread", aborted)
    assert not session._is_background_abort("POST", f"{base}/api/chat/feedback", aborted)
    assert not session._is_background_abort("GET", f"{base}/api/chat/feedback", "net::ERR_FAILED")
    assert not session._is_background_abort("GET", f"{base}/api/other", aborted)


def test_abort_excluded_only_after_same_path_succeeded_once():
    session = _load_session_module()
    base = "http://127.0.0.1:8769"
    url = f"{base}/api/chat/news/unread"
    succeeded = set()
    path = session._background_success_path("GET", url, 200)
    assert path == "/api/chat/news/unread"
    succeeded.add(path)
    # 1) abort with no navigation tie, but the path answered 2xx once: excluded.
    assert session._background_abort_excluded("/api/chat/news/unread", succeeded)
    # 2) abort only, never succeeded: still counted as a failure.
    assert not session._background_abort_excluded("/api/chat/news/unread", set())
    # A different path's success does not cover this path.
    assert not session._background_abort_excluded(
        "/api/chat/news/unread", {"/api/chat/feedback"})


def test_navigation_adjacent_abort_excluded_without_prior_success():
    session = _load_session_module()
    path = "/api/chat/news/unread"
    # Transition signal right after the abort: excluded by navigation.
    assert session._background_abort_outcome(
        path, succeeded_paths=set(), abort_time=10.0,
        transition_times=[10.5]) == "navigation"
    # Transition signal right before the abort (delivery order swapped):
    # still the same transition, still excluded.
    assert session._background_abort_outcome(
        path, succeeded_paths=set(), abort_time=10.0,
        transition_times=[9.5]) == "navigation"
    # The succeeded-once rule keeps precedence and its existing outcome.
    assert session._background_abort_outcome(
        path, succeeded_paths={path}, abort_time=10.0,
        transition_times=[10.5]) == "success"


def test_abort_without_navigation_signal_stays_failure():
    session = _load_session_module()
    path = "/api/chat/feedback"
    assert session._background_abort_outcome(
        path, succeeded_paths=set(), abort_time=10.0,
        transition_times=[]) == "keep"
    # A transition long before the abort (server died mid-case) is not a tie.
    assert session._background_abort_outcome(
        path, succeeded_paths=set(), abort_time=30.0,
        transition_times=[10.0]) == "keep"
    # Window boundary is inclusive; just outside it stays a failure.
    assert session._navigation_abort_excluded(15.0, [10.0])
    assert not session._navigation_abort_excluded(15.1, [10.0])


def test_post_err_failed_unlisted_and_5xx_never_become_candidates():
    session = _load_session_module()
    base = "http://127.0.0.1:8769"
    aborted = "net::ERR_ABORTED"
    # Even beside a transition, these never enter the deferred list.
    assert session._background_abort_path(
        "POST", f"{base}/api/chat/feedback", aborted) is None
    assert session._background_abort_path(
        "GET", f"{base}/api/chat/feedback", "net::ERR_FAILED") is None
    assert session._background_abort_path(
        "GET", f"{base}/api/chat/other", aborted) is None
    # A 5xx answer never marks the path healthy for the success rule.
    assert session._background_success_path(
        "GET", f"{base}/api/chat/feedback", 503) is None


def test_navigation_exclusion_mutation_is_caught(monkeypatch):
    session = _load_session_module()
    path = "/api/chat/news/unread"
    assert session._background_abort_outcome(
        path, succeeded_paths=set(), abort_time=10.0,
        transition_times=[10.5]) == "navigation"
    monkeypatch.setattr(
        session, "_navigation_abort_excluded", lambda *args, **kwargs: False)
    with pytest.raises(AssertionError):
        assert session._background_abort_outcome(
            path, succeeded_paths=set(), abort_time=10.0,
            transition_times=[10.5]) == "navigation"


def test_other_failures_are_never_background_candidates():
    session = _load_session_module()
    base = "http://127.0.0.1:8769"
    # 3) ERR_FAILED aborts are real failures, never candidates.
    assert not session._is_background_abort(
        "GET", f"{base}/api/chat/news/unread", "net::ERR_FAILED")
    # 4) a 500 answer is not a success and never marks the path healthy.
    assert session._background_success_path(
        "GET", f"{base}/api/chat/news/unread", 500) is None
    assert session._background_success_path(
        "GET", f"{base}/api/chat/news/unread", 404) is None
    # 5) POST aborts stay failures even on a listed path.
    assert not session._is_background_abort(
        "POST", f"{base}/api/chat/feedback", "net::ERR_ABORTED")
    assert session._background_success_path(
        "POST", f"{base}/api/chat/feedback", 200) is None


def test_voice_console_entry_keeps_text_and_adds_path_only():
    pytest.importorskip("playwright")
    voice = _load("browser_voice_wiring_4643",
                  ROOT / "apps" / "padiem-chat" / "tests" / "browser_voice_wiring_4643.py")
    text = "Failed to load resource: the server responded with a status of 404"
    entry = voice._console_error_entry(
        text, "http://127.0.0.1:8765/api/chat/feedback?since=3")
    assert entry == f"{text} :: /api/chat/feedback"
    assert entry.startswith("Failed to load resource")
    assert voice._console_error_entry(text, None) == text
    assert voice._console_error_entry(text, "") == text
