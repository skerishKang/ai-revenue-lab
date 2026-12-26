"""#9124 step six - the one switch that turns helper 0.4's direct path on.

The owner's decision: the switch is a settings file in the helper's own locked folder, written
only by SYSTEM or the Administrators (the installer and the updater), next to ``helper.secret``.
The helper's command line stays exactly the three arguments the #7564 contract pins; nothing is
added to it.

    <folder of helper.secret>\\helper-direct.json
    {"version": 1, "door_origin": "https://<direct door host>", "report_origin": "https://<Chat host>"}

* No file, no direct path. The only thing the helper does without the file is look for it.
* The file is used only when it is exactly what an administrator wrote: not a link, owned by
  SYSTEM or the Administrators, and no account but those two may change it (anyone else may at
  most read it, as the signed-in user must). Anything else is a refusal with a short code, and
  the helper goes on exactly as without the file.
* Both origins follow the enrollment transport's pinned-origin rule: https, port 443, no path,
  no credentials, no query.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .enrollment_http import EnrollmentTransportError, _validate_origin

SETTINGS_NAME = "helper-direct.json"
SETTINGS_VERSION = 1
_KEYS = frozenset({"version", "door_origin", "report_origin"})


class DirectSettingsRefused(Exception):
    """The settings file is there but cannot be trusted or read. ``code`` is a short word."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class DirectSettings:
    door_host: str
    report_host: str


def _security(security: Any):
    if security is not None:
        return security
    if sys.platform != "win32":
        raise DirectSettingsRefused("direct_settings_windows_only")
    from .user_helper_provisioning import WindowsSecurity

    return WindowsSecurity()


def _administrators_only(security: Any, path: Path, *, allowed: int | None = None) -> bool:
    """Owned by SYSTEM or the Administrators, and only those two may change it.

    Every other account may hold the rights in "allowed" and nothing more: plain read by default.
    The helper's folder and the direct settings file pass read plus execute, which is what the
    installer gives the signed-in user on the folder and what the handoff gives Users on the
    settings file. A write, append, delete, delete-child, change-permissions, take-ownership or
    full-control bit on any other account refuses, as does an owner that is not SYSTEM or the
    Administrators.
    """
    from .user_helper_provisioning import (
        ADMINISTRATORS_SID, SYSTEM_SID, _READ, descriptor_facts,
    )

    allowed = _READ if allowed is None else allowed

    trusted = {SYSTEM_SID, ADMINISTRATORS_SID}
    try:
        if security.is_link(str(path)) or security.owner_sid(str(path)) not in trusted:
            return False
        _, _, entries = descriptor_facts(security.describe(str(path)))
    except (OSError, ValueError):
        return False
    return all(account in trusted or mask & ~allowed == 0 for account, mask, _ in entries)


def start_direct_path(*, secret_file: str | None, secret: bytes, sessions: Any = None):
    """The helper's one call: look for the settings file and start the direct path only if it is there.

    Without the file nothing else is imported, read or started.
    """
    if not secret_file or not os.path.lexists(Path(secret_file).parent / SETTINGS_NAME):
        return None
    from .helper_direct_jobs import start_direct_helper

    return start_direct_helper(secret_file=secret_file, secret=secret, sessions=sessions)


def read_direct_settings(folder: str | os.PathLike[str], *, security: Any = None) -> DirectSettings | None:
    """The direct-path settings in ``folder``, None when there is no file, or a refusal."""
    path = Path(folder) / SETTINGS_NAME
    if not os.path.lexists(path):
        return None
    from .user_helper_provisioning import _READ_EXECUTE

    if not _administrators_only(_security(security), path, allowed=_READ_EXECUTE):
        raise DirectSettingsRefused("direct_settings_untrusted")
    try:
        record = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as failed:
        raise DirectSettingsRefused("direct_settings_unreadable") from failed
    if type(record) is not dict or set(record) != _KEYS or record["version"] != SETTINGS_VERSION:
        raise DirectSettingsRefused("direct_settings_unreadable")
    try:
        door_host, _ = _validate_origin(record["door_origin"])
        report_host, _ = _validate_origin(record["report_origin"])
    except EnrollmentTransportError as failed:
        raise DirectSettingsRefused("direct_settings_origin_invalid") from failed
    return DirectSettings(door_host=door_host, report_host=report_host)
