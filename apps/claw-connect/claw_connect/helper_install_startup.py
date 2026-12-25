"""Read the installer's optional, read-only handoff as the scheduled user."""
from __future__ import annotations

import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .enrollment_http import DEFAULT_TIMEOUT_SECONDS
from .helper_direct_settings import _security, start_direct_path

TICKET_NAME = "helper-install.ticket"
#: #9124: the updater's one-use direct-migration ticket for an already-linked PC.
DIRECT_TICKET_NAME = "helper-direct.ticket"
_ACTIVATION_WIDTH = 89  # 64 hex digits, a dot and a UTC timestamp with milliseconds.
#: How often a running helper looks again for direct-path files written after it started. A direct-migration
#: ticket lives ten minutes, so a look every half minute picks it up while it is still good.
DIRECT_WATCH_SECONDS = 30  # tier-limit-keep: 3 받는 쪽 한계(표 유효시간 600초보다 충분히 짧은 확인 간격)


def _trusted(security: Any, path: Path, user: str, *, folder: bool) -> bool:
    """Match the installer, including the directory's read/execute and inheritance flags."""
    from .user_helper_provisioning import ADMINISTRATORS_SID, SYSTEM_SID, descriptor_facts

    if security.is_link(str(path)):
        return False
    owner = security.owner_sid(str(path))
    if owner not in (ADMINISTRATORS_SID, SYSTEM_SID) or user in (ADMINISTRATORS_SID, SYSTEM_SID):
        return False
    flags = "OICI" if folder else ""
    rights = "0x1200a9" if folder else "0x120089"
    expected = security.canonical(
        f"O:{owner}D:PAI(A;{flags};FA;;;SY)(A;{flags};FA;;;BA)(A;{flags};{rights};;;{user})")
    actual = security.describe(str(path))
    return (actual.count("(") == expected.count("(")
            and descriptor_facts(actual) == descriptor_facts(expected))


def read_activation(secret_file: str | None, *, device_id: str, security: Any = None,
                    name: str = TICKET_NAME) -> bytes | None:
    """Read no bytes until both names and both descriptors have passed verification."""
    if not secret_file:
        return None
    try:
        secret = Path(secret_file)
        path = secret.parent / name
        if not os.path.lexists(path):
            return None
        from .user_helper_provisioning import SECRET_NAME, _require_sid

        if secret.name != SECRET_NAME:
            return None
        security = _security(security)
        user = security.current_user_sid()
        _require_sid(user)
        if (not _trusted(security, path.parent, user, folder=True)
                or not _trusted(security, path, user, folder=False) or not path.is_file()):
            return None
        from .helper_install_ticket import PAIRING_TAG_CHARS

        # A legacy reinstall can leave another task's unexpired ticket in place.
        prefix_width = len(b"pd-\n") + PAIRING_TAG_CHARS
        with path.open("rb") as source:
            if source.read(prefix_width) != device_id.encode("ascii") + b"\n":
                return None
            activation = source.read(_ACTIVATION_WIDTH + 1)
        return activation if len(activation) == _ACTIVATION_WIDTH else None
    except Exception:
        return None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def read_direct_ticket(secret_file: str | None, *, device_id: str,
                       security: Any = None) -> bytes | None:
    """#9124: the updater's direct-migration ticket, under the same trust rules as the installer's."""
    return read_activation(secret_file, device_id=device_id, security=security,
                           name=DIRECT_TICKET_NAME)


class _DirectMigration:
    """Open the one-use ticket off the pipe thread, then start the direct loop only if it worked."""

    def __init__(self, record: bytes, *, device_id: str, secret_file: str | None, secret: bytes,
                 sessions: Any = None):
        self._stop = threading.Event()
        self._sessions = sessions
        self._handle = None
        self._thread = threading.Thread(
            target=self._run, args=(record, device_id, secret_file, secret), daemon=True,
            name="helper-direct-migration")
        self._thread.start()

    def _run(self, record: bytes, device_id: str, secret_file: str | None, secret: bytes) -> None:
        from .helper_direct_migration import activate_direct_migration
        from .device_key_storage import store_device_key
        from .helper_door_client import https_post
        from .helper_direct_settings import start_direct_path

        try:
            outcome = activate_direct_migration(
                record, device_id=device_id, now=_utc_now, post_factory=https_post,
                store=store_device_key)
        except Exception:
            return
        if outcome != "issued" or self._stop.is_set():
            return
        self._handle = start_direct_path(secret_file=secret_file, secret=secret, sessions=self._sessions)

    def running(self) -> bool:
        """True while the one-use exchange is under way or the direct loop it started is alive."""
        return self._thread.is_alive() or (self._handle is not None and _is_running(self._handle))

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(DEFAULT_TIMEOUT_SECONDS)
        if self._handle is not None:
            self._handle.stop()


class _Activation:
    """Run the one-off exchange independently of the pipe and interrupt pending waits on exit."""

    def __init__(self, record: bytes, device_id: str):
        from .device_key_storage import load_device_key, store_device_key
        from .helper_door_client import https_post
        from .helper_install_ticket import activate_install

        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=activate_install, args=(record,), daemon=True, name="helper-install-activation",
            kwargs={"device_id": device_id, "now": _utc_now, "post_factory": https_post,
                    "store": store_device_key, "load": load_device_key, "wait": self._stop.wait},
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(DEFAULT_TIMEOUT_SECONDS)


def start_helper_path(*, device_id: str, secret_file: str | None, secret: bytes, sessions: Any = None):
    """A fresh handoff owns the first knock; never race the usual jobs client for the same key."""
    record = read_activation(secret_file, device_id=device_id)
    if record is not None:
        try:
            from .helper_install_ticket import _parse_activation

            _, _, expiry = _parse_activation(record, device_id)
            if _utc_now() < expiry:
                return _Activation(record, device_id)
        except ValueError:
            # A malformed record is not an opt-in and cannot disable normal settings.
            pass
        except Exception:
            return None
    ticket = read_direct_ticket(secret_file, device_id=device_id)
    if ticket is not None and _migration_needed(secret_file):
        try:
            from .helper_install_ticket import _parse_activation

            _, _, expiry = _parse_activation(ticket, device_id)
            if _utc_now() < expiry:
                return _DirectMigration(ticket, device_id=device_id, secret_file=secret_file,
                                        secret=secret, sessions=sessions)
        except ValueError:
            # A malformed ticket is not an opt-in and cannot disable regular settings.
            pass
        except Exception:
            return None
    return start_direct_path(secret_file=secret_file, secret=secret, sessions=sessions)


def _is_running(handle: Any) -> bool:
    """Whether a started path is still alive. A handle that cannot say counts as alive, so it is never started twice."""
    if handle is None:
        return False
    probe = getattr(handle, "running", None)
    if callable(probe):
        return bool(probe())
    thread = getattr(handle, "thread", None) or getattr(handle, "_thread", None)
    return True if thread is None else bool(thread.is_alive())


_UNSEEN = object()


class DirectPathWatcher:
    """The start-up look at the direct-path files, repeated while the helper runs.

    The files a handoff writes - the direct settings and the one-use ticket - can appear after the
    helper started. Every few seconds the watcher compares those two files' stamps with what the last
    look judged; only when one was written, replaced or removed does the very same start-up routine
    run again, with every read check unchanged. A path that is still running is never started twice,
    a ticket the routine already judged is never judged twice, and a failure leaves the ordinary path
    exactly as it was.
    """

    def __init__(self, *, device_id: str, secret_file: str | None, secret: bytes,
                 interval: float = DIRECT_WATCH_SECONDS, starter: Any = None, sessions: Any = None) -> None:
        self._arguments = {"device_id": device_id, "secret_file": secret_file, "secret": secret,
                           "sessions": sessions}
        self._secret_file = secret_file
        self._interval = interval
        self._starter = starter or start_helper_path
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._current: Any = None
        self._seen: Any = _UNSEEN
        self.look()  # the start-up look, on the caller's thread, exactly as before
        self._thread = threading.Thread(target=self._run, daemon=True, name="helper-direct-watch")
        self._thread.start()

    def _marks(self) -> Any:
        if not self._secret_file:
            return None
        from .helper_direct_settings import SETTINGS_NAME

        folder = Path(self._secret_file).parent
        marks = []
        for name in (DIRECT_TICKET_NAME, SETTINGS_NAME):
            try:
                found = os.stat(folder / name)
                marks.append((name, found.st_mtime_ns, found.st_size))
            except OSError:
                marks.append((name, None, None))
        return tuple(marks)

    def look(self) -> None:
        """One look: start the path when the files changed since the last attempt and no path runs."""
        with self._lock:
            if self._stop.is_set() or _is_running(self._current):
                return
            try:
                marks = self._marks()
            except Exception:
                return
            if marks == self._seen:
                return
            self._seen = marks
            stale, self._current = self._current, None
            try:
                if stale is not None:
                    stale.stop()
                self._current = self._starter(**self._arguments)
            except Exception:
                self._current = None  # the ordinary path goes on as it is

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            self.look()

    def working(self) -> bool:
        """Whether the direct path is still running somebody's job: one whose end was not told yet."""
        current = self._current
        helper = getattr(getattr(current, "_handle", None) or current, "helper", None)
        return any(not run.told for run in list(getattr(helper, "_runs", {}).values()))

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(DEFAULT_TIMEOUT_SECONDS)
        with self._lock:
            current, self._current = self._current, None
        if current is not None:
            current.stop()


def watch_helper_path(*, device_id: str, secret_file: str | None, secret: bytes,
                      sessions: Any = None) -> DirectPathWatcher:
    """Start the helper's direct path now, and again whenever its files change while the helper runs."""
    return DirectPathWatcher(device_id=device_id, secret_file=secret_file, secret=secret, sessions=sessions)


def _migration_needed(secret_file: str | None) -> bool:
    """Only a helper with direct settings and no key yet opens the ticket.

    Without the settings file the ticket is not an opt-in, and a helper that already holds its
    key has nothing to migrate: both go straight to the ordinary path.
    """
    from .device_key_storage import load_device_key
    from .helper_device_key import DeviceKeyRefused
    from .helper_direct_settings import SETTINGS_NAME

    if not secret_file or not os.path.lexists(Path(secret_file).parent / SETTINGS_NAME):
        return False
    try:
        load_device_key(None)
    except DeviceKeyRefused:
        return True
    return False
