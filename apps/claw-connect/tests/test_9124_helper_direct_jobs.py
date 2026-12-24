"""#9124 step six - helper 0.4 takes its own jobs, runs them itself and reports them (helper side).

The door, the jobs door and the report inbox are stand-ins here that record what the helper sent
and answer what a test needs; the whole round against the real queue, Chat routes and executor is
apps/padiem-mesh-queue/tests/test_9124_helper_direct_e2e.py. On Windows a job also runs for real
through the helper's own runner. Korean account and folder names are used where paths appear.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from claw_connect import helper_direct_jobs as direct
from claw_connect import helper_direct_settings as settings
from claw_connect import user_helper_service as service
from claw_connect.helper_device_key import DeviceKey
from claw_connect.helper_direct_jobs import DirectHelper, JobRun, JobsDoor
from claw_connect.helper_direct_settings import DirectSettingsRefused
from claw_connect.helper_door_client import DoorAnswer, HelperDoorClient
from claw_connect.user_helper_provisioning import ADMINISTRATORS_SID, SYSTEM_SID
from claw_connect.user_session_helper import verify_nonce

NOW = 1_765_000_000
NODE = "node//fixtureNodeAbcdef$@123456"
SEED = bytes(range(3, 35))
SECRET = b"f" * 64
USER_SID = "S-1-5-21-1111111111-2222222222-3333333333-1001"
KOREAN_PROFILE = ("Users", "홍길동", "AppData")
OUTPUT = "홍길동 계정의 한글 폴더\r\n".encode("utf-8")
DISPATCH = "dsp_" + "c" * 32


def _key():
    return DeviceKey(node=NODE, seed=SEED)


def _answer(status, body=None, **headers):
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
    return DoorAnswer(status, {name.replace("_", "-"): value for name, value in headers.items()}, raw)


def _job(dispatch_id=DISPATCH, *, command="Write-Output '한글'", shell="powershell", lease=60,
         expires="2099-01-01T00:00:00Z", read_only=False, kind="command"):
    material = {"shell": shell, "command": command, "cwd": None, "timeout_seconds": 0, "distro": None}
    return {"dispatch_id": dispatch_id, "attempt": 1, "lease_until": NOW + lease, "kind": kind,
            "command_text": json.dumps(material), "operation": None, "read_only": read_only,
            "expires_at": expires}


class Door:
    """Records each request; answers from a script, then with a fallback."""

    def __init__(self, *answers, fallback=None):
        self.answers, self.fallback = list(answers), fallback
        self.seen: list[tuple[str, dict, bytes]] = []
        self.lock = threading.Lock()

    def __call__(self, path, headers, body):
        with self.lock:
            self.seen.append((path, dict(headers), body))
            answer = self.answers.pop(0) if self.answers else self.fallback(path, headers, body)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _jobs(take=None, report=None):
    key = _key()
    door = HelperDoorClient(key=key, post=lambda *a: _answer(200, {"ok": True, "connected": True,
                                                                    "pc": "123456", "server_time": NOW}),
                            clock=lambda: NOW, spread=lambda: 0.0)
    return JobsDoor(door=door, key=key, take_post=take or Door(), report_post=report or Door())


def _reports(door):
    return [(int(headers["X-Padiem-Report-Seq"]), json.loads(body)) for _, headers, body in door.seen]


def _frames(*frames):
    def execute(request, sink):
        for frame in frames:
            sink.send(frame)
    return execute


def _ok_frames(stdout=OUTPUT, stderr=b"", exit_code=0):
    frames = [{"status": "started"}]
    if stdout:
        frames.append({"status": "stdout", "data_b64": base64.b64encode(stdout).decode("ascii")})
    if stderr:
        frames.append({"status": "stderr", "data_b64": base64.b64encode(stderr).decode("ascii")})
    frames.append({"status": "ok", "exit_code": exit_code})
    return frames


def _released_after(final_kind="final"):
    """Accept every report; let the job go on the first resend of its final."""
    finals = []

    def answer(path, headers, body):
        if json.loads(body)["kind"] == final_kind:
            finals.append(1)
            if len(finals) > 1:
                return _answer(200, {"ok": True, "released": True})
        return _answer(200, {"ok": True, "received": "accepted", "next_seq": int(headers["X-Padiem-Report-Seq"]) + 1,
                             "released": False})
    return answer


def _run(job, execute, report, *, wait=lambda seconds: False, secret=SECRET):
    jobs = _jobs(report=report)
    run = JobRun(job, jobs=jobs, execute=execute, request=direct.build_request(job, secret),
                 wait=wait, clock=lambda: NOW)
    return run, run.run()


# -- the settings file is the switch ------------------------------------------------------
def test_without_the_settings_file_the_direct_path_imports_and_starts_nothing(tmp_path):
    secret = tmp_path.joinpath(*KOREAN_PROFILE, "비밀", "helper.secret")
    secret.parent.mkdir(parents=True)
    secret.write_bytes(SECRET)
    code = ("import sys; from claw_connect.helper_direct_settings import start_direct_path; "
            f"print(start_direct_path(secret_file={str(secret)!r}, secret=b'x')); "
            "print(sorted(m for m in sys.modules if m.startswith('claw_connect.helper_d')))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                          cwd=str(Path(service.__file__).resolve().parents[1]), encoding="utf-8")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["None", "['claw_connect.helper_direct_settings']"]


class FakeSecurity:
    def __init__(self, owner=SYSTEM_SID, entries=None, link=False):
        self.owner, self.link = owner, link
        self.entries = entries if entries is not None else (
            f"(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x120089;;;{USER_SID})")

    def is_link(self, path):
        return self.link

    def owner_sid(self, path):
        return self.owner

    def describe(self, path):
        return f"O:{self.owner}D:PAI{self.entries}"


def _settings_file(tmp_path, record=None):
    folder = tmp_path.joinpath("ProgramData", "파디엠 도우미")
    folder.mkdir(parents=True, exist_ok=True)
    record = record if record is not None else {
        "version": 1, "door_origin": "https://door.invalid", "report_origin": "https://chat.invalid"}
    (folder / settings.SETTINGS_NAME).write_bytes(json.dumps(record).encode("utf-8"))
    return folder


def test_an_administrators_settings_file_turns_the_path_on(tmp_path):
    folder = _settings_file(tmp_path)
    for owner in (SYSTEM_SID, ADMINISTRATORS_SID):
        found = settings.read_direct_settings(folder, security=FakeSecurity(owner=owner))
        assert (found.door_host, found.report_host) == ("door.invalid", "chat.invalid")
    assert settings.read_direct_settings(tmp_path / "없는 폴더", security=FakeSecurity()) is None


@pytest.mark.parametrize("security", [
    FakeSecurity(owner=USER_SID),                                              # the user wrote it
    FakeSecurity(entries=f"(A;;FA;;;SY)(A;;FA;;;{USER_SID})"),                 # the user may change it
    FakeSecurity(entries="(A;;FA;;;SY)(A;;0x120116;;;WD)"),                    # everyone may write
    FakeSecurity(entries="(A;;FA;;;SY)(D;;FA;;;WD)"),                          # anything unexpected
    FakeSecurity(link=True),
])
def test_a_settings_file_anyone_but_administrators_could_change_is_refused(tmp_path, security):
    with pytest.raises(DirectSettingsRefused) as refused:
        settings.read_direct_settings(_settings_file(tmp_path), security=security)
    assert refused.value.code == "direct_settings_untrusted"


@pytest.mark.parametrize("record, code", [
    ({"version": 2, "door_origin": "https://door.invalid", "report_origin": "https://chat.invalid"},
     "direct_settings_unreadable"),
    ({"version": 1, "door_origin": "https://door.invalid"}, "direct_settings_unreadable"),
    ({"version": 1, "door_origin": "http://door.invalid", "report_origin": "https://chat.invalid"},
     "direct_settings_origin_invalid"),
    ({"version": 1, "door_origin": "https://door.invalid/x", "report_origin": "https://chat.invalid"},
     "direct_settings_origin_invalid"),
])
def test_a_settings_file_that_does_not_hold_together_is_refused(tmp_path, record, code):
    with pytest.raises(DirectSettingsRefused) as refused:
        settings.read_direct_settings(_settings_file(tmp_path, record), security=FakeSecurity())
    assert refused.value.code == code


def test_with_the_settings_file_the_helper_starts_the_direct_path_beside_the_pipe(monkeypatch, tmp_path, capsys):
    folder = _settings_file(tmp_path)
    secret = folder / "helper.secret"
    secret.write_bytes(SECRET)
    calls = []

    class Running:
        def stop(self):
            calls.append("stop")

    def start(**kwargs):
        calls.append(kwargs)
        return Running()

    monkeypatch.setattr(direct, "start_direct_helper", start)
    monkeypatch.setattr(service, "serve_pipe", lambda **kwargs: service.ServeStats())
    assert service.main(["--device-id", "fixture-device", "--secret-file", str(secret)]) == 0
    assert capsys.readouterr().out == "served=0 refused=0\n"
    assert calls[0].pop("sessions").has_live_sessions() is False      # the pipe's own store
    assert calls == [{"secret_file": str(secret), "secret": SECRET}, "stop"]


# -- the two signed requests ------------------------------------------------------------------
def test_a_take_is_signed_under_the_jobs_context_and_reads_its_answers():
    take = Door(_answer(200, {"ok": True, "job": None, "server_time": NOW + 5}),
                _answer(200, {"ok": True, "job": _job(), "server_time": NOW}),
                _answer(404, {"ok": False}), _answer(429, retry_after="7"), _answer(503), OSError("x"),
                _answer(200, {"ok": True, "job": {"dispatch_id": DISPATCH}, "server_time": NOW}))
    jobs = _jobs(take=take)
    assert jobs.take() == ("empty", None, None)
    assert jobs.door.now() == NOW + 5                      # the door's time, learned from the answer
    assert jobs.take() == ("job", _job(), None)
    assert [jobs.take()[0] for _ in range(5)] == ["refused", "throttled", "unreachable", "unreachable", "refused"]
    path, headers, body = take.seen[1]
    assert path == "/api/pc/helper/jobs/take" and json.loads(body) == {"node": NODE}
    signed = "\n".join(("padiem-pc-device-jobs:v1", "POST", path, headers["X-Padiem-Device-Time"],
                        headers["X-Padiem-Device-Nonce"], hashlib.sha256(body).hexdigest())).encode()
    public = Ed25519PublicKey.from_public_bytes(bytes.fromhex(_key().public_hex))
    public.verify(bytes.fromhex(headers["X-Padiem-Device-Proof"]), signed)
    with pytest.raises(InvalidSignature):
        public.verify(bytes.fromhex(headers["X-Padiem-Device-Proof"]), signed.replace(b"jobs", b"connect"))
    assert len({headers["X-Padiem-Device-Nonce"] for _, headers, _ in take.seen}) == len(take.seen)


def test_a_report_is_signed_under_the_inbox_context_and_reads_its_answers():
    report = Door(_answer(200, {"ok": True, "received": "accepted", "next_seq": 2, "released": False}),
                  _answer(200, {"ok": True, "released": True}),
                  _answer(409, {"ok": False, "error": {"code": "helper_report_out_of_order"}, "next_seq": 1}),
                  _answer(409, {"ok": False, "error": {"code": "helper_report_conflict"}, "next_seq": 3}),
                  _answer(409, {"ok": False, "error": {"code": "helper_report_stale_attempt"},
                                "next_seq": 4}),
                  _answer(404, {"ok": False, "error": {"code": "not_found"}}),
                  _answer(429, retry_after="9"), OSError("x"))
    jobs = _jobs(report=report)
    body = b'{"kind":"started"}'
    outcomes = [jobs.report(DISPATCH, 1, body) for _ in range(8)]
    assert outcomes == [("accepted", 2, None), ("released", None, None), ("out_of_order", 1, None),
                        ("stop", None, None), ("stale_attempt", 4, None),
                        ("stop", None, None), ("throttled", None, 9),
                        ("unreachable", None, None)]
    path, headers, sent = report.seen[0]
    assert path == "/api/claw/connector/mesh-reads/helper-report" and sent == body
    assert (headers["X-Padiem-Report-Dispatch"], headers["X-Padiem-Report-Seq"]) == (DISPATCH, "1")
    signed = "\n".join(("padiem-pc-device-report:v1", "POST", path, DISPATCH, "1",
                        headers["X-Padiem-Device-Time"], headers["X-Padiem-Device-Nonce"],
                        hashlib.sha256(body).hexdigest())).encode()
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(_key().public_hex)).verify(
        bytes.fromhex(headers["X-Padiem-Report-Proof"]), signed)


def test_a_job_becomes_the_helpers_own_signed_request_and_nothing_else_does():
    request = direct.build_request(_job(), SECRET)
    assert request.request_id == "req_" + "c" * 32 and request.shell == "powershell"
    assert verify_nonce(SECRET, request)
    for job in (_job(read_only=True), _job(kind="read"), _job(shell="whoami", command="whoami"),
                {**_job(), "command_text": "Write-Output plain"}, _job(dispatch_id="dsp_bad")):
        assert direct.build_request(job, SECRET) is None


# -- one job, reported in order --------------------------------------------------------------
def test_a_job_is_reported_in_order_in_pieces_and_its_final_is_let_go():
    stdout = OUTPUT * ((direct.REPORT_PIECE_BYTES * 5 // 2) // len(OUTPUT) + 1)
    report = Door(fallback=_released_after())
    run, word = _run(_job(), _frames(*_ok_frames(stdout=stdout, stderr=b"warn")), report)
    assert word == "released"
    reports = _reports(report)
    kinds = [body["kind"] for _, body in reports]
    assert kinds == ["started", "stdout", "stdout", "stdout", "stderr", "final", "final"]
    assert [seq for seq, _ in reports] == [1, 2, 3, 4, 5, 6, 6]
    pieces = [base64.b64decode(body["data"]) for _, body in reports if body["kind"] == "stdout"]
    assert max(len(piece) for piece in pieces) == direct.REPORT_PIECE_BYTES and b"".join(pieces) == stdout
    final = reports[-1][1]
    assert final == {"kind": "final", "status": "ok", "exit_code": 0, "attempt": 1,
                     "stdout_bytes": len(stdout), "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                     "stderr_bytes": 4, "stderr_sha256": hashlib.sha256(b"warn").hexdigest()}
    assert run.every == 20


def test_a_report_that_did_not_get_through_is_sent_again_same_body_new_nonce():
    waits = []
    report = Door(OSError("reset"), _answer(429, retry_after="45"), fallback=_released_after())
    _, word = _run(_job(), _frames(*_ok_frames()), report, wait=lambda seconds: waits.append(seconds) or False)
    assert word == "released"
    first = report.seen[:3]
    assert {body for _, _, body in first} == {first[0][2]}
    assert len({headers["X-Padiem-Device-Nonce"] for _, headers, _ in first}) == 3
    assert waits[:2] == [20, 45]


def test_an_inbox_that_lost_a_piece_gets_it_again_from_where_it_asks():
    sent = []

    def answer(path, headers, body):
        seq = int(headers["X-Padiem-Report-Seq"])
        sent.append(seq)
        if seq == 3 and sent.count(3) == 1:
            return _answer(409, {"ok": False, "error": {"code": "helper_report_out_of_order"}, "next_seq": 2})
        return _released_after()(path, headers, body) if json.loads(body)["kind"] != "final" else (
            _answer(200, {"ok": True, "released": True}))
    _, word = _run(_job(), _frames(*_ok_frames(stderr=b"e")), Door(fallback=answer))
    assert word == "released"
    assert sent[:5] == [1, 2, 3, 2, 3]


def test_a_refused_report_ends_the_job_and_its_child():
    stopped = threading.Event()

    def execute(request, sink):
        sink.send({"status": "started"})
        sink.stop.wait(10)
        stopped.set()

    run, word = _run(_job(), execute, Door(_answer(404, {"ok": False, "error": {"code": "not_found"}})))
    assert word == "refused" and stopped.is_set()


def test_a_stale_attempt_answer_ends_this_runs_reporting_without_a_retry():
    report = Door(_answer(409, {"ok": False, "error": {"code": "helper_report_stale_attempt"},
                                "next_seq": 2}))
    _, word = _run(_job(), _frames(*_ok_frames()), report)
    assert word == "stale_attempt"
    assert [json.loads(body)["kind"] for _, _, body in report.seen] == ["started"]


def test_a_quiet_job_says_it_is_still_running_once_a_third_of_its_lease():
    release = threading.Event()

    def execute(request, sink):
        sink.send({"status": "started"})
        release.wait(10)
        sink.send({"status": "ok", "exit_code": 0})

    accept = _released_after()

    def answer(path, headers, body):
        if json.loads(body)["kind"] == "running":
            release.set()
        return accept(path, headers, body)

    job = _job(lease=0)                      # an every of a third of the first wait
    report = Door(fallback=answer)
    jobs = _jobs(report=report)
    run = JobRun(job, jobs=jobs, execute=execute, request=direct.build_request(job, SECRET),
                 wait=lambda seconds: False, clock=lambda: NOW)
    run.every = 0.05
    assert run.run() == "released"
    assert [body["kind"] for _, body in _reports(report)][:3] == ["started", "running", "final"]


def test_an_error_frame_becomes_a_stderr_reason_and_an_error_final():
    frames = [{"status": "started"},
              {"status": "error", "exit_code": None,
               "stderr_b64": base64.b64encode("한글 사유".encode()).decode("ascii")}]
    report = Door(fallback=_released_after())
    _, word = _run(_job(), _frames(*frames), report)
    kinds = [(body["kind"], body.get("status")) for _, body in _reports(report)]
    assert word == "released" and kinds[:3] == [("started", None), ("stderr", None), ("final", "error")]


def test_a_final_nobody_lets_go_is_given_up_once_the_job_expires():
    clock = {"now": NOW}
    report = Door(fallback=lambda *a: _answer(200, {"ok": True, "received": "duplicate", "next_seq": 9,
                                                    "released": False}))
    jobs = _jobs(report=report)
    job = _job(expires="2025-12-06T05:46:41Z")      # NOW + 1 s
    run = JobRun(job, jobs=jobs, execute=_frames(*_ok_frames()), request=direct.build_request(job, SECRET),
                 wait=lambda seconds: clock.__setitem__("now", clock["now"] + 5) or False,
                 clock=lambda: clock["now"])
    assert run.run() == "expired"


# -- several jobs at once ----------------------------------------------------------------------
def test_several_jobs_run_side_by_side_up_to_the_limit_and_the_status_file_says_so(tmp_path):
    limit, total = 3, 5
    gate = threading.Barrier(limit, timeout=10)
    peak = {"now": 0, "max": 0}
    lock = threading.Lock()

    def execute(request, sink):
        sink.send({"status": "started"})
        with lock:
            peak["now"] += 1
            peak["max"] = max(peak["max"], peak["now"])
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        with lock:
            peak["now"] -= 1
        sink.send({"status": "ok", "exit_code": 0})

    queue_jobs = [_job("dsp_" + format(index, "032x")) for index in range(total)]

    def take_answer(path, headers, body):
        job = queue_jobs.pop(0) if queue_jobs else None
        return _answer(200, {"ok": True, "job": job, "server_time": NOW})

    stop = threading.Event()
    jobs = _jobs(take=Door(fallback=take_answer),
                 report=Door(fallback=lambda path, headers, body: _answer(200, {"ok": True, "released": True})))
    status = tmp_path.joinpath(*KOREAN_PROFILE, "Local", "Padiem", direct.STATUS_NAME)
    helper = DirectHelper(door=jobs.door, jobs=jobs, secret=SECRET, limit=limit, execute=execute,
                          status_path=status)
    asked = []

    def wait(seconds):
        asked.append(seconds)
        if not queue_jobs and helper.running() == 0:
            stop.set()
        return stop.wait(0.01)

    thread = threading.Thread(target=helper.run, args=(stop,), kwargs={"wait": wait})
    thread.start()
    thread.join(30)
    assert not thread.is_alive()
    assert peak["max"] == limit
    assert (helper.taken, helper.finished) == (total, total)
    # The last job's worker writes the file just after it gives its place back: read it once
    # those workers are gone, not while they write.
    for _ in range(200):
        if not [t for t in threading.enumerate() if t.name == "padiem-helper-job-report"]:
            break
        threading.Event().wait(0.05)
    recorded = json.loads(status.read_text(encoding="utf-8"))
    assert (recorded["limit"], recorded["running"], recorded["taken"], recorded["finished"]) == (limit, 0, total, total)


def test_a_helper_the_door_refuses_never_asks_for_jobs():
    refused = HelperDoorClient(key=_key(), post=lambda *a: _answer(404), clock=lambda: NOW, spread=lambda: 0.0)
    take = Door(fallback=lambda *a: pytest.fail("asked for a job while refused"))
    jobs = JobsDoor(door=refused, key=_key(), take_post=take, report_post=Door())
    helper = DirectHelper(door=refused, jobs=jobs, secret=SECRET, limit=2, execute=_frames())
    rounds = iter([False, False, True])
    helper.run(threading.Event(), wait=lambda seconds: next(rounds))
    assert take.seen == []


def test_the_limit_is_this_pcs_processors_never_more_than_the_helpers_workers():
    assert direct.processor_limit() == min(os.cpu_count() or 1, service.MAX_CONNECTION_THREADS)
    assert direct.IDLE_TAKE * 2 <= 60


# -- a real job on Windows -----------------------------------------------------------------------
@pytest.mark.skipif(sys.platform != "win32", reason="the helper's runner starts Windows shells")
def test_on_windows_a_job_runs_through_the_helpers_own_runner_and_its_bytes_add_up():
    job = _job(shell="cmd", command="echo hangul-한글 & exit /b 3")
    report = Door(fallback=_released_after())
    _, word = _run(job, direct._serve, report)
    assert word == "released"
    reports = [body for _, body in _reports(report)]
    stdout = b"".join(base64.b64decode(body["data"]) for body in reports if body["kind"] == "stdout")
    final = reports[-1]
    assert (final["status"], final["exit_code"]) == ("ok", 3)
    assert final["stdout_bytes"] == len(stdout) and final["stdout_sha256"] == hashlib.sha256(stdout).hexdigest()
    assert b"hangul-" in stdout


@pytest.mark.skipif(sys.platform != "win32", reason="real ACLs exist on Windows only")
def test_on_windows_a_settings_file_the_user_wrote_is_refused(tmp_path):
    folder = _settings_file(tmp_path)
    with pytest.raises(DirectSettingsRefused) as refused:
        settings.read_direct_settings(folder)
    assert refused.value.code == "direct_settings_untrusted"
