"""#9124 files level 3 - where the helper keeps the originals of what it changes, and for how long.

The server's own command keeps originals in day folders right below the drive's ``.padiem-backup``.
Those were made with other rights: this module never opens or re-permissions what is in them, and only
sends the days past the period away (``_clean_old_days``), since on a PC whose changes all come to the
helper nobody else would. The helper has one folder of its own beside them for each Windows user,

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
from .helper_recycle_bin import recycle
from .swallowed_failure_log import log_swallowed_failure

_LOG = logging.getLogger(__name__)

BACKUP_FOLDER = ".padiem-backup"
PRUNE_MARKER = ".last-prune"
OLD_DAYS_MARKER = ".last-prune-old-days"
KEEP_DAYS_FILE = ".keep-days"
#: How the server's command names an original: its time, eight letters, then the file's own name.
_OLD_ORIGINAL = re.compile(r"[0-9]{14}-[0-9a-f]{8}-.+", re.DOTALL)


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
def _day_of(name: str) -> date | None:
    try:
        return date.fromisoformat(name) if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", name) else None
    except ValueError:
        return None


def _past_days(folder: Path, keep_days: int) -> list[str]:
    """The day folders in ``folder`` older than the period: exactly a date by name, and no link."""
    last = date.today() - timedelta(days=keep_days)
    past = []
    for entry in list(os.scandir(folder)):
        day = _day_of(entry.name)
        if (day is not None and day <= last and entry.is_dir(follow_symlinks=False)
                and not _is_link(Path(entry.path))):
            past.append(entry.path)
    return past


def _first_today(marker: Path) -> bool:
    """Whether nothing was cleaned here today yet; from now on something was."""
    today = date.today().isoformat()
    if marker.exists() and marker.read_text(encoding="ascii", errors="replace").strip() == today:
        return False
    marker.write_text(today, encoding="ascii")
    return True


def prune(store: Path, keep_days: int) -> dict[str, Any]:
    """Once a day: this user's own backup days older than the period leave. Never raises."""
    result: dict[str, Any] = {"status": "ok", "removed": 0, "failed": 0}
    try:
        if not _first_today(store / PRUNE_MARKER):
            result["status"] = "not_due"
            return result
        for day in _past_days(store, keep_days):
            try:
                try:
                    recycle(day)
                except OSError:
                    shutil.rmtree(day)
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


def _only_originals(day: str) -> bool:
    """Whether everything in an old day folder is an original by its name; what a user put there is not."""
    return all(_OLD_ORIGINAL.fullmatch(entry.name) and not _is_link(Path(entry.path)) for entry in os.scandir(day))


def _clean_old_days(place: Path, keep_days: int) -> None:
    """Once a day for a drive: the server command's own days past the period go to the Recycle Bin.

    One that cannot go there, or that this user may not move, stays; the next day asks again. The day is
    noted in this user's own store and not in the command's marker, which would keep the command, with
    its wider rights, from cleaning what this user could not.
    """
    if _is_link(place) or not _past_days(place, keep_days) or not _first_today(own_store(place) / OLD_DAYS_MARKER):
        return
    for day in _past_days(place, keep_days):
        try:
            if _only_originals(day):
                recycle(day)
        except OSError as exc:
            log_swallowed_failure(_LOG, event="helper_backup_store", stage="old_day", exc=exc)


def _written_period(store: Path) -> int:
    period = store / KEEP_DAYS_FILE
    text = period.read_text(encoding="ascii", errors="replace").strip() if period.is_file() else ""
    return int(text) if text.isdecimal() else 0


def clean_all(places: list[Path] | None = None) -> None:
    """The cleaning without a change: this user's own store on each drive, by its own written period.

    Then the server command's days on every drive, by that drive's period or the one another drive has.
    """
    if sys.platform != "win32":
        return
    from .user_helper_provisioning import _matches

    periods: dict[Path, int] = {}
    try:
        security = _security()
        user_sid = security.current_user_sid()
        for place in _places() if places is None else places:
            if not place.is_dir():
                continue
            store = place / _own_name(user_sid)
            own = store.is_dir() and _matches(security, store, _sddl(user_sid), user_sid)
            periods[place] = _written_period(store) if own else 0
            if periods[place]:
                prune(store, periods[place])
    except Exception as exc:
        log_swallowed_failure(_LOG, event="helper_backup_store", stage="clean", exc=exc)
    known = max(periods.values(), default=0)
    for place, period in periods.items():
        try:
            if period or known:
                _clean_old_days(place, period or known)
        except Exception as exc:
            log_swallowed_failure(_LOG, event="helper_backup_store", stage="old_days", exc=exc)
