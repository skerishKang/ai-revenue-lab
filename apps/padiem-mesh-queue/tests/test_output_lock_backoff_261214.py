"""Windows output locking keeps the existing deadline and exclusivity."""
import errno
import sys
from types import SimpleNamespace

import pytest
import padiem_ai_core.output_store as output_store


def test_lock_retry_deadline_and_backoff(monkeypatch):
    now = [0.0]
    delays = []

    def sleep(seconds):
        delays.append(seconds)
        now[0] += seconds

    def busy(fd, mode, size):
        raise PermissionError(errno.EACCES, "locked")

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=busy, LK_NBLCK=1))
    monkeypatch.setattr(output_store, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    with pytest.raises(OSError) as caught:
        output_store._lock_windows(7)
    assert caught.value.errno == errno.EDEADLK
    assert now[0] == pytest.approx(9.0)
    assert delays[0] == pytest.approx(0.005)
    assert max(delays) == pytest.approx(0.1)
    assert delays[1] > delays[0]


def test_non_contention_lock_error_is_not_retried(monkeypatch):
    calls = []

    def invalid(fd, mode, size):
        calls.append(fd)
        raise OSError(errno.EBADF, "invalid descriptor")

    monkeypatch.setitem(sys.modules, "msvcrt", SimpleNamespace(locking=invalid, LK_NBLCK=1))
    with pytest.raises(OSError) as caught:
        output_store._lock_windows(7)
    assert caught.value.errno == errno.EBADF
    assert calls == [7]
