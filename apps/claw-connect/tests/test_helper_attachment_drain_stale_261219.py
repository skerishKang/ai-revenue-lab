"""A finished unacknowledged attachment must not block the helper update drain forever."""
from __future__ import annotations

import json
import sys
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = APP_ROOT.parents[1]
for source in (APP_ROOT, REPO_ROOT / "apps" / "korean-ai-code-agent" / "src",
               REPO_ROOT / "packages" / "padiem-ai-core"):
    if str(source) not in sys.path:
        sys.path.insert(0, str(source))

from claw_connect import user_helper_service as service
from claw_connect.user_command_attachment import (
    DELIVERY_GRACE_SECONDS,
    CommandAttachments,
    _CommandAttachment,
)


class _Request:
    request_id = "req_" + "a" * 32
    nonce = "b" * 64


def _finished_job():
    job = _CommandAttachment(
        _Request(), "c" * 64, lambda frame: json.dumps(frame).encode("utf-8"),
    )
    job.send({"request_id": _Request.request_id, "status": "ok", "exit_code": 0})
    return job


def _jobs_with(job):
    jobs = CommandAttachments()
    jobs.jobs[job.request_id] = job
    return jobs


def test_finished_job_does_not_hold_drain_after_ack_grace():
    job = _finished_job()
    job.finished_at -= DELIVERY_GRACE_SECONDS + 1
    jobs = _jobs_with(job)
    assert job.acknowledged is False
    assert not jobs.awaiting_delivery()


def test_recent_finished_job_still_waits_for_its_acknowledgement():
    job = _finished_job()
    jobs = _jobs_with(job)
    assert jobs.awaiting_delivery()
    job.finished_at -= DELIVERY_GRACE_SECONDS - 1
    assert jobs.awaiting_delivery()
    job.acknowledge(job.receipt)
    assert not jobs.awaiting_delivery()


def test_running_job_always_blocks_drain():
    job = _CommandAttachment(
        _Request(), "c" * 64, lambda frame: json.dumps(frame).encode("utf-8"),
    )
    jobs = _jobs_with(job)
    assert job.final is None
    assert jobs.awaiting_delivery()


def test_serve_loop_exits_when_only_a_stale_finished_job_is_unacknowledged(monkeypatch):
    job = _finished_job()
    job.finished_at -= DELIVERY_GRACE_SECONDS + 1
    jobs = _jobs_with(job)
    monkeypatch.setattr(service, "CommandAttachments", lambda **_: jobs)

    class Sessions:
        def has_live_sessions(self):
            return False

    class Listener:
        accepts = 0

        def accept(self, timeout):
            self.accepts += 1
            raise AssertionError("stale finished attachment blocked the update drain")

    listener = Listener()
    result = service.serve_pipe(
        device_id="test", secret=b"fixture", listener=listener, sessions=Sessions(),
        update_requested=lambda: True, announce_ready=lambda: None,
    )
    assert listener.accepts == 0
    assert result.served == 0
