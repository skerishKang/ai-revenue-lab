"""Minimal per-dispatch admission for authenticated user commands."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import time

from .helper_attempt_store import _exclusive_file_lock, _write_output_state


_LOG = logging.getLogger(__name__)
_DISPATCH_ID = re.compile(r"dsp_[0-9a-f]{32}\Z")
_FIELDS = ("job_id", "state", "accepted_at", "started_at", "finished_at", "exit_code")
_STATES = {"accepted", "starting", "running", "done", "failed", "killed"}


class UserCommandStore:
    """One minimal row and one irreversible start fence per dispatch ID."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, job_id):
        if not isinstance(job_id, str) or _DISPATCH_ID.fullmatch(job_id) is None:
            raise ValueError("invalid helper dispatch ID")
        return self.directory / (job_id + ".json")

    @staticmethod
    def _read(path, job_id):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if (not isinstance(record, dict) or set(record) != set(_FIELDS)
                or record.get("job_id") != job_id or record.get("state") not in _STATES):
            raise ValueError("invalid user command record")
        return record

    def admit(self, job_id):
        with _exclusive_file_lock(self._path(job_id).with_suffix(".lock")):
            path = self._path(job_id)
            record = self._read(path, job_id)
            if record is None:
                record = {
                    "job_id": job_id, "state": "accepted", "accepted_at": time.time(),
                    "started_at": None, "finished_at": None, "exit_code": None,
                }
                _write_output_state(path, record)
            return record

    def _transition(self, job_id, previous_state, **changes):
        with _exclusive_file_lock(self._path(job_id).with_suffix(".lock")):
            path = self._path(job_id)
            record = self._read(path, job_id)
            if record is None or record["state"] != previous_state:
                return False
            _write_output_state(path, {**record, **changes})
            return True

    def fence_start(self, job_id):
        return self._transition(job_id, "accepted", state="starting")

    def record_started(self, job_id):
        if not self._transition(job_id, "starting", state="running", started_at=time.time()):
            raise RuntimeError("helper start fence is missing")

    def finish(self, job_id, *, state, exit_code):
        self._transition(job_id, "running", state=state, exit_code=exit_code, finished_at=time.time())


class UserCommandAdmission:
    """Keep user admission failures from taking down the named-pipe helper."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.store = UserCommandStore(self.directory)

    @staticmethod
    def _dispatch_id(request):
        return "dsp_" + request.request_id.removeprefix("req_")

    def _unavailable(self, error):
        _LOG.warning("user command admission unavailable: %s", type(error).__name__)
        raise error

    def _soft_failure(self, error):
        _LOG.warning("user command admission update failed: %s", type(error).__name__)

    def admit(self, request):
        try:
            return self.store.admit(self._dispatch_id(request))
        except (OSError, ValueError) as error:
            self._unavailable(error)

    def fence_start(self, request):
        try:
            return self.store.fence_start(self._dispatch_id(request))
        except (OSError, ValueError) as error:
            self._unavailable(error)

    def record_started(self, request):
        try:
            self.store.record_started(self._dispatch_id(request))
        except (OSError, ValueError) as error:
            self._soft_failure(error)

    def finish(self, request, *, status, exit_code):
        state = "killed" if status == "cancelled" else (
            "done" if status == "ok" and exit_code == 0 else "failed"
        )
        try:
            self.store.finish(self._dispatch_id(request), state=state, exit_code=exit_code)
        except (OSError, ValueError) as error:
            self._soft_failure(error)


def user_jobs_directory():
    local_app_data = os.environ.get("LOCALAPPDATA")
    if os.name != "nt" or not local_app_data:
        return None
    return Path(local_app_data) / "Padiem" / "helper-jobs"


def _ensure_user_only_folder(directory):
    from .user_helper_provisioning import (
        WindowsSecurity, descriptor_facts, user_only_folder_sddl,
    )

    security = WindowsSecurity()
    user_sid = security.current_user_sid()
    for path in (directory.parent, directory):
        if os.path.lexists(path) and security.is_link(str(path)):
            raise PermissionError("user helper jobs path is a link")
    if not os.path.lexists(directory):
        directory.parent.mkdir(parents=True, exist_ok=True)
        try:
            security.create_folder(str(directory), user_only_folder_sddl(user_sid))
        except FileExistsError:
            pass
    sddl = user_only_folder_sddl(user_sid)
    security.set_access(str(directory), sddl)
    expected_entries = descriptor_facts(security.canonical(sddl))[2]
    if security.owner_sid(str(directory)) != user_sid:
        security.set_owner(str(directory), sddl)
    _, protected, entries = descriptor_facts(security.describe(str(directory)))
    if (security.owner_sid(str(directory)) != user_sid
            or not protected or entries != expected_entries):
        raise PermissionError("user helper jobs folder is not user-only")


def production_admission():
    directory = user_jobs_directory()
    if directory is None:
        return None
    try:
        _ensure_user_only_folder(directory)
        return UserCommandAdmission(directory)
    except (OSError, ValueError) as error:
        _LOG.warning("user command admission disabled: %s", type(error).__name__)
        return None
