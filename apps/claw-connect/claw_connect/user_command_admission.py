"""Durable per-dispatch admission for authenticated user commands."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .helper_attempt_store import HelperAttemptStore
from .user_session_helper import working_directory


class UserCommandAdmission:
    """Share the helper attempt authority without replacing the pipe runner."""

    def __init__(self, directory, *, owner: str):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.owner = owner
        self.store = HelperAttemptStore(self.directory)

    @staticmethod
    def _dispatch_id(request):
        return "dsp_" + request.request_id.removeprefix("req_")

    def admit(self, request):
        return self.store.admit(
            self._dispatch_id(request), nonce=request.nonce, owner=self.owner,
            request_id=request.request_id,
            request_fingerprint=hashlib.sha256(request.material()).hexdigest(),
            cwd=request.cwd or working_directory(request.cwd),
        )

    def fence_start(self, request):
        return self.store.fence_start(self._dispatch_id(request))

    def record_started(self, request):
        self.store.record_started(self._dispatch_id(request))

    def finish(self, request, *, status, exit_code):
        state = "killed" if status == "cancelled" else (
            "done" if status == "ok" and exit_code == 0 else "failed"
        )
        self.store.finish(self._dispatch_id(request), state=state, exit_code=exit_code)
