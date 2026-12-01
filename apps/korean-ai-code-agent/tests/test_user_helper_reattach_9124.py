"""Exercise the executor's same-ID recovery and durable delivery receipt."""
import base64
import hashlib
import json
import queue
import threading
import time
from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from kagent import local_agent_meshcentral_detached
from kagent.local_agent_mesh_concurrency import console_line, detached_console_turn, install_thread_hooks
from kagent.local_agent_mesh_user_heartbeat import HELPER_HEARTBEAT
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_mesh_executor import (
    OracleMeshDispatch, OracleMeshExecutionOutcome, OracleMeshExecutor,
)
from kagent.local_agent_oracle_user_mode import UserModeRun, run_user_mode_command
from padiem_ai_core.pc_background import RemoteBackgroundJobs


DISPATCH = OracleMeshDispatch(
    dispatch_id="dsp_" + "1" * 32, nonce="nonce-for-original-claim", node_ref="node/test/pc",
    file_path="command", command_id="command", run_id="run",
    kind="command", user_mode=True, owner_ref="owner", command_text=json.dumps({
        "shell": "powershell", "command": "Write-Output 'recovered'", "timeout_seconds": 30,
    }),
)
REQUEST_ID = "req_" + "1" * 32
SCOPE = hashlib.sha256(DISPATCH.nonce.encode()).hexdigest()
RECEIPT = "a" * 32


def _observation(status, **fields):
    frame = {"request_id": REQUEST_ID, "status": status, **fields}
    return MeshCentralCommandOutcome("no_exit_code", None, json.dumps(frame).encode())


def _result():
    return _observation("ok", exit_code=23, stdout_b64="cmVjb3ZlcmVkCg==", stderr_b64="",
                        job_receipt=RECEIPT)


class Port:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []
        self.ended = []

    def run_command(self, **options):
        self.calls.append(options)
        return next(self.responses)

    def end_dispatch_job(self, *, dispatch_id, **_):
        self.ended.append(dispatch_id)
        return True


def _executor(port, tmp_path, *, result_status=200):
    executor = OracleMeshExecutor(
        chat_origin="https://chat.example.test", channel_secret="fixture-channel-secret",
        read_port=SimpleNamespace(read_bytes=lambda **_: b""), command_port=port,
        pending_dir=str(tmp_path),
    )
    executor._post = lambda *_: (result_status, {"ok": result_status == 200})
    executor._cancel_probe = lambda _: lambda: False
    return executor


def _run_bounded(function):
    outcome = queue.Queue()

    def invoke():
        try:
            outcome.put((True, function()))
        except BaseException as exc:
            outcome.put((False, exc))

    worker = threading.Thread(target=invoke, daemon=True)
    worker.start()
    worker.join(timeout=5)
    assert not worker.is_alive(), "helper exchange did not finish within the test deadline"
    succeeded, value = outcome.get_nowait()
    if not succeeded:
        raise value
    return value


def test_legacy_dispatch_without_nonce_keeps_transport_heartbeat():
    calls = []

    def run_command(**options):
        calls.append(options)
        return MeshCentralCommandOutcome("exited", 0, b"reply")

    executor = object.__new__(OracleMeshExecutor)
    executor._command_port = SimpleNamespace(run_command=run_command)
    executor._cancel_probe = lambda _dispatch: lambda: False
    executor._trace_command = lambda *_args, **_kwargs: None
    dispatch = SimpleNamespace(
        node_ref="fixture-node", dispatch_id=DISPATCH.dispatch_id,
        command_text=DISPATCH.command_text,
    )
    result = _run_bounded(lambda: run_user_mode_command(
        executor, dispatch, additional_cancel_probe=None,
        outcome_type=OracleMeshExecutionOutcome, channel_refused=RuntimeError,
    ))
    assert isinstance(result, UserModeRun)
    assert result.output == b"reply"
    assert len(calls) == 1
    script = calls[0]["command"]
    assert HELPER_HEARTBEAT.decode("ascii") in script
    assert "$jobAction=" not in script


def test_reattached_reply_filters_heartbeat_and_continues_original_output(tmp_path):
    token = "1" * 16
    prefix = HELPER_HEARTBEAT + b":" + token.encode("ascii") + b":1\r\n"
    lost = _observation("attachment_lost")
    lost = replace(lost, output=prefix + lost.output)
    recovered = _result()
    recovered = replace(recovered, output=prefix + recovered.output)
    port = Port(lost, recovered)
    out = _run_bounded(lambda: _executor(port, tmp_path, result_status=503).execute(DISPATCH))
    assert (out.termination, out.exit_code, out.body) == ("exited", 23, b"recovered\n")
    assert out.helper_receipt == (SCOPE, RECEIPT)
    assert HELPER_HEARTBEAT not in out.body
    start, attach = port.calls
    assert "$jobAction='start'" in start["command"]
    assert "$jobAction='attach'" in attach["command"]
    assert f"$scope='{SCOPE}'" in start["command"] and f"$scope='{SCOPE}'" in attach["command"]


@pytest.mark.parametrize("lost", [
    MeshCentralCommandOutcome("no_reply", None, b""),
    _observation("attachment_lost"),
])
def test_carrier_loss_recovers_one_request_and_only_acknowledges_after_post(tmp_path, lost):
    port = Port(lost, _result())
    executor = _executor(port, tmp_path, result_status=503)
    out = executor.execute(DISPATCH)
    assert (out.termination, out.exit_code, out.body) == ("exited", 23, b"recovered\n")
    assert out.helper_receipt == (SCOPE, RECEIPT)
    start, attach = port.calls
    assert "$jobAction='start'" in start["command"]
    assert "$jobAction='attach'" in attach["command"]
    assert f"$scope='{SCOPE}'" in start["command"] and f"$scope='{SCOPE}'" in attach["command"]
    material_line = next(line for line in start["command"].splitlines() if line.startswith("$reqB64="))
    assert material_line in attach["command"]
    assert start["dispatch_id"] == DISPATCH.dispatch_id
    assert attach["dispatch_id"] != DISPATCH.dispatch_id

    assert executor.submit(DISPATCH, out)["resend_pending"]
    assert len(port.calls) == 2
    # Start a fresh executor over the same pending files. It can resend the result
    # and acknowledge that receipt without ever touching the command's start.
    second_port = Port(_observation("acknowledged"))
    restarted = _executor(second_port, tmp_path)
    assert restarted.load_pending()
    assert restarted.resend_pending_result() == {"ok": True}
    ack, = second_port.calls
    assert "$jobAction='ack'" in ack["command"]
    assert f"$receipt='{RECEIPT}'" in ack["command"]
    assert material_line in ack["command"]


@pytest.mark.parametrize("reached_helper", [True, False])
def test_stop_waits_for_the_helpers_terminal_stop(tmp_path, reached_helper):
    killed_carrier = MeshCentralCommandOutcome("cancelled", None, b"")
    stopped = _observation("cancelled", exit_code=None, stdout_b64="", stderr_b64="", job_receipt=RECEIPT)
    port = Port(killed_carrier, stopped if reached_helper else killed_carrier)
    out = _executor(port, tmp_path).execute(DISPATCH)
    assert len(port.calls) == 2
    assert "$jobAction='stop'" in port.calls[-1]["command"]
    if reached_helper:
        assert out.termination == "cancelled"
        assert out.helper_receipt == (SCOPE, RECEIPT)
        assert port.ended == [DISPATCH.dispatch_id]
    else:
        assert json.loads(out.body)["error_code"] == "user_session_outcome_uncertain"
        assert out.helper_receipt is None


def test_uncertain_background_result_does_not_release_helpers_output(tmp_path):
    port = Port()
    executor = _executor(port, tmp_path)
    out = OracleMeshExecutionOutcome("no_reply", None, helper_receipt=(SCOPE, RECEIPT))
    assert executor.submit(DISPATCH, out) == {"ok": True}
    assert not port.calls


def test_detached_recovery_keeps_both_dispatch_and_attachment_carrier(tmp_path, monkeypatch):
    executor = _executor(Port(), tmp_path)
    dispatch = replace(DISPATCH, background=True, shell_detached=True)
    exchange_ids = []

    def detached(port, *, dispatch_id, nonce, command, keep_dispatch_ids, **_):
        exchange_ids.append(dispatch_id)
        assert nonce == dispatch.nonce
        assert {DISPATCH.dispatch_id, dispatch_id}.issubset(keep_dispatch_ids)
        if len(exchange_ids) == 1:
            assert "$jobAction='start'" in command
            return MeshCentralCommandOutcome("no_reply", None, b"")
        assert "$jobAction='attach'" in command
        # Other exchanges running against the PC must not sweep this carrier.
        assert dispatch_id in executor.active_dispatch_ids()
        return _result()

    monkeypatch.setattr(local_agent_meshcentral_detached, "run_detached_shell", detached)
    out = executor.execute(dispatch)
    assert out.exit_code == 23
    assert len(exchange_ids) == 2
    assert exchange_ids[0] == DISPATCH.dispatch_id != exchange_ids[1]
    assert exchange_ids[1] not in executor.active_dispatch_ids()


def test_background_result_reload_includes_original_helper_receipt(tmp_path):
    port = Port(_result())
    executor = _executor(port, tmp_path)

    def run(payload, *, cancel_probe):
        out = executor._execute_user_mode_command(OracleMeshDispatch(**payload),
                                                  additional_cancel_probe=cancel_probe)
        return {"termination": out.termination, "exit_code": out.exit_code,
                "body": out.body, "helper_receipt": out.helper_receipt}

    jobs = RemoteBackgroundJobs(tmp_path / "background-jobs", runner=run)
    payload = asdict(DISPATCH)
    payload["background"] = True
    jobs.start(payload, owner=DISPATCH.owner_ref)

    deadline = time.monotonic() + 5
    while jobs.status(DISPATCH.dispatch_id, owner=DISPATCH.owner_ref)["state"] == "running":
        assert time.monotonic() < deadline, "background result was not committed"
        time.sleep(0.02)
    (restored, out) = _executor(Port(), tmp_path)._completed_background()
    assert restored.dispatch_id == DISPATCH.dispatch_id
    assert out.helper_receipt == (SCOPE, RECEIPT)
    assert (out.termination, out.exit_code, out.body) == ("exited", 23, b"recovered\n")
    assert len(port.calls) == 1


@pytest.mark.parametrize("count", [4, 8])
@pytest.mark.parametrize("shell_detached", [False, True])
def test_helper_ack_and_short_user_jobs_share_one_console(tmp_path, monkeypatch, count, shell_detached):
    node_ref = f"{DISPATCH.node_ref}/{tmp_path.name}"
    busy = threading.Lock()
    ack_entered, release_ack, contenders_seen = (threading.Event() for _ in range(3))
    submitted, rejected, started, acknowledged = [], [], [], []
    results = queue.Queue()
    waiting = set()

    def track_wait(condition):
        original_wait = condition.wait

        def wait(*args, **kwargs):
            waiting.add(threading.current_thread())
            if len(waiting) == count - 1:
                contenders_seen.set()
            return original_wait(*args, **kwargs)

        monkeypatch.setattr(condition, "wait", wait)

    track_wait(console_line(node_ref)._line._cond)
    if shell_detached:
        track_wait(detached_console_turn(node_ref)._line._cond)

    def run_command(dispatch, *, command, **_):
        job_id = dispatch.dispatch_id
        if not busy.acquire(blocking=False):
            # A Mesh agent with an active child discards the next runcommand.
            rejected.append(job_id)
            contenders_seen.set()
            return MeshCentralCommandOutcome("no_reply", None, b"")
        try:
            request_id = f"req_{job_id[4:]}"
            if "$jobAction='ack'" in command:
                acknowledged.append(job_id)
                if len(acknowledged) == 1:
                    ack_entered.set()
                    assert release_ack.wait(10), "the earlier helper ACK never returned"
                return _observation("acknowledged", request_id=request_id)

            started.append(job_id)
            reply = _observation(
                "ok", request_id=request_id, exit_code=23, stdout_b64="cmVjb3ZlcmVkCg==",
                stderr_b64="", job_receipt=RECEIPT,
            )
            if not shell_detached:
                assert "$jobAction='start'" in command
                return reply
            assert "PADIEM_DETACHED:" in command
            tag = local_agent_meshcentral_detached.detached_envelope_tag(job_id, dispatch.nonce)
            transcript = b"PADIEM_B64=" + tag.encode("ascii") + b":" + base64.b64encode(reply.output)
            output = b"PADIEM_DETACHED:finished\r\n" + transcript + b"\r\n__PADIEM_EXIT__\r\n"
            return replace(reply, output=output)
        finally:
            busy.release()

    def run_job(dispatch, index):
        try:
            work_dir = tmp_path / str(index)
            work_dir.mkdir()
            port = SimpleNamespace(run_command=lambda **kwargs: run_command(dispatch, **kwargs))
            executor = _executor(port, work_dir)
            install_thread_hooks(executor)
            outcome = executor.execute(dispatch)
            assert (outcome.termination, outcome.exit_code, outcome.body) == ("exited", 23, b"recovered\n")
            scope = hashlib.sha256(dispatch.nonce.encode()).hexdigest()
            assert outcome.helper_receipt == (scope, RECEIPT)
            assert executor.submit(dispatch, outcome) == {"ok": True}
            submitted.append(dispatch.dispatch_id)
        except BaseException as exc:
            results.put(exc)

    dispatches = [
        replace(DISPATCH, dispatch_id=f"dsp_{index + 1:032x}", node_ref=node_ref,
                nonce=f"fixture-nonce-{index}", background=True, shell_detached=shell_detached)
        for index in range(count)
    ]
    threads = [
        threading.Thread(target=run_job, args=(dispatch, index), daemon=True)
        for index, dispatch in enumerate(dispatches)
    ]
    threads[0].start()
    try:
        assert ack_entered.wait(5), "the first result did not reach its helper ACK"
        for thread in threads[1:]:
            thread.start()
        assert contenders_seen.wait(5), "the next jobs did not reach their console admission"
    finally:
        release_ack.set()
        for thread in threads:
            if thread.ident is not None:
                thread.join(timeout=5)
                assert not thread.is_alive(), "a console exchange did not return"

    assert rejected == []
    if not results.empty():
        raise results.get_nowait()
    expected = sorted(dispatch.dispatch_id for dispatch in dispatches)
    assert sorted(started) == sorted(submitted) == sorted(acknowledged) == expected
