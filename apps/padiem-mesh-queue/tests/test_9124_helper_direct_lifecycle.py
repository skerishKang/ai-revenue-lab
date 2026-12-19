"""#9124 direct command lifecycle: one real child, retry only its stored result.

The first three tests join the real JobRun and report inbox. The final test joins
Chat, the queue, the signed helper client and the ordinary Mesh result route.
Only test-local marker files and shells are used; no managed PC or service is
contacted.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import threading
import time

import pytest

QUEUE = Path(__file__).resolve().parents[1]
for _root in (QUEUE.with_name("padiem-chat"), QUEUE):
    if str(_root) not in sys.path:
        sys.path.insert(0, str(_root))
if str(QUEUE.with_name("claw-connect")) not in sys.path:
    sys.path.append(str(QUEUE.with_name("claw-connect")))

from app.d1_sqlite import SqliteD1  # noqa: E402
from app.oracle_mesh_helper_report import read_report  # noqa: E402
from claw_connect import helper_direct_jobs as direct  # noqa: E402
from claw_connect.helper_device_key import DeviceKey  # noqa: E402
from claw_connect.helper_door_client import HelperDoorClient  # noqa: E402
from kagent.local_agent_helper_results import HELPER_FINALS_PATH, completed_helper_job  # noqa: E402
from kagent.local_agent_oracle_mesh_executor import (  # noqa: E402
    POLL_PATH, RESULT_PATH, OracleMeshExecutor,
)
from pc_helper_command_store import PcHelperCommandStore  # noqa: E402
from test_9124_11_helper_chunks import (  # noqa: E402
    DISPATCH, _run, bind_attempt_nonces, record_result, set_current_attempt,
    store as inbox_fixture,
)
from test_9124_helper_commands import NODE, make_loop  # noqa: E402,F401
from test_9124_helper_direct_e2e import Bridge, SECRET  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="real marker children need Windows shells")


def current_nonce(db):
    return db.execute("SELECT nonce_sha256 FROM oracle_mesh_dispatch WHERE dispatch_id=?",
                      (DISPATCH,)).fetchone()[0]


def marker_job(marker):
    path = str(marker).replace("'", "''")
    command = ("[IO.File]::AppendAllText('%s', \"run`r`n\", "
               "[Text.UTF8Encoding]::new($false))" % path)
    material = {"shell": "powershell", "command": command,
                "cwd": None, "timeout_seconds": 0, "distro": None}
    expires = datetime.fromtimestamp(time.time() + 3600, timezone.utc).isoformat().replace("+00:00", "Z")
    return {"dispatch_id": DISPATCH, "attempt": 2, "lease_until": int(time.time()) + 3,
            "expires_at": expires, "kind": "command", "command_text": json.dumps(material),
            "read_only": False}


class ReportingDoor:
    """Send JobRun's bodies to the real inbox and expose the two lost-answer cases."""

    def __init__(self, report_store, db, *, lose_first_final=False, release_after_final=False):
        self.store = report_store
        self.db = db
        self.lose_first_final = lose_first_final
        self.release_after_final = release_after_final
        self.finals_seen = 0

    def report(self, dispatch_id, seq, body):
        digest = hashlib.sha256(body).hexdigest()
        report = read_report(body)
        kind = report["kind"]
        answer = _run(self.store.accept_helper_report(
            dispatch_id=dispatch_id, seq=seq, body_sha256=digest,
            kind=kind, data=report.get("data"), final=report.get("final"),
            attempt=report.get("attempt")))
        if kind == "final":
            self.finals_seen += 1
            if self.release_after_final:
                return "released", None, None
            if self.lose_first_final and self.finals_seen == 1:
                # The queue already accepted the bytes. Only the acknowledgement
                # is missing, and Chat has now stored that result.
                record_result(self.db, current_nonce(self.db))
                return "unreachable", None, None
        word = answer.get("outcome")
        if word in ("accepted", "duplicate"):
            return "accepted", answer.get("next_seq"), None
        if word == "released":
            return "released", None, None
        if word == "out_of_order":
            return "out_of_order", answer.get("next_seq"), None
        if word == "stale_attempt":
            return "stale_attempt", answer.get("next_seq"), None
        return "stop", None, None


def run_marker(report_store, door, marker):
    job = marker_job(marker)
    run = direct.JobRun(job, jobs=door, execute=direct._serve,
                        request=direct.build_request(job, SECRET),
                        wait=lambda seconds: False, clock=lambda: int(time.time()))
    run.every = 0.05
    word = run.run()
    assert word == "released"
    assert door.finals_seen >= 1
    assert marker.read_text(encoding="utf-8").split() == ["run"]
    return word


def test_lost_final_answer_retries_the_result_without_running_the_child_again(inbox_fixture, tmp_path):
    report_store, db = inbox_fixture
    set_current_attempt(db, 2)
    bind_attempt_nonces(db)
    marker = tmp_path / "once-marker.txt"
    door = ReportingDoor(report_store, db, lose_first_final=True)

    assert run_marker(report_store, door, marker) == "released"
    assert door.finals_seen == 2
    assert marker.read_text(encoding="utf-8").split() == ["run"]


class RelayTransport:
    """Queue finals from the real store; the result route fails once, then accepts."""

    def __init__(self, commands):
        self.commands = commands
        self.calls = []
        self.results = []

    def __call__(self, path, payload):
        self.calls.append(path)
        if path == HELPER_FINALS_PATH:
            return 200, {"ok": True, "job": _run(self.commands.next_final())}
        if path == RESULT_PATH:
            self.results.append(payload)
            return (503, {"ok": False}) if self.calls.count(RESULT_PATH) == 1 else (200, {"ok": True})
        if path == POLL_PATH:
            return 200, {"ok": True, "dispatch": None}
        raise AssertionError("unexpected transport path: " + path)


class NoPcRead:
    def read_bytes(self, **_):
        raise AssertionError("a stored-result retry must not read the PC")


def test_result_post_503_resends_stored_bytes_without_another_pc_execution(inbox_fixture, tmp_path):
    report_store, db = inbox_fixture
    set_current_attempt(db, 2)
    bind_attempt_nonces(db)
    marker = tmp_path / "result-503-marker.txt"
    door = ReportingDoor(report_store, db, release_after_final=True)
    assert run_marker(report_store, door, marker) == "released"
    commands = PcHelperCommandStore(SqliteD1(db), history=None, jobs=None, reports=report_store)
    channel = RelayTransport(commands)
    executor = OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="fixture-channel-secret",
        queue_origin="https://queue.invalid", read_port=NoPcRead(), transport=channel,
        helper_results=True, pending_dir=str(tmp_path / "result-hold"))

    failed = executor.run_once()
    assert failed["ok"] is False and failed["resend_pending"] is True and failed["status"] == 503
    accepted = executor.run_once()
    assert accepted["ok"] is True
    assert channel.calls.count(HELPER_FINALS_PATH) == 1
    assert channel.calls.count(RESULT_PATH) == 2
    assert [payload["termination"] for payload in channel.results] == ["exited", "exited"]
    assert channel.results[0]["exit_code"] == channel.results[1]["exit_code"] == 0
    assert channel.results[0]["content_sha256"] == channel.results[1]["content_sha256"]
    assert marker.read_text(encoding="utf-8").split() == ["run"]


def test_ok_without_an_exit_code_becomes_error_then_no_exit_code(inbox_fixture, tmp_path):
    report_store, db = inbox_fixture
    set_current_attempt(db, 2)
    bind_attempt_nonces(db)
    door = ReportingDoor(report_store, db, release_after_final=True)

    def execute(_request, sink):
        sink.send({"status": "started"})
        sink.send({"status": "ok", "exit_code": None})

    job = marker_job(tmp_path / "unused-marker")
    run = direct.JobRun(job, jobs=door, execute=execute, request=object(),
                        wait=lambda seconds: False, clock=lambda: int(time.time()))
    assert run.run() == "released"
    view = _run(report_store.helper_inbox(dispatch_id=DISPATCH))
    assert view["final"]["status"] == "error" and view["final"]["exit_code"] is None

    commands = PcHelperCommandStore(SqliteD1(db), history=None, jobs=None, reports=report_store)
    _, outcome = completed_helper_job(OracleMeshExecutor(
        chat_origin="https://chat.invalid", channel_secret="fixture-channel-secret",
        queue_origin="https://queue.invalid", read_port=NoPcRead(),
        transport=RelayTransport(commands), helper_results=True,
        pending_dir=str(tmp_path / "no-exit-result")))
    assert (outcome.termination, outcome.exit_code) == ("no_exit_code", None)


def test_direct_and_mesh_candidates_do_not_start_the_same_real_child_twice(make_loop, tmp_path):
    async def scenario():
        aloop = asyncio.get_running_loop()
        loop = make_loop()
        private = await loop.enrolled()
        marker = tmp_path / "direct-mesh-marker.txt"
        job_text = marker_job(marker)["command_text"]
        key = DeviceKey(node=NODE, seed=private.private_bytes_raw())
        bridge = Bridge(loop, aloop)
        door = HelperDoorClient(key=key, post=bridge.door, clock=lambda: loop.now.timestamp(), spread=lambda: 0.0)
        jobs = direct.JobsDoor(door=door, key=key, take_post=bridge.door, report_post=bridge.front)
        stop = threading.Event()
        helper = direct.DirectHelper(door=door, jobs=jobs, secret=SECRET, limit=1,
                                     execute=direct._serve, job_wait=lambda seconds: stop.wait(0.05))
        thread = threading.Thread(target=helper.run, args=(stop,), daemon=True)
        thread.start()
        try:
            for _ in range(600):
                if loop.queue.state.pc_helper_job_store._asked:
                    break
                await asyncio.sleep(0.05)
            assert loop.queue.state.pc_helper_job_store._asked
            dispatch_id = await loop.stage(text=job_text)
            # The direct owner exists before either executor can win this dispatch.
            assert not await loop.authority.claim_oracle_mesh_dispatch(
                dispatch_id=dispatch_id, nonce_sha256=hashlib.sha256(b"ordinary-mesh-executor").hexdigest())
            for _ in range(600):
                if marker.exists() and marker.read_text(encoding="utf-8").split():
                    break
                await asyncio.sleep(0.05)
            assert marker.exists() and marker.read_text(encoding="utf-8").split() == ["run"]
            for _ in range(600):
                finished = loop.queue_db.execute(
                    "SELECT final_json FROM queue_helper_report_inbox WHERE dispatch_id=?",
                    (dispatch_id,)).fetchone()
                if finished and finished[0]:
                    break
                await asyncio.sleep(0.05)
            assert finished and finished[0]
            executor = loop.executor(aloop)
            report = await asyncio.to_thread(executor.run_once)
            assert report["ok"] is True, report
            assert loop.dispatch(dispatch_id)[:2] == ("done", "exited")
            assert marker.read_text(encoding="utf-8").split() == ["run"]
        finally:
            stop.set()
            await asyncio.to_thread(thread.join, 30)
            await loop.client.aclose()
        assert not thread.is_alive()

    _run(scenario())
