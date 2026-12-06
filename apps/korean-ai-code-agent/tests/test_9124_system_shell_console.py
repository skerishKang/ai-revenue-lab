"""Windows process evidence for the SYSTEM shell's existing console and receipt path."""

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import base64
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import time

import pytest

if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    sys.path[:0] = [str(root / "apps/korean-ai-code-agent/src"), str(root / "packages/padiem-ai-core"),
                    str(root / "packages/padiem-control-plane")]

from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_meshcentral_command_port import (
    MeshCentralCommandOutcome,
    _file_dispatch_console_script,
    _wrap,
    parse_transcript,
)
from kagent.local_agent_meshcentral_system_shell import SystemShellLease
from kagent.local_agent_oracle_mesh_executor import (
    CANCEL_PATH,
    LEASE_RENEW_PATH,
    POLL_PATH,
    OracleMeshChannelRefused,
    OracleMeshDispatch,
    OracleMeshExecutor,
)

POWERSHELL = shutil.which("powershell.exe")
windows = pytest.mark.skipif(not POWERSHELL, reason="Windows PowerShell is required")
EXCHANGE_SECONDS = detached.STATUS_EXCHANGE_TIMEOUT_SECONDS


def _wait_for(get, seconds):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        value = get()
        if value:
            return value
        time.sleep(0.05)
    pytest.fail("timed out waiting for the fixture PC")


def _literal(path):
    return "'" + str(path).replace("'", "''") + "'"


def _command(body):
    encoded = base64.b64encode(body.encode("utf-16-le")).decode("ascii")
    return "$env:PADIEM_MCP_COMMAND_B64='fixture';powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded


def _dispatch(command):
    return OracleMeshDispatch(
        dispatch_id="dsp_" + secrets.token_hex(16), nonce=secrets.token_hex(16),
        node_ref="node//fixture", device_id="node//fixture", file_path="C:/fixture",
        command_id="command-fixture", run_id="run-fixture", owner_ref="owner-fixture",
        kind="command", background=True, shell_detached=True, system_shell_detached=True,
        command_text=command,
    )


class _FixturePC:
    def __init__(self, root):
        self.root = root
        self.console = threading.Lock()
        self.exchanges = []
        self.cancelled = set()
        self.released = threading.Event()
        self.next_claim = None

    def transport(self, path, payload):
        if path == CANCEL_PATH:
            return 200, {"cancelled": payload["dispatch_id"] in self.cancelled}
        if path == POLL_PATH:
            wire, self.next_claim = self.next_claim, None
            return 200, {"ok": True, "dispatch": wire}
        assert path == LEASE_RENEW_PATH
        if payload.get("console_released") is True:
            self.released.set()
        expiry = datetime.now(timezone.utc) + timedelta(minutes=1)
        return 200, {"claimed_until": expiry.isoformat(), **(
            {"console_released": True} if payload.get("console_released") is True else {}
        )}

    def executor(self):
        pending = self.root / "executor"
        pending.mkdir(exist_ok=True)
        return OracleMeshExecutor(
            chat_origin="https://fixture.invalid", channel_secret="fixture-channel-proof",
            read_port=self, command_port=self, transport=self.transport, pending_dir=str(pending),
        )

    def read_bytes(self, *, node_ref, file_path, timeout_seconds, max_bytes=None):
        raise AssertionError("file downloads are outside this console fixture")

    def run_command(self, *, node_ref, command, timeout_seconds=None,
                    dispatch_id=None, deliver_as_file=False, **options):
        assert node_ref == "node//fixture"
        assert self.console.acquire(blocking=False), "two exchanges held the same PC console"
        started = time.monotonic()
        try:
            tag = dispatch_id + ":" + secrets.token_hex(16) if dispatch_id else None
            if deliver_as_file:
                script = _file_dispatch_console_script(command, dispatch_id, None, envelope_tag=tag)
            else:
                script = _wrap(command, dispatch_id, envelope_tag=tag)
            path = self.root / f"console-{len(self.exchanges)}.ps1"
            path.write_text(
                "if($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1){exit 91}\n"
                "[Console]::OutputEncoding=[Text.Encoding]::GetEncoding(949)\n" + script,
                encoding="utf-8-sig",
            )
            reply = subprocess.run(
                [POWERSHELL, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
                timeout=EXCHANGE_SECONDS if timeout_seconds is None else timeout_seconds,
            )
            termination, code, output = parse_transcript(reply.stdout, tag)
            return MeshCentralCommandOutcome(termination, code, output)
        finally:
            self.exchanges.append((deliver_as_file, time.monotonic() - started))
            self.console.release()

    def direct_launch(self, dispatch, lease):
        launch = detached.detached_launch_script(
            dispatch.command_text, dispatch.dispatch_id,
            envelope_tag=detached.detached_envelope_tag(dispatch.dispatch_id, dispatch.nonce),
            system_lease=lease,
        )
        return self.run_command(
            node_ref=dispatch.node_ref, command=launch, deliver_as_file=True, timeout_seconds=EXCHANGE_SECONDS,
            dispatch_id="dsp_" + secrets.token_hex(16),
        )

    def status(self, dispatch, lease, *, stop=False):
        reply = self.run_command(node_ref=dispatch.node_ref, command=detached.detached_status_script(
            dispatch.dispatch_id, stop=stop, system_lease=lease,
        ))
        return detached._observed(reply)[0]


@pytest.fixture
def pc(tmp_path, monkeypatch):
    profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    monkeypatch.setattr(detached, "_FILES", detached._FILES.replace(profile, _literal(tmp_path)))
    return _FixturePC(tmp_path)


def test_system_detach_requires_an_explicit_scoped_poll_projection(pc):
    job = _dispatch(_command("exit 0"))
    executor = pc.executor()
    legacy = {**asdict(job), "system_shell_detached": False}
    pc.next_claim = legacy
    assert executor.poll_once().shell_detached is False

    protected = {**legacy, "shell_detached": False, "system_shell_detached": True}
    pc.next_claim = protected
    assert executor.poll_once() == job
    for invalid in ({"system_shell_detached": None}, {"device_id": None},
                    {"user_mode": True}, {"shell_detached": True}):
        pc.next_claim = {**protected, **invalid}
        with pytest.raises(OracleMeshChannelRefused, match="invalid SYSTEM shell execution mode"):
            executor.poll_once()


@windows
def test_silent_system_shell_hands_console_back_during_the_130_second_command(pc, record_property):
    marker = pc.root / "launched"
    command = _command(f"[IO.File]::AppendAllText({_literal(marker)},'x'); "
                       "Start-Sleep -Seconds 130; Write-Output '완료'; exit 23")
    job = _dispatch(command)
    pc.next_claim = {**asdict(job), "shell_detached": False}
    executor = pc.executor()
    started = time.monotonic()
    assert executor.run_once()["job_id"] == job.dispatch_id
    try:
        _wait_for(marker.exists, EXCHANGE_SECONDS)
        assert pc.released.wait(EXCHANGE_SECONDS), "the queue never received the console back"
        assert executor._completed_background() is None
        assert (pc.root / ("Padiem-Shell-" + job.dispatch_id) / "partial.bin").stat().st_size == 0

        light = replace(
            job, dispatch_id="dsp_" + secrets.token_hex(16), background=False, owner_ref=None,
            read_only=True, shell_detached=None, system_shell_detached=False,
            command_text=_command(f"Get-Content -LiteralPath {_literal(marker)}; exit 0"),
        )
        read_started = time.monotonic()
        with executor._node_execution_lock(light):
            answer = executor.execute(light)
        read_seconds = time.monotonic() - read_started
        assert (answer.termination, answer.exit_code, answer.body) == ("exited", 0, b"x\r\n")
        assert read_seconds < EXCHANGE_SECONDS
        assert executor._completed_background() is None

        finished, answer = _wait_for(executor._completed_background, 130 + EXCHANGE_SECONDS)
        assert (finished.dispatch_id, finished.nonce) == (job.dispatch_id, job.nonce)
        assert (answer.termination, answer.exit_code) == ("exited", 23)
        assert answer.body == "완료\r\n".encode()
        assert marker.read_bytes() == b"x"
        assert time.monotonic() - started >= 130
        assert sum(launch for launch, _ in pc.exchanges) == 1
        assert all(seconds < EXCHANGE_SECONDS for _, seconds in pc.exchanges)
        record_property("launch_seconds", round(pc.exchanges[0][1], 2))
        record_property("read_seconds", round(read_seconds, 2))
        record_property("longest_exchange_seconds", round(max(t for _, t in pc.exchanges), 2))
    finally:
        pc.cancelled.add(job.dispatch_id)
        if marker.exists() and executor._completed_background() is None:
            _wait_for(executor._completed_background, EXCHANGE_SECONDS)


def _lease(pc, job, *, expiry=None):
    def renew(fields):
        status, body = pc.transport(LEASE_RENEW_PATH, fields)
        if expiry is not None:
            body["claimed_until"] = expiry.isoformat()
        return status, body

    lease = SystemShellLease(job, renew, interval=2, retry=1)
    assert lease.refresh()
    return lease


@windows
@pytest.mark.parametrize("finish", ["cancel", "expiry"])
def test_only_the_scoped_job_can_be_stopped_and_its_descendants_end(pc, finish):
    import _winapi

    child_script = pc.root / "grandchild.ps1"
    child_script.write_text("Start-Sleep -Seconds 130\n", encoding="utf-8-sig")
    child_pid = pc.root / "grandchild.pid"
    command_pid = pc.root / "command.pid"
    job = _dispatch(_command(
        f"[IO.File]::WriteAllText({_literal(command_pid)},[string]$PID); "
        "$start=[Diagnostics.ProcessStartInfo]::new(); "
        "$start.FileName=(Join-Path $PSHOME 'powershell.exe'); $start.UseShellExecute=$false; "
        "$start.CreateNoWindow=$true; "
        "$start.Arguments=" + _literal(f'-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "{child_script}"') + "; "
        "$child=[Diagnostics.Process]::Start($start); "
        f"[IO.File]::WriteAllText({_literal(child_pid)},[string]$child.Id); Start-Sleep -Seconds 130"
    ))
    expiry = datetime.now(timezone.utc) + timedelta(seconds=EXCHANGE_SECONDS)
    lease = _lease(pc, job, expiry=expiry if finish == "expiry" else None)
    pc.direct_launch(job, lease)
    _wait_for(child_pid.exists, EXCHANGE_SECONDS)
    pid = int(_wait_for(lambda: child_pid.read_text(), EXCHANGE_SECONDS))
    process_terminate = 0x0001
    access = _winapi.SYNCHRONIZE | process_terminate
    handle = _winapi.OpenProcess(access, False, pid)
    command = _winapi.OpenProcess(access, False, int(command_pid.read_text()))
    receipt = pc.root / ("Padiem-Shell-" + job.dispatch_id) / "process.json"
    supervisor_pid = json.loads(receipt.read_text())["pid"]
    supervisor = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, supervisor_pid)
    try:
        assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
        if finish == "cancel":
            for field in ("owner_ref", "device_id", "node_ref", "nonce"):
                foreign = _lease(pc, replace(job, **{field: "foreign"}))
                assert pc.status(job, foreign, stop=True) == b"unknown"
            assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
            pc.status(job, lease, stop=True)
        # No probe or stop exchange is sent during the expiry case.
        assert _winapi.WaitForSingleObject(supervisor, EXCHANGE_SECONDS * 1000) == _winapi.WAIT_OBJECT_0
        assert _winapi.WaitForSingleObject(handle, EXCHANGE_SECONDS * 1000) == _winapi.WAIT_OBJECT_0
        assert _winapi.WaitForSingleObject(command, EXCHANGE_SECONDS * 1000) == _winapi.WAIT_OBJECT_0
        assert pc.status(job, lease) == (b"stopped" if finish == "cancel" else b"expired")
    finally:
        for process in (handle, command):
            if _winapi.WaitForSingleObject(process, 0) == _winapi.WAIT_TIMEOUT:
                _winapi.TerminateProcess(process, 1)
            _winapi.CloseHandle(process)
        _winapi.CloseHandle(supervisor)


@windows
def test_executor_restart_reattaches_to_the_same_windows_job(pc, monkeypatch):
    release = pc.root / "complete"
    started = pc.root / "executions"
    job = _dispatch(_command(
        f"[IO.File]::AppendAllText({_literal(started)},'1'); "
        f"while(-not [IO.File]::Exists({_literal(release)})){{Start-Sleep -Milliseconds 100}}; "
        "Write-Output 'recovered'; exit 17"
    ))
    first = pc.executor()
    jobs = first._background_manager()
    # Stage the same on-disk receipt a dead executor leaves while the PC works.
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_start_watch", lambda *args: None)
        assert first._run_claimed(job)["state"] == "running"
    pc.direct_launch(job, _lease(pc, job))
    try:
        _wait_for(started.exists, EXCHANGE_SECONDS)
        second = pc.executor()
        assert second._completed_background() is None
        assert pc.released.wait(EXCHANGE_SECONDS)
        release.touch()
        recovered, outcome = _wait_for(second._completed_background, EXCHANGE_SECONDS)
        assert recovered == job
        assert (outcome.termination, outcome.exit_code, outcome.body) == ("exited", 17, b"recovered\r\n")
        assert started.read_bytes() == b"1"
        assert sum(launch for launch, _ in pc.exchanges) == 1
    finally:
        release.touch()


@windows
@pytest.mark.skipif(os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted",
                    reason="requires a disposable GitHub-hosted Windows runner")
def test_detached_job_uses_real_local_system_on_hosted_windows(tmp_path):
    import ctypes
    from runpy import run_path

    assert ctypes.windll.shell32.IsUserAnAdmin(), "the hosted SYSTEM fixture needs its Windows runner's admin token"
    repo = Path(__file__).resolve().parents[3]
    helper_fixture = run_path(str(repo / "apps/claw-connect/tests/test_helper_system_runner.py"))
    helper_fixture["_run_as_system"](tmp_path, sys.executable, [str(Path(__file__).resolve()), str(tmp_path)])


if __name__ == "__main__":
    from unittest.mock import patch

    scratch = Path(sys.argv[1])
    token = subprocess.run(
        [POWERSHELL, "-NoProfile", "-Command", "[Security.Principal.WindowsIdentity]::GetCurrent().IsSystem"],
        capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=EXCHANGE_SECONDS,
    )
    assert token.stdout.strip() == b"True"
    profile = "[Environment]::GetFolderPath([Environment+SpecialFolder]::LocalApplicationData)"
    with patch.object(detached, "_FILES", detached._FILES.replace(profile, _literal(scratch))):
        test_only_the_scoped_job_can_be_stopped_and_its_descendants_end(_FixturePC(scratch), "cancel")
