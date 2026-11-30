"""SYSTEM-side execution for a protected, installed helper.

The coordinator supplies authenticated dispatches through the in-process API.
The executable entry only checks readiness. Command input, claim renewal and
result submission are owned by the coordinator.
"""
from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys

from claw_connect.background_jobs import BackgroundJobs
from claw_connect.helper_job_cleanup import schedule_helper_job_cleanup
from claw_connect.user_helper_provisioning import (
    ADMINISTRATORS_SID,
    SYSTEM_SID,
    WindowsSecurity,
    descriptor_facts,
)
from kagent.windows_job_object import WindowsJobObject


SYSTEM_BUNDLE = "padiem-system-helper"
SYSTEM_IMAGE = "padiem-system-helper.exe"
SYSTEM_LIBRARIES = "_internal"
SYSTEM_JOBS = "system-jobs"
SYSTEM_REFUSED = 77
_TRUSTED_OWNERS = {SYSTEM_SID, ADMINISTRATORS_SID}
_READ_EXECUTE = 0x1200A9
_PRIVATE_DACL = "O:SYD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"


def _require_system() -> WindowsSecurity:
    if os.name != "nt":
        raise PermissionError("system_helper_windows_required")
    security = WindowsSecurity()
    if security.current_user_sid() != SYSTEM_SID:
        raise PermissionError("system_helper_token_refused")
    return security


def _install_parent() -> Path:
    # CSIDL_COMMON_APPDATA comes from the OS, independent of caller environment.
    shell = ctypes.WinDLL("shell32")
    get_folder = shell.SHGetFolderPathW
    get_folder.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong,
        ctypes.c_wchar_p,
    ]
    get_folder.restype = ctypes.c_long
    location = ctypes.create_unicode_buffer(260)
    if get_folder(None, 0x23, None, 0, location) != 0 or not location.value:
        raise OSError("system_helper_install_location_unavailable")
    return Path(location.value) / "Padiem"


def _assert_trusted_access(
    security: WindowsSecurity, path: Path, *, protected: bool, private: bool = False,
) -> None:
    if security.is_link(str(path)) or security.owner_sid(str(path)) not in _TRUSTED_OWNERS:
        raise PermissionError("system_helper_path_untrusted")
    _, inheritance_cut, entries = descriptor_facts(security.describe(str(path)))
    if not entries or (protected and not inheritance_cut):
        raise PermissionError("system_helper_acl_untrusted")
    for sid, mask, _flags in entries:
        if sid not in _TRUSTED_OWNERS and (private or mask & ~_READ_EXECUTE):
            raise PermissionError("system_helper_acl_untrusted")


def _verify_bundle(
    security: WindowsSecurity, parent: Path, image: Path, library_dir: Path,
) -> None:
    bundle = parent / SYSTEM_BUNDLE
    libraries = bundle / SYSTEM_LIBRARIES
    if image != bundle / SYSTEM_IMAGE or library_dir != libraries:
        raise PermissionError("system_helper_installed_bundle_required")
    for folder in (parent, bundle):
        _assert_trusted_access(security, folder, protected=True)
    if not image.is_file() or not libraries.is_dir():
        raise PermissionError("system_helper_bundle_incomplete")

    def refuse_unreadable(error):
        raise error

    for root, directories, files in os.walk(bundle, onerror=refuse_unreadable):
        for name in directories + files:
            _assert_trusted_access(security, Path(root) / name, protected=False)


def _installed_parent(security: WindowsSecurity) -> Path:
    if not getattr(sys, "frozen", False) or not getattr(sys, "_MEIPASS", None):
        raise PermissionError("system_helper_installed_bundle_required")
    parent = _install_parent()
    _verify_bundle(security, parent, Path(sys.executable), Path(sys._MEIPASS))
    return parent


def _private_job_directory(security: WindowsSecurity, parent: Path) -> Path:
    jobs = parent / SYSTEM_JOBS
    if not os.path.lexists(jobs):
        try:
            security.create_folder(str(jobs), _PRIVATE_DACL)
        except FileExistsError:
            pass
    _assert_trusted_access(security, jobs, protected=True, private=True)
    if not jobs.is_dir():
        raise PermissionError("system_helper_job_directory_untrusted")
    return jobs


class SystemJobRunner:
    """Use the existing dispatch receipts, grants and Job Objects for SYSTEM work."""

    def __init__(self, runtime, *, max_concurrent: int):
        security = _require_system()
        parent = _installed_parent(security)
        directory = _private_job_directory(security, parent)
        self._jobs = BackgroundJobs(directory, runtime=runtime, max_concurrent=max_concurrent)
        self._cleanup_stop = schedule_helper_job_cleanup(directory)

    def start(self, command_spec, *, job_owner: str, dispatch_id: str, nonce: str, user_mode: bool):
        if user_mode is not False:
            raise PermissionError("system_helper_mode_refused")
        return self._jobs.start(command_spec, job_owner=job_owner, dispatch_id=dispatch_id, nonce=nonce)

    def status(self, dispatch_id: str) -> dict:
        return self._jobs.status(dispatch_id)

    def output(self, dispatch_id: str, offset: int, length: int) -> str:
        return self._jobs.output(dispatch_id, offset, length)

    def stop(self, dispatch_id: str) -> bool:
        return self._jobs.kill(dispatch_id)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args not in ([], ["--check"], ["--check-token"]):
        return 64
    try:
        security = _require_system()
        if args != ["--check-token"]:
            _installed_parent(security)
        with WindowsJobObject():
            return 0
    except (OSError, ValueError):
        return SYSTEM_REFUSED


if __name__ == "__main__":
    raise SystemExit(main())
