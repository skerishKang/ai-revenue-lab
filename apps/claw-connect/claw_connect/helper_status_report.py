"""The helper tells the server its own state: versions, update result, shares, drives (#9124).

Until now the remote management agent read these from outside. This is the same information in the same
shape, read by the helper itself and sent to its own signed door (the server's ``pc_helper_status``).

* When: once after it started, when one of the files it reads changed, and when the server asks. The jobs
  door says on every answer whether the server has a status door and what it wants; a server that says
  nothing is told nothing. The drives are read only when they are asked for. There is no timer here.
* What it cannot read is not known, and not known is never said to be missing: a flag is ``None`` and any
  other field is left out. The helper is the signed-in user, who may not look at the scheduled tasks.
* What is sent: the fields of ``own_state`` and ``drive_list`` and nothing else. Never a file name, a file's
  content, an account name or a path other than a drive's own letter and a mapped share's address.
* No PowerShell and no other program is started. The work is done on a thread of its own, one report at a
  time, so a slow disk never holds up the next job.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from .helper_door_client import (
    DoorAnswer, HelperDoorClient, NONCE_HEADER, PROOF_HEADER, PUBLIC_KEY_HEADER, Post, TIME_HEADER,
)
from .swallowed_failure_log import log_and_return
from .user_helper_share_candidates import share_candidates_path

_LOG = logging.getLogger(__name__)

#: The server's names (``app.pc_device_key_wire``), copied for the EXE; a parity test holds them equal.
STATUS_PATH = "/api/pc/helper/status"
STATUS_SIGNATURE_DOMAIN = "padiem-pc-device-status:v1"
#: The fixed words the server takes (``padiem_ai_core.pc_helper_ready``), copied and held equal the same way.
UPDATE_RESULTS = frozenset({
    "current", "pending", "success", "hash_mismatch", "signature_mismatch", "manifest_rejected",
    "download_failed", "deferred", "rollback", "registration_failed", "available", "drift_repaired",
    "drift_repair_limited", "run_failed"})
FAILED_STEPS = frozenset({"run", "status", "manifest", "download", "hash", "replace"})
REGISTRATION_ERRORS = frozenset({
    "updater_running", "excluded_computer", "missing_fixed_source", "invalid_install_record",
    "installed_digest_mismatch", "task_registration_failed", "task_registration_timeout",
    "task_process_start_failed", "version_unavailable"})
_FAILED_ERROR = re.compile(r"[a-z_]{1,60}")
#: Words an older server does not take. They must not cost the rest of the report.
_MAY_BE_REFUSED = ("share_candidates", "update_failed_error", "install_record_broken")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_LOWER_SHA256 = re.compile(r"[0-9a-f]{64}")
_RELEASE = re.compile(r"[0-9][0-9A-Za-z._-]{0,63}")
_INSTALL_ID = re.compile(r"[0-9a-fA-F]{32}|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_DRIVE_KINDS = {2: "removable", 3: "fixed", 4: "network", 5: "cdrom", 6: "ramdisk"}
_HELPER_TASK = "PadiemUserSessionHelper"
_UPDATER_TASK = "PadiemUserHelperUpdater"
_SENT, _LATER, _REFUSED = "sent", "later", "refused"


def status_message(sent_at: str, nonce: str, body_sha256: str) -> bytes:
    return "\n".join((STATUS_SIGNATURE_DOMAIN, "POST", STATUS_PATH, sent_at, nonce, body_sha256)).encode("ascii")


def there(path: Path) -> bool | None:
    """Whether it is there; None when this user may not look.

    "Not found" is believed only from somebody who may list the folder it would be in: to anybody
    else a hidden file and a missing one can look the same.
    """
    try:
        os.stat(path)
        return True
    except FileNotFoundError:
        try:
            with os.scandir(path.parent):
                # A 32-bit process is shown another system folder, so its "not found" is about that one.
                return False if sys.maxsize > 2 ** 32 else None
        except FileNotFoundError:
            return there(path.parent)
        except OSError:
            return None
    except OSError:
        return None


def task_there(name: str, *, windows: Path) -> bool | None:
    """Whether one of our scheduled tasks exists: its file, else the scheduler's own list when it may be read."""
    seen = there(windows / "System32" / "Tasks" / "Padiem" / name)
    if seen is not None or sys.platform != "win32":
        return seen
    import winreg

    try:
        with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Schedule\TaskCache\Tree\Padiem" + "\\" + name):
            return True
    except OSError:
        # Hidden and missing look the same from here.
        return None


def _json_file(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    return value if type(value) is dict else None


def _digest(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _matches(shape: re.Pattern, value: Any) -> bool:
    return isinstance(value, str) and shape.fullmatch(value) is not None


def recorded(record: dict | None) -> dict[str, Any]:
    """The install record's fields the server knows. No record, or one without a release, says nothing."""
    if record is None or record.get("status") != "installed" or not _matches(_SHA256, record.get("sha256")):
        return {}
    sha = record["sha256"].lower()
    said: dict[str, Any] = {"helper_status_present": True, "helper_sha256": sha, "helper_build": sha[:12]}  # tier-limit-keep: 3 받는 쪽 한계 - 서버가 받는 빌드 이름은 해시 앞 12자다
    if _matches(_RELEASE, record.get("version")):
        said["helper_version"] = record["version"]
    for name in ("parser_sha256", "release_manifest_sha256"):
        if _matches(_SHA256, record.get(name)):
            said[name] = record[name].lower()
    if _matches(_INSTALL_ID, record.get("device_id")):
        # The installer's number itself stays here; the server compares its digest.
        said["helper_install_ref_sha256"] = hashlib.sha256(record["device_id"].lower().encode("ascii")).hexdigest()
    if type(record.get("auto_update")) is bool:
        said["auto_update"] = record["auto_update"]
    if _matches(_LOWER_SHA256, record.get("update_target_sha256")):
        said["update_target_sha256"] = record["update_target_sha256"]
    result = record.get("update_result")
    if isinstance(result, str) and result in UPDATE_RESULTS:
        said["update_result"] = result
        step, error = record.get("update_failed_step"), record.get("update_registration_error")
        if result == "run_failed" and isinstance(step, str) and step in FAILED_STEPS:
            said["update_failed_step"] = step
        if result == "run_failed" and _matches(_FAILED_ERROR, record.get("update_failed_error")):
            said["update_failed_error"] = record["update_failed_error"]
        if result == "registration_failed" and isinstance(error, str) and error in REGISTRATION_ERRORS:
            said["update_registration_error"] = error
        drift = ("drift_old_sha256", "drift_new_sha256")
        if result == "drift_repaired" and all(_matches(_LOWER_SHA256, record.get(name)) for name in drift):
            said.update({name: record[name] for name in drift})
    return said


class Places:
    """The files this report reads, all fixed by the installer."""

    def __init__(self, *, data: Path | None = None, windows: Path | None = None, shares: Path | None = None) -> None:
        data = data or Path(os.environ.get("ProgramData") or r"C:\ProgramData")
        self.windows = windows or Path(os.environ.get("SystemRoot") or r"C:\Windows")
        self.install = data / "Padiem"
        self.record = self.install / "helper-status.json"
        self.updater = data / "PadiemHelperUpdater" / "update.ps1"
        self.shares = shares or share_candidates_path()

    def marks(self) -> tuple:
        """Something that changes when one of the files does."""
        found = []
        for path in (self.record, self.updater, self.shares):
            try:
                seen = os.stat(path)
                found.append((seen.st_mtime_ns, seen.st_size))
            except OSError:
                found.append(None)
        return tuple(found)


def _record_state(path: Path) -> dict[str, Any]:
    """The install record's fields; for a file that was read but tells no installation, only that."""
    try:
        text = path.read_bytes()
    except OSError:
        return {}  # not there, or held by its writer: nothing is known
    try:
        value = json.loads(text.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        value = None
    return recorded(value if type(value) is dict else None) or {"install_record_broken": True}


def own_state(places: Places) -> dict[str, Any]:
    """Everything this helper can say about itself, in the server's readiness shape."""
    state: dict[str, Any] = {
        # This very process runs in the user's session and serves the helper's pipe.
        "pipe_open": True, "interactive_session": True, "helper_build": None,
        "install_dir_present": there(places.install),
        "task_present": task_there(_HELPER_TASK, windows=places.windows),
        **_record_state(places.record),
    }
    updater, source = task_there(_UPDATER_TASK, windows=places.windows), there(places.updater)
    if updater is not None:
        state["updater_task_present"] = updater
    if source is not None:
        state["updater_source_present"] = source
        digest = _digest(places.updater) if source else None
        if digest is not None:
            state["updater_source_sha256"] = digest
    shares = (_json_file(places.shares) or {}).get("share_candidates")
    if isinstance(shares, list) and shares:
        state["share_candidates"] = shares
    return state


def drive_list() -> list[dict[str, Any]] | None:
    """The drives this user sees, or None when Windows did not say. Never an empty list for a failure."""
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.SetThreadErrorMode(1, None)  # an empty card reader answers with an error, not with a window
    letters = kernel.GetLogicalDrives()
    if not letters:
        return None
    drives = []
    for place in range(26):
        if not letters >> place & 1:
            continue
        root = chr(ord("A") + place) + ":\\"
        kind = _DRIVE_KINDS.get(kernel.GetDriveTypeW(root), "unknown")
        name, free, total = "", None, None
        if kind != "network":
            # A server that is away would hold the question for a long time; its letter is enough.
            label = ctypes.create_unicode_buffer(wintypes.MAX_PATH + 1)
            if kernel.GetVolumeInformationW(root, label, len(label), None, None, None, None, 0):
                name = "".join(letter for letter in label.value if letter.isprintable())
            free_bytes, total_bytes = ctypes.c_ulonglong(), ctypes.c_ulonglong()
            if kernel.GetDiskFreeSpaceExW(root, None, ctypes.byref(total_bytes), ctypes.byref(free_bytes)):
                free, total = free_bytes.value, total_bytes.value
        drives.append({"path": root[0] + ":/", "name": name, "kind": kind,
                       "free_bytes": free, "total_bytes": total})
    return drives


class StatusReport:
    """Called after every take with what the server wants; reports on a thread of its own when there is a reason."""

    def __init__(self, *, key: Any, door: HelperDoorClient, post: Post, places: Places | None = None,
                 drives: Callable[[], list | None] = drive_list, start: Callable | None = None) -> None:
        self._key, self._door, self._post = key, door, post
        self._places = places or Places()
        self._drives = drives
        self._start = start or self._on_a_thread
        self._busy = threading.Lock()
        #: The marks of the files as they were last reported; None before the first report.
        self._told: tuple | None = None

    @staticmethod
    def _on_a_thread(work: Callable[[], None]) -> None:
        threading.Thread(target=work, name="padiem-helper-status", daemon=True).start()

    def __call__(self, wanted: Any) -> None:
        if not isinstance(wanted, list):
            return  # a server without a status door
        marks = self._places.marks()
        state, drives = "helper" in wanted or marks != self._told, "drives" in wanted
        if not (state or drives) or not self._busy.acquire(blocking=False):
            return

        def work() -> None:
            try:
                if state:
                    self._tell_state(marks, asked="helper" in wanted or self._told is None)
                if drives:
                    listed = self._drives()
                    if listed is not None:
                        self._send({"drives": listed})
            except Exception as exc:
                log_and_return(exc, "helper_status_report", "report", None)
            finally:
                self._busy.release()

        self._start(work)

    def _tell_state(self, marks: tuple, *, asked: bool) -> None:
        state = own_state(self._places)
        if "helper_sha256" not in state and not asked:
            return  # the record is being replaced right now; the next take looks again
        word = self._send({"helper": state})
        if word == _REFUSED and any(name in state for name in _MAY_BE_REFUSED):
            # One share or word the server does not take must not cost the rest.
            word = self._send({"helper": {name: value for name, value in state.items() if name not in _MAY_BE_REFUSED}})
        if word != _LATER:
            self._told = marks

    def _send(self, said: dict[str, Any]) -> str:
        body = json.dumps({"node": self._key.node, **said}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        sent_at, nonce = str(self._door.now()), secrets.token_hex(16)
        message = status_message(sent_at, nonce, hashlib.sha256(body).hexdigest())
        try:
            answer = self._post(STATUS_PATH, {
                PUBLIC_KEY_HEADER: self._key.public_hex, TIME_HEADER: sent_at, NONCE_HEADER: nonce,
                PROOF_HEADER: self._key.sign(message).hex(), "Content-Type": "application/json"}, body)
        except Exception as exc:
            return log_and_return(exc, "helper_status_report", "send", _LATER)
        status = answer.status if isinstance(answer, DoorAnswer) else 0
        word = _SENT if status == 200 else _REFUSED if 400 <= status < 429 else _LATER
        _LOG.info("helper_status said=%s result=%s", "+".join(sorted(said)), word)
        return word


def status_report(*, key: Any, door: HelperDoorClient, post: Post) -> StatusReport | None:
    """The report of this PC's helper, on Windows; nothing anywhere else."""
    return StatusReport(key=key, door=door, post=post) if sys.platform == "win32" else None


__all__ = ["Places", "STATUS_PATH", "STATUS_SIGNATURE_DOMAIN", "StatusReport", "drive_list", "own_state",
           "recorded", "status_message", "status_report", "task_there", "there"]
