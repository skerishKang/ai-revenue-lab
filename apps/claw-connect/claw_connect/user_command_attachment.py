"""Process-local attachments to authenticated user commands."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import struct
import tempfile
import threading
import time

from .user_session_helper import STAGE2_SHELLS, USER_HELPER_REFUSED, UserHelperError

#: A finished job whose acknowledgement never arrived must not hold up an update drain forever.
#: The client's own reply backstop is at least 180 seconds; this leaves a margin past it.
DELIVERY_GRACE_SECONDS = 300  # tier-limit-keep: 4 마지막 결과 전달 확인을 기다리는 상한(초)


def _refused(detail="the command attachment did not verify"):
    return UserHelperError(USER_HELPER_REFUSED, detail)


def _check_control(control, request, secret):
    if not isinstance(control, dict) or set(control) != {"action", "scope", "receipt", "proof"}:
        raise _refused()
    action, scope, receipt, proof = (control[key] for key in ("action", "scope", "receipt", "proof"))
    if (request.shell not in STAGE2_SHELLS or action not in ("start", "attach", "stop", "ack")
            or not isinstance(scope, str) or not re.fullmatch("[0-9a-f]{64}", scope)
            or not isinstance(receipt, str) or not re.fullmatch("[0-9a-f]{32}" if action == "ack" else "", receipt)
            or not isinstance(proof, str) or not re.fullmatch("[0-9a-f]{64}", proof)):
        raise _refused()
    material = "\n".join(("user-command-v1", action, scope, request.nonce, receipt)).encode("ascii")
    expected = hmac.new(secret, material, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(proof, expected):
        raise _refused()
    return action, scope, receipt


class _CommandAttachment:
    """One worker and independently paced readers of its output frames."""

    def __init__(self, request, scope, encode):
        self.request_id = request.request_id
        self.identity = (request.nonce, scope)
        self.stop = threading.Event()
        self.changed = threading.Condition()
        self.output = tempfile.TemporaryFile()
        self.end = 0
        self.final = None
        self.finished_at = None
        self.receipt = secrets.token_hex(16)
        self.readers = 0
        self.started = False
        self.acknowledged = False
        self.encode = encode

    def send(self, frame):
        status = frame["status"]
        if status in ("started", "running"):
            return True
        with self.changed:
            if status in ("stdout", "stderr"):
                data = self.encode(frame)
                self.output.seek(self.end)
                self.output.write(data)
                self.end += len(data)
            elif self.final is None:
                self.final = {**frame, "job_receipt": self.receipt}
                self.finished_at = time.monotonic()
                if status == "ok" and self.stop.is_set():
                    self.final["status"] = "cancelled"
            self.changed.notify_all()
        return True

    def begin(self):
        with self.changed:
            self.started = self.final is None
            return self.started

    def request_stop(self):
        with self.changed:
            if self.final is None:
                self.stop.set()
                if not self.started:
                    self.send({"request_id": self.request_id, "status": "cancelled", "exit_code": None})

    def acknowledge(self, receipt):
        with self.changed:
            if self.final is None or not hmac.compare_digest(self.receipt, receipt):
                raise _refused()
            self.acknowledged = True
            self._release_output()

    def awaiting_delivery(self):
        with self.changed:
            if self.acknowledged:
                return False
            if self.final is None:
                return True
            finished_at = self.finished_at
        if finished_at is None:
            return True
        return time.monotonic() - finished_at < DELIVERY_GRACE_SECONDS

    def _release_output(self):
        if self.acknowledged and not self.readers and self.output is not None:
            self.output.close()
            self.output = None

    def follow(self, connection, heartbeat):
        with self.changed:
            if self.acknowledged and self.final["status"] != "cancelled":
                raise _refused("the executor already received the result")
            self.readers += 1
        try:
            return self._write_reply(connection, heartbeat)
        finally:
            with self.changed:
                self.readers -= 1
                self._release_output()

    def _write_reply(self, connection, heartbeat):
        offset = 0
        connection.write_all(self.encode({
            "request_id": self.request_id, "status": "started", "job_protocol": 1,
        }))
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.end > offset or self.final is not None, heartbeat)
                if self.output is not None and offset < self.end:
                    self.output.seek(offset)
                    header = self.output.read(4)
                    size, = struct.unpack(">I", header)
                    frame = header + self.output.read(size)
                    offset += len(frame)
                    terminal = False
                elif self.final is not None:
                    frame = self.encode(self.final)
                    terminal = True
                else:
                    frame = self.encode({"request_id": self.request_id, "status": "running"})
                    terminal = False
            connection.write_all(frame)
            if terminal:
                return "served"


class CommandAttachments:
    """Keep one job per admitted request ID in this helper process."""

    def __init__(self, admission=None, command_lock=None):
        self.lock = threading.Lock()
        self.jobs = {}
        self.admission = admission
        self.command_lock = command_lock or threading.Lock()

    def serve(self, connection, request, control, *, secret, guard, run, command_lock, encode, heartbeat):
        action, scope, receipt = _check_control(control, request, secret)
        with self.lock:
            job = self.jobs.get(request.request_id)
            if job is None:
                if action not in ("start", "stop") or not guard.accept(request.request_id):
                    raise _refused()
                if self.admission is not None:
                    try:
                        record = self.admission.admit(request)
                    except (OSError, ValueError):
                        self.admission = None
                    else:
                        if record["state"] != "accepted":
                            raise _refused("the command was already admitted")
                job = _CommandAttachment(request, scope, encode)
                self.jobs[request.request_id] = job
                if action == "stop":
                    job.request_stop()
                    if self.admission is not None:
                        self.admission.finish(request, status="cancelled", exit_code=None)
                else:
                    worker = threading.Thread(target=self._run, args=(job, request, run),
                                              name="user-command", daemon=True)
                    try:
                        worker.start()
                    except RuntimeError:
                        self._finish_failed(job)
                        if self.admission is not None:
                            self.admission.finish(request, status="error", exit_code=None)
            if job.identity != (request.nonce, scope):
                raise _refused()
        if action == "ack":
            job.acknowledge(receipt)
            connection.write_all(encode({"request_id": request.request_id, "status": "acknowledged"}))
            return "served"
        if action == "stop":
            job.request_stop()
        return job.follow(connection, heartbeat)

    @staticmethod
    def _finish_failed(job):
        job.send({"request_id": job.request_id, "status": "error", "exit_code": None,
                  "error_code": USER_HELPER_REFUSED})

    def _run(self, job, request, run):
        if self.admission is not None:
            try:
                admitted = self.admission.fence_start(request)
            except (OSError, ValueError):
                self.admission = None
            else:
                if not admitted:
                    self._finish_failed(job)
                    return
                admission = self.admission
                self._run_job(job, request, run, started=lambda: admission.record_started(request))
                return
        with self.command_lock:
            self._run_job(job, request, run, started=None)

    def _run_job(self, job, request, run, *, started):
        admission = self.admission
        finished = (lambda status, exit_code: admission.finish(request, status=status, exit_code=exit_code)
                    if admission is not None else None)
        try:
            if job.begin():
                run(None, request, attachment=job, on_started=started, on_finished=finished)
            if admission is not None:
                with job.changed:
                    final = job.final
                if final is not None:
                    admission.finish(request, status=final["status"], exit_code=final.get("exit_code"))
        except Exception:
            self._finish_failed(job)
            if admission is not None:
                admission.finish(request, status="error", exit_code=None)

    def accept_legacy(self, request_id, guard):
        with self.lock:
            return request_id not in self.jobs and guard.accept(request_id)

    def awaiting_delivery(self):
        with self.lock:
            jobs = list(self.jobs.values())
        return any(job.awaiting_delivery() for job in jobs)

    def close(self):
        with self.lock:
            jobs = list(self.jobs.values())
        for job in jobs:
            job.request_stop()
        for job in jobs:
            with job.changed:
                job.changed.wait_for(lambda: job.final is not None)
                job.acknowledged = True
                job._release_output()
