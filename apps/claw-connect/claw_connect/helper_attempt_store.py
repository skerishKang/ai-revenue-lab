"""Durable admission before a PC helper starts a child.

The caller supplies a private local directory and an already authorized
dispatch. An accepted row can resume. Once the start fence commits, the
dispatch can only be observed or settled, even if the child never replied.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import time


_DISPATCH_ID = re.compile(r"dsp_[0-9a-f]{32}")
_NONCE = re.compile(r"[0-9a-f]{16,128}")
_SUFFIX = ".attempt.json"
_RECEIPT_FIELDS = ("job_id", "request_id", "state", "accepted_at", "started_at", "finished_at", "exit_code")
_STATES = {"accepted", "starting", "running", "done", "failed", "killed"}


def _write_output_state(path, record):
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(record, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)
    if os.name != "nt":
        descriptor = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


@contextmanager
def _exclusive_file_lock(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "a+b") as stream:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def is_helper_attempt_id(value):
    return isinstance(value, str) and _DISPATCH_ID.fullmatch(value) is not None


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class HelperAttemptStore:
    """One row and one irreversible start fence per server dispatch ID."""

    def __init__(self, directory):
        self.directory = directory

    @contextmanager
    def _locked_path(self, job_id):
        if not is_helper_attempt_id(job_id):
            raise ValueError("invalid helper dispatch ID")
        path = self.directory / (job_id + _SUFFIX)
        lock = path.with_suffix(".lock")
        if any(entry.is_symlink() for entry in (path, lock, path.with_suffix(path.suffix + ".tmp"))):
            raise ValueError("private helper attempt files required")
        with _exclusive_file_lock(lock):
            yield path

    @staticmethod
    def _read(path, job_id):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        if (not isinstance(record, dict) or record.get("job_id") != job_id
                or not isinstance(record.get("state"), str) or record["state"] not in _STATES
                or not set(_RECEIPT_FIELDS) <= record.keys()):
            raise ValueError("invalid helper attempt record")
        return record

    @staticmethod
    def _receipt(record):
        return {field: record[field] for field in _RECEIPT_FIELDS}

    def admit(self, dispatch_id, *, nonce, owner, request_id, request_fingerprint, cwd):
        if not isinstance(nonce, str) or _NONCE.fullmatch(nonce) is None:
            raise ValueError("invalid helper claim nonce")
        identity = {
            "owner_digest": _digest(owner), "nonce_digest": _digest(nonce),
            "request_fingerprint": _digest(request_fingerprint + "\0" + cwd),
        }
        with self._locked_path(dispatch_id) as path:
            record = self._read(path, dispatch_id)
            if record is None:
                record = {**identity, "job_id": dispatch_id, "request_id": request_id,
                          "state": "accepted", "accepted_at": time.time(), "started_at": None,
                          "finished_at": None, "exit_code": None}
                _write_output_state(path, record)
            elif any(record.get(key) != value for key, value in identity.items()):
                raise ValueError("helper attempt identity mismatch")
            return self._receipt(record)

    def _transition(self, job_id, previous_state, **changes):
        with self._locked_path(job_id) as path:
            record = self._read(path, job_id)
            if record is None or record["state"] != previous_state:
                return False
            _write_output_state(path, {**record, **changes})
            return True

    def fence_start(self, job_id):
        """Commit before calling the process launcher, across helper processes."""
        return self._transition(job_id, "accepted", state="starting")

    def record_started(self, job_id):
        if not self._transition(job_id, "starting", state="running", started_at=time.time()):
            raise RuntimeError("helper start fence is missing")

    def finish(self, job_id, *, state, exit_code):
        self._transition(job_id, "running", state=state, exit_code=exit_code, finished_at=time.time())

    def get(self, job_id):
        with self._locked_path(job_id) as path:
            record = self._read(path, job_id)
            if record is not None:
                return self._receipt(record)
        raise KeyError("unknown job")

    def for_owner(self, owner):
        if not isinstance(owner, str):
            return []
        owner_digest = _digest(owner)
        receipts = []
        for candidate in self.directory.glob("dsp_*" + _SUFFIX):
            job_id = candidate.name.removesuffix(_SUFFIX)
            try:
                with self._locked_path(job_id) as path:
                    record = self._read(path, job_id)
                    if record is not None and record.get("owner_digest") == owner_digest:
                        receipts.append(self._receipt(record))
            except (OSError, ValueError):
                continue
        return receipts
