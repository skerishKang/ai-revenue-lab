"""#9124-11: helper output arrives in pieces, survives a break, and reads mid-run.

The sender is the real ``JobRun``; the door is a fake that hands each signed
body to the real inbox store, so order, duplicates and resume are judged by
the store's own answers. No server, PC or secret is reached.
"""
from __future__ import annotations

import asyncio
import base64
from contextlib import closing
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

import schema  # noqa: E402
from pc_helper_command_store import PcHelperCommandStore  # noqa: E402
from pc_helper_job_store import attempt_nonce, attempt_nonce_sha256  # noqa: E402
from pc_helper_report_store import PcHelperReportStore  # noqa: E402

from app.d1_sqlite import SqliteD1, connect  # noqa: E402
from app.oracle_mesh_helper_report import read_report  # noqa: E402
from claw_connect import helper_direct_jobs as helper  # noqa: E402

DISPATCH = "dsp_" + "1" * 32


def _run(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def _moment(seconds=0):
    return (datetime.now(timezone.utc).timestamp() + seconds)


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


class FakeDoor:
    """JobRun's door: each body lands in the real inbox, outcomes mapped like the wire."""

    def __init__(self, store):
        self.store = store
        self.drop_responses = 0
        self.fail_before = 0
        self.sent: list[tuple[int, str]] = []

    def report(self, dispatch_id, seq, body):
        self.sent.append((seq, body.decode("utf-8")))
        if self.fail_before > 0:
            self.fail_before -= 1
            return "unreachable", None, None
        report = read_report(body)
        answer = _run(self.store.accept_helper_report(
            dispatch_id=dispatch_id, seq=seq,
            body_sha256=hashlib.sha256(body).hexdigest(),
            kind=report["kind"], data=report.get("data"), final=report.get("final"),
            attempt=report.get("attempt")))
        if self.drop_responses > 0:
            self.drop_responses -= 1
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


@pytest.fixture
def store(tmp_path):
    with closing(connect(str(tmp_path / "queue.db"))) as db:
        schema.apply(db)
        now = _iso(time.time())
        db.execute(
            "INSERT INTO oracle_mesh_dispatch (dispatch_id, user_id, run_id, command_id, "
            "tool_request_ref, request_id, revision_ref, evidence_ref, request_fingerprint, "
            "account_ref, workspace_ref, device_id, binding_ref, node_ref, root_ref, "
            "path_relative, file_path, kind, command_text, state, expires_at, created_at, "
            "user_mode, nonce_sha256) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (DISPATCH, "usr_test", "run-1", "cmd-1", "tool-1", "req-1", "rev-1", "evid-1",
             "fp-1", "acct-1", "ws-1", "device-1", "bind-1", "node-1", "C:", "p.txt",
             "C:/p.txt", "command", "{}", "pending", _iso(time.time() + 3600), now, 1,
             "nonce-hash-1"))
        yield PcHelperReportStore(tmp_path / "inbox", db=SqliteD1(db), enabled=True), db


def make_job_run(door, execute, *, lease_seconds=3, attempt=1):
    stop = threading.Event()
    job = {"dispatch_id": DISPATCH, "attempt": attempt,
           "lease_until": int(time.time()) + lease_seconds,
           "expires_at": _iso(time.time() + 3600)}
    run = helper.JobRun(job, jobs=door, execute=execute, request=object(),
                        wait=lambda seconds: stop.wait(seconds),
                        clock=lambda: int(time.time()))
    return run, stop


def run_job(run, stop, *, timeout=30):
    outcome = {}

    def work():
        outcome["word"] = run.run()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, outcome


def frames(stdout=b"", stderr=b"", *, chunk=100_000):
    def execute(_request, sink):
        sink.send({"status": "started"})
        for start in range(0, len(stdout), chunk):
            sink.send({"status": "stdout",
                       "data_b64": base64.b64encode(stdout[start:start + chunk]).decode("ascii")})
        for start in range(0, len(stderr), chunk):
            sink.send({"status": "stderr",
                       "data_b64": base64.b64encode(stderr[start:start + chunk]).decode("ascii")})
        sink.send({"status": "ok", "exit_code": 0})

    return execute


def inbox_bytes(store: PcHelperReportStore, stream: str) -> bytes:
    return (store.directory / f"{DISPATCH}.{stream}").read_bytes()


def wait_until(predicate, what, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("never: " + what)


def test_long_output_in_pieces_is_stored_in_order(store):
    report_store, _db = store
    stdout = (b"stdout-line-0123456789\n" * 130_000)[: 3 * 1024 * 1024 + 123]
    stderr = (b"stderr-line-abcdefghij\n" * 40_000)[: 1024 * 1024 + 7]
    door = FakeDoor(report_store)
    run, stop = make_job_run(door, frames(stdout, stderr))
    thread, _outcome = run_job(run, stop)
    try:
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is not None,
                   "final in the inbox")
    finally:
        stop.set()
        run.stop.set()
        thread.join(timeout=10)
    assert inbox_bytes(report_store, "stdout") == stdout
    assert inbox_bytes(report_store, "stderr") == stderr
    view = _run(report_store.helper_inbox(dispatch_id=DISPATCH))
    assert view["final"].get("stdout_bytes", 0) == len(stdout)
    assert view["final"]["stderr_bytes"] == len(stderr)
    # Every piece the helper cut (256 KiB) went out exactly once, in order.
    seqs = [seq for seq, _body in door.sent]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)


def test_running_read_sees_committed_bytes_before_the_end(store):
    report_store, _db = store
    first = b"A" * 300_000
    release = threading.Event()

    def execute(_request, sink):
        sink.send({"status": "started"})
        sink.send({"status": "stdout", "data_b64": base64.b64encode(first).decode("ascii")})
        release.wait(timeout=20)
        sink.send({"status": "stdout", "data_b64": base64.b64encode(b"tail").decode("ascii")})
        sink.send({"status": "ok", "exit_code": 0})

    door = FakeDoor(report_store)
    run, stop = make_job_run(door, execute)
    thread, _outcome = run_job(run, stop)
    try:
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH)).get("stdout_bytes", 0) >= len(first),
                   "first piece committed")
        cursor = _run(report_store.read_helper_output(
            dispatch_id=DISPATCH, stream="stdout", offset=0))
        assert cursor == first
        view = _run(report_store.helper_inbox(dispatch_id=DISPATCH))
        assert view["final"] is None
        release.set()
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is not None,
                   "final after release")
        assert _run(report_store.read_helper_output(
            dispatch_id=DISPATCH, stream="stdout", offset=len(first))) == b"tail"
    finally:
        release.set()
        stop.set()
        run.stop.set()
        thread.join(timeout=10)


def test_duplicate_piece_after_a_lost_answer_is_written_once(store):
    report_store, _db = store
    stdout = b"B" * 600_000
    door = FakeDoor(report_store)
    door.drop_responses = 1
    run, stop = make_job_run(door, frames(stdout))
    thread, _outcome = run_job(run, stop)
    try:
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is not None,
                   "final in the inbox")
    finally:
        stop.set()
        run.stop.set()
        thread.join(timeout=10)
    assert inbox_bytes(report_store, "stdout") == stdout


def test_break_then_reconnect_resumes_the_same_pieces(store):
    report_store, _db = store
    stdout = b"C" * 700_000
    door = FakeDoor(report_store)
    door.fail_before = 4
    run, stop = make_job_run(door, frames(stdout))
    thread, _outcome = run_job(run, stop)
    try:
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is not None,
                   "final after the break")
    finally:
        stop.set()
        run.stop.set()
        thread.join(timeout=10)
    assert inbox_bytes(report_store, "stdout") == stdout


def test_helper_restart_mid_job_does_not_corrupt_the_stream(store):
    report_store, _db = store
    stdout = (b"D" * 100_000 + b"\n") * 1 + b"E" * 700_000
    # First helper life: delivers the first pieces, then goes away mid-job.
    gate = threading.Event()

    def first_execute(_request, sink):
        sink.send({"status": "started"})
        sink.send({"status": "stdout",
                   "data_b64": base64.b64encode(stdout[: 300_000]).decode("ascii")})
        gate.wait(timeout=20)

    door1 = FakeDoor(report_store)
    run1, stop1 = make_job_run(door1, first_execute)
    thread1, _o1 = run_job(run1, stop1)
    try:
        wait_until(lambda: _run(report_store.helper_inbox(dispatch_id=DISPATCH)).get("stdout_bytes", 0) >= 262_144,
                   "first life pieces committed")
    finally:
        gate.set()
        stop1.set()
        run1.stop.set()
        thread1.join(timeout=10)
    gate.clear()
    # Second helper life: a fresh run of the same job re-emits the whole output.
    door2 = FakeDoor(report_store)
    run2, stop2 = make_job_run(door2, frames(stdout), attempt=2)
    thread2, _o2 = run_job(run2, stop2)
    try:
        def restarted_final():
            final = _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"]
            return final is not None and final["stdout_bytes"] == len(stdout) and final["status"] == "ok"

        wait_until(restarted_final, "final after restart")
    finally:
        stop2.set()
        run2.stop.set()
        thread2.join(timeout=10)
    assert inbox_bytes(report_store, "stdout") == stdout


def set_current_attempt(db, attempt):
    """Make the jobs table the authority for this dispatch's current helper attempt."""
    moment = _iso(time.time())
    db.execute(
        "INSERT OR IGNORE INTO pc_device_links (link_id, user_id, mesh_node_id, label, state, "
        "roots_json, pairing_code_id, created_at, updated_at, revoked_at) "
        "VALUES (?,?,?,NULL,'active','[]',NULL,?,?,NULL)",
        ("pclink_" + "2" * 32, "usr_test", "node-fixture-1", moment, moment))
    found = db.execute("SELECT 1 FROM queue_helper_jobs WHERE dispatch_id=?", (DISPATCH,)).fetchone()
    if found:
        db.execute("UPDATE queue_helper_jobs SET attempt=? WHERE dispatch_id=?", (attempt, DISPATCH))
        return
    db.execute(
        "INSERT INTO queue_helper_jobs (dispatch_id, link_id, mesh_node_id, state, attempt, "
        "nonce_sha256, lease_until, assigned_at, taken_at) VALUES (?,?,?,'leased',?,?,?,?,?)",
        (DISPATCH, "pclink_" + "2" * 32, "node-fixture-1", attempt, "a" * 64,
         _iso(time.time() + 3600), moment, moment))


def send_report(store, seq, *, attempt=2, kind="stdout", data=None, final=None):
    body = {"kind": kind}
    if attempt is not None:
        body["attempt"] = attempt
    if data is not None:
        body["data"] = base64.b64encode(data).decode("ascii")
    if final is not None:
        body.update(final)
    raw = json.dumps(body, separators=(",", ":")).encode("utf-8")
    return _run(store.accept_helper_report(
        dispatch_id=DISPATCH, seq=seq, body_sha256=hashlib.sha256(raw).hexdigest(),
        attempt=attempt, kind=kind, data=body.get("data"), final=final))


def final_fields(stdout):
    return {"status": "ok", "exit_code": 0,
            "stdout_bytes": len(stdout), "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_bytes": 0, "stderr_sha256": hashlib.sha256(b"").hexdigest()}


def inbox_row(db):
    return db.execute("SELECT * FROM queue_helper_report_inbox WHERE dispatch_id=?",
                      (DISPATCH,)).fetchone()


def test_a_late_resend_from_the_old_attempt_cannot_erase_the_current_attempt(store):
    report_store, db = store
    set_current_attempt(db, 2)
    assert send_report(report_store, 1, kind="started")["outcome"] == "accepted"
    assert send_report(report_store, 2, data=b"new-head")["outcome"] == "accepted"
    assert send_report(report_store, 3, data=b"-tail")["outcome"] == "accepted"
    assert send_report(report_store, 4, kind="stderr", data=b"new-error")["outcome"] == "accepted"
    before = inbox_row(db)
    saved = {stream: inbox_bytes(report_store, stream) for stream in ("stdout", "stderr")}
    assert before[1] == 5                         # next_seq
    assert saved == {"stdout": b"new-head-tail", "stderr": b"new-error"}

    # Both the first sequence and a later sequence can arrive again after the retry.
    for seq, kind, data in ((1, "started", None), (2, "stdout", b"old-attempt")):
        answer = send_report(report_store, seq, attempt=1, kind=kind, data=data)
        assert answer["outcome"] == "stale_attempt"
        assert inbox_row(db) == before
        assert {stream: inbox_bytes(report_store, stream)
                for stream in ("stdout", "stderr")} == saved

    # An attempt the jobs table has not reached is refused for the same reason: its
    # bytes belong neither to the current attempt nor to a safe resend of an older one.
    answer = send_report(report_store, 5, attempt=3, kind="running")
    assert answer["outcome"] == "stale_attempt"
    assert inbox_row(db) == before
    assert {stream: inbox_bytes(report_store, stream)
            for stream in ("stdout", "stderr")} == saved


def record_result(db, nonce_sha256):
    db.execute(
        "INSERT INTO oracle_mesh_result_attempts (dispatch_id, nonce_sha256, receipt_kind, "
        "user_id, run_id, command_id, revision_ref, account_ref, workspace_ref, device_id, "
        "node_ref, root_ref, kind, finished_at) SELECT dispatch_id, ?, 'result', user_id, "
        "run_id, command_id, revision_ref, account_ref, workspace_ref, device_id, node_ref, "
        "root_ref, kind, ? FROM oracle_mesh_dispatch WHERE dispatch_id=?",
        (nonce_sha256, _iso(time.time()), DISPATCH))


def bind_attempt_nonces(db):
    """Give the jobs row and its dispatch the canonical nonce of their current attempt."""
    link = "pclink_" + "2" * 32
    previous = attempt_nonce_sha256(DISPATCH, 1, link)
    current = attempt_nonce_sha256(DISPATCH, 2, link)
    for table in ("queue_helper_jobs", "oracle_mesh_dispatch"):
        db.execute("UPDATE %s SET nonce_sha256=? WHERE dispatch_id=?" % table, (current, DISPATCH))
    return previous, current


def test_previous_attempt_result_does_not_release_current_attempt_output(store):
    report_store, db = store
    set_current_attempt(db, 2)
    previous, _current = bind_attempt_nonces(db)
    record_result(db, previous)

    answer = send_report(report_store, 1, data=b"current")
    assert answer["outcome"] == "accepted"
    assert inbox_bytes(report_store, "stdout") == b"current"
    view = _run(report_store.helper_inbox(dispatch_id=DISPATCH))
    assert (view["attempt"], view["next_seq"], view["final"]) == (2, 2, None)


def test_previous_attempt_result_does_not_hold_back_current_attempt_final(store):
    report_store, db = store
    set_current_attempt(db, 2)
    previous, current = bind_attempt_nonces(db)
    assert send_report(report_store, 1, data=b"new")["outcome"] == "accepted"
    assert send_report(report_store, 2, kind="final",
                       final=final_fields(b"new"))["outcome"] == "accepted"
    record_result(db, previous)

    commands = PcHelperCommandStore(SqliteD1(db), history=None, jobs=None, reports=report_store)
    final = _run(commands.next_final())
    assert final is not None
    assert final["dispatch_id"] == DISPATCH
    assert final["nonce"] == attempt_nonce(DISPATCH, 2, "pclink_" + "2" * 32)
    assert final["status"] == "ok"
    assert send_report(report_store, 2, kind="final",
                       final=final_fields(b"new"))["outcome"] == "duplicate"


def test_a_late_final_from_the_old_attempt_leaves_the_current_final_empty(store):
    report_store, db = store
    set_current_attempt(db, 2)
    assert send_report(report_store, 1, data=b"new")["outcome"] == "accepted"
    before = inbox_row(db)
    assert _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is None

    answer = send_report(report_store, 2, attempt=1, kind="final",
                         final=final_fields(b"old"))
    assert answer["outcome"] == "stale_attempt"
    assert inbox_row(db) == before
    assert inbox_bytes(report_store, "stdout") == b"new"
    assert _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"] is None

    # The current attempt can still finish from the bytes the late final did not touch.
    assert send_report(report_store, 2, kind="final",
                       final=final_fields(b"new"))["outcome"] == "accepted"
    assert _run(report_store.helper_inbox(dispatch_id=DISPATCH))["final"]["status"] == "ok"


def test_a_report_without_an_attempt_follows_the_jobs_tables_current_attempt(store):
    report_store, db = store
    set_current_attempt(db, 1)
    assert send_report(report_store, 1, attempt=None, kind="started")["outcome"] == "accepted"
    assert _run(report_store.helper_inbox(dispatch_id=DISPATCH))["attempt"] == 1

    set_current_attempt(db, 2)
    assert send_report(report_store, 1, attempt=None, kind="started")["outcome"] == "accepted"
    view = _run(report_store.helper_inbox(dispatch_id=DISPATCH))
    assert (view["attempt"], view["next_seq"]) == (2, 2)
    assert send_report(report_store, 2, attempt=None, data=b"legacy")["outcome"] == "accepted"
    assert inbox_bytes(report_store, "stdout") == b"legacy"
