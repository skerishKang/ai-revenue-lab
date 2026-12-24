"""#9124 files level 3 - where the helper keeps the originals of what it changes, and for how long.

The server's own command keeps originals in day folders right below the drive's ``.padiem-backup``.
Those were made with other rights and stay exactly as they are: this module never reads, cleans or
re-permissions them. The helper has one folder of its own beside them for each Windows user,

    <drive>:\\.padiem-backup\\u-<word made from the user's SID>\\<yyyy-MM-dd>\\<stamp>-<name>

* Only that user and Administrators are named on it, from its first moment (it is created already
  carrying its descriptor), and inheritance is cut. A folder of that name that does not carry exactly
  that is not used: the change then stops with ``backup_failed``.
* A day folder older than the retention period leaves at most once a day: with the next change, or
  without one, when the running helper sees a new day (``clean_all``). The period is the server's; it
  comes with every change and is written beside the days, so the cleaning needs no number of its own.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
import string
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from .helper_file_ops import _is_link
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

BACKUP_FOLDER = ".padiem-backup"
PRUNE_MARKER = ".last-prune"
KEEP_DAYS_FILE = ".keep-days"


def backup_place(root: str) -> Path:
    """The backup folder on the approved folder's own drive."""
    drive = os.path.splitdrive(root)[0]
    return Path(drive + "\\" if drive else root, BACKUP_FOLDER)


def _sddl(user_sid: str) -> str:
    from .user_helper_provisioning import ADMINISTRATORS_SID, _require_sid

    _require_sid(user_sid)
    return f"O:{user_sid}D:PAI(A;OICI;FA;;;{ADMINISTRATORS_SID})(A;OICI;FA;;;{user_sid})"


def _security() -> Any:
    from .user_helper_provisioning import WindowsSecurity

    return WindowsSecurity()


def _own_name(user_sid: str) -> str:
    return "u-" + hashlib.blake2s(user_sid.encode("ascii"), digest_size=8).hexdigest()


def own_store(place: Path) -> Path:
    """This user's own folder at ``place``, made when missing; OSError when it is not exactly that."""
    place.mkdir(exist_ok=True)
    if _is_link(place):
        raise OSError("the backup folder is a link")
    if sys.platform != "win32":
        store = place / "u-local"
        store.mkdir(mode=0o700, exist_ok=True)
        return store
    from .user_helper_provisioning import _matches

    security = _security()
    user_sid = security.current_user_sid()
    store = place / _own_name(user_sid)
    if not os.path.lexists(store):
        security.create_folder(str(store), _sddl(user_sid))
    if not _matches(security, store, _sddl(user_sid), user_sid):
        raise OSError("the backup folder is not this user's own")
    return store


def keep_original(target: str, *, place: Path, day: str, name: str, keep_days: int) -> tuple[str, dict[str, Any]]:
    """Copy one original into this user's own store: (where it is, the day's cleaning)."""
    store = own_store(place)
    folder = store / day
    folder.mkdir(exist_ok=True)
    if _is_link(folder):
        raise OSError("the backup day is a link")
    shutil.copy2(target, folder / name)
    (store / KEEP_DAYS_FILE).write_text(str(keep_days), encoding="ascii")
    return str(folder / name), prune(store, keep_days)


# -- the cleaning ------------------------------------------------------------------------------------
def recycle(path: str) -> None:
    """Send one path to this user's Recycle Bin without a dialog; an error is raised, never shown."""
    import ctypes
    from ctypes import wintypes

    class Operation(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT), ("pFrom", wintypes.LPCWSTR),
                    ("pTo", wintypes.LPCWSTR), ("fFlags", ctypes.c_ushort), ("aborted", wintypes.BOOL),
                    ("mappings", ctypes.c_void_p), ("title", wintypes.LPCWSTR)]

    names = ctypes.create_unicode_buffer(os.path.abspath(path) + "\0")
    # FO_DELETE; allow undo (the Recycle Bin), no confirmation, no progress window, no error window.
    asked = Operation(None, 3, ctypes.cast(names, wintypes.LPCWSTR), None, 0x40 | 0x10 | 0x4 | 0x400,
                      False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(asked)) != 0 or asked.aborted:
        raise OSError("the entry did not go to the Recycle Bin")


def _day_of(name: str) -> date | None:
    try:
        return date.fromisoformat(name) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", name) else None
    except ValueError:
        return None


def prune(store: Path, keep_days: int) -> dict[str, Any]:
    """Once a day: this user's own backup days older than the period leave. Never raises."""
    result: dict[str, Any] = {"status": "ok", "removed": 0, "failed": 0}
    try:
        marker, today = store / PRUNE_MARKER, date.today()
        if marker.exists() and marker.read_text(encoding="ascii", errors="replace").strip() == today.isoformat():
            result["status"] = "not_due"
            return result
        marker.write_text(today.isoformat(), encoding="ascii")
        for entry in list(os.scandir(store)):
            day = _day_of(entry.name)
            if (day is None or day > today - timedelta(days=keep_days)
                    or not entry.is_dir(follow_symlinks=False) or _is_link(Path(entry.path))):
                continue
            try:
                try:
                    recycle(entry.path)
                except (OSError, AttributeError):
                    shutil.rmtree(entry.path)
                result["removed"] += 1
            except OSError as exc:
                result["failed"] += 1
                log_swallowed_failure(_LOG, event="helper_backup_store", stage="prune", exc=exc)
        if result["failed"]:
            result["status"] = "partial"
    except Exception as exc:
        result["status"] = "failed"
        result["failed"] += 1
        log_swallowed_failure(_LOG, event="helper_backup_store", stage="prune", exc=exc)
    return result


def _places() -> list[Path]:
    """The backup folder of every fixed or removable drive; a network drive is never touched."""
    import ctypes

    kind = ctypes.windll.kernel32.GetDriveTypeW
    drives = [letter + ":\\" for letter in string.ascii_uppercase]
    return [Path(drive, BACKUP_FOLDER) for drive in drives if kind(ctypes.c_wchar_p(drive)) in (2, 3)]


def clean_all(places: list[Path] | None = None) -> None:
    """The cleaning without a change: this user's own store on each drive, by its own written period."""
    if sys.platform != "win32":
        return
    from .user_helper_provisioning import _matches

    try:
        security = _security()
        user_sid = security.current_user_sid()
        for place in _places() if places is None else places:
            store = place / _own_name(user_sid)
            if not store.is_dir() or not _matches(security, store, _sddl(user_sid), user_sid):
                continue
            period = store / KEEP_DAYS_FILE
            text = period.read_text(encoding="ascii", errors="replace").strip() if period.is_file() else ""
            if text.isdecimal() and int(text):
                prune(store, int(text))
    except Exception as exc:
        log_swallowed_failure(_LOG, event="helper_backup_store", stage="clean", exc=exc)
