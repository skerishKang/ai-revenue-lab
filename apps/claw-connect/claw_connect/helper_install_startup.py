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
_ACTIVATION_WIDTH = 89  # 64 hex digits, a dot and a UTC timestamp with milliseconds.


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


def read_activation(secret_file: str | None, *, device_id: str, security: Any = None) -> bytes | None:
    """Read no bytes until both names and both descriptors have passed verification."""
    if not secret_file:
        return None
    try:
        secret = Path(secret_file)
        path = secret.parent / TICKET_NAME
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


def start_helper_path(*, device_id: str, secret_file: str | None, secret: bytes):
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
    return start_direct_path(secret_file=secret_file, secret=secret)
