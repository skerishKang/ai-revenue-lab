"""Exercise the real port's Windows wrapper with a harmless local command."""
from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from uuid import uuid4

import pytest
from padiem_ai_core.pc_browser_dispatch import BROWSER_COMMAND_PREFIX

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from kagent import local_agent_meshcentral_command_port as port
from kagent import local_agent_meshcentral_staged_command as staged
from kagent.local_agent_meshcentral_dispatch_job import job_name
from kagent.local_agent_oracle_mesh_executor import OracleMeshExecutor


def executor_cancel_path():
    from kagent import local_agent_oracle_mesh_executor as executor_module
    return executor_module.CANCEL_PATH


WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell and Job Objects")
BROWSER_REF = "pc_browser:browser_open:fixture"
REFUSAL = {"ok": False, "code": "browser_job_unavailable"}
CONSOLE_INPUT_LIMIT = 8191  # The #7199 MeshCentral terminal input ceiling.

_CONSOLE_SERVER = r"""
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
while ($true) {
    $line = [Console]::In.ReadLine()
    if ($null -eq $line) { break }
    if ($line -eq '__STOP__') { break }
    $parts = $line.Split(' ')
    $nonce = $parts[0]
    $env:TEMP = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($parts[1]))
    $env:TMP = $env:TEMP
    $encoded = ''
    for ($i = 0; $i -lt [int]$parts[2]; $i++) {
        $encoded += [Console]::In.ReadLine()
    }
    $code = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded))
    $global:LASTEXITCODE = $null
    try {
        & ([scriptblock]::Create($code))
    } catch {
        [Console]::Error.WriteLine($_.Exception.Message)
    }
    [Console]::Out.WriteLine('__PADIEM_CONSOLE_DONE__' + $nonce)
    [Console]::Out.Flush()
    [Console]::Error.WriteLine('__PADIEM_STDERR_DONE__' + $nonce)
    [Console]::Error.Flush()
}
"""


class _ConsoleWorker:
    """One persistent Windows PowerShell console; each round runs in its own scope."""

    def __init__(self, executable):
        encoded = base64.b64encode(_CONSOLE_SERVER.encode("utf-16le")).decode("ascii")
        self._proc = subprocess.Popen(
            [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self._cond = threading.Condition()
        self._out = bytearray()
        self._err = bytearray()
        self._closed = False
        threading.Thread(target=self._pump, args=(self._proc.stdout, self._out), daemon=True).start()
        threading.Thread(target=self._pump, args=(self._proc.stderr, self._err), daemon=True).start()

    def _pump(self, stream, buffer):
        fd = stream.fileno()
        while True:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                chunk = b""
            if not chunk:
                break
            with self._cond:
                buffer.extend(chunk)
                self._cond.notify_all()
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    def alive(self):
        return self._proc.poll() is None and not self._closed

    def run(self, script, temp):
        nonce = uuid4().hex
        out_marker = ("__PADIEM_CONSOLE_DONE__" + nonce + "\r\n").encode("ascii")
        err_marker = ("__PADIEM_STDERR_DONE__" + nonce + "\r\n").encode("ascii")
        with self._cond:
            self._out.clear()
            self._err.clear()
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        chunks = [encoded[i:i + 3000] for i in range(0, len(encoded), 3000)] or [""]
        lines = [
            nonce + " "
            + base64.b64encode(str(temp).encode("utf-8")).decode("ascii") + " "
            + str(len(chunks)),
            *chunks,
        ]
        self._proc.stdin.write(("\r\n".join(lines) + "\r\n").encode("ascii"))
        self._proc.stdin.flush()
        deadline = time.monotonic() + 30
        with self._cond:
            while True:
                oi = self._out.find(out_marker)
                ei = self._err.find(err_marker)
                if oi >= 0 and ei >= 0:
                    stdout = bytes(self._out[:oi])
                    stderr = bytes(self._err[:ei])
                    del self._out[:oi + len(out_marker)]
                    del self._err[:ei + len(err_marker)]
                    break
                remaining = deadline - time.monotonic()
                if self._closed or remaining <= 0:
                    raise subprocess.TimeoutExpired(
                        "fixture console", 30, output=bytes(self._out), stderr=bytes(self._err))
                self._cond.wait(min(remaining, 0.5))
        assert not stderr, stderr.decode("utf-8", errors="replace")
        return SimpleNamespace(returncode=0, stdout=stdout, stderr=b"")


_CONSOLE_WORKERS = []
_CONSOLE_WORKERS_LOCK = threading.Lock()


def _acquire_console_worker(executable):
    with _CONSOLE_WORKERS_LOCK:
        if _CONSOLE_WORKERS:
            return _CONSOLE_WORKERS.pop()
    return _ConsoleWorker(executable)


def _release_console_worker(worker):
    if not worker.alive():
        return
    with _CONSOLE_WORKERS_LOCK:
        _CONSOLE_WORKERS.append(worker)


def _stop_console_workers():
    with _CONSOLE_WORKERS_LOCK:
        workers = list(_CONSOLE_WORKERS)
        _CONSOLE_WORKERS.clear()
    for worker in workers:
        try:
            worker._proc.stdin.write(b"__STOP__\r\n")
            worker._proc.stdin.flush()
            worker._proc.wait(timeout=2)
        except Exception:
            worker._proc.kill()


atexit.register(_stop_console_workers)


@pytest.fixture(autouse=True)
def _no_real_cleanup_sleep(monkeypatch):
    """The cleanup retry count is under test; its one-second real clock wait is not."""
    monkeypatch.setattr(staged, "time", SimpleNamespace(sleep=lambda _seconds: None), raising=False)


def _quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def _powershell(script, temp):
    executable = shutil.which("powershell.exe")
    assert executable, "Windows PowerShell is required on the Windows test leg"
    # A temporary file avoids the Windows command-line and console echo differences;
    # the flags and the reply parser still come from the real command port.
    path = temp / "transport.ps1"
    path.write_text(script, encoding="utf-8-sig")
    completed = subprocess.run(
        [executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)],
        env={**os.environ, "TEMP": str(temp), "TMP": str(temp)},
        capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    assert completed.returncode == 0, completed.stderr.decode(errors="replace")
    assert completed.stderr == b""
    return completed


def _through_queue(tmp_path, command, dispatch_id, *, ref=None, before_run=None, run_script=_powershell):
    def run(argv, **_):
        script = argv[argv.index("--run") + 1]
        if before_run is not None:
            before_run(script)
        return run_script(script, tmp_path)

    node = "node/fixture/pc"
    command_port = port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=run, host_tag="test",
    )
    payload = {"dispatch_id": dispatch_id, "nonce": "fixture", "node_ref": node,
               "file_path": "command", "command_id": "fixture", "run_id": "run-fixture",
               "kind": "command", "command_text": command, "tool_request_ref": ref}
    def transport(path, _payload=None):
        if path == executor_cancel_path():
            # #105: a send leaves only on the server's confirmed 'not cancelled'.
            return 200, {"ok": True, "cancelled": False}
        return 200, {"ok": True, "dispatch": payload}

    executor = OracleMeshExecutor(
        chat_origin="https://example.invalid", channel_secret="fixture-only" * 2,
        read_port=SimpleNamespace(read_bytes=lambda **_: pytest.fail("unexpected read")),
        command_port=command_port, transport=transport,
    )
    dispatch = executor.poll_once()
    assert dispatch is not None
    return executor.execute(dispatch)


def _fixture_command(marker, *, exit_code=None):
    code = "from pathlib import Path; import sys, time; time.sleep(.05); Path(sys.argv[1]).touch(); print('child-ran')"
    if exit_code is not None:
        code += f"; sys.exit({exit_code})"
    return "& " + _quote(sys.executable) + " -c " + _quote(code) + " " + _quote(marker)


def _browser_command(body):
    # The reviewed builder prefix, without any code that uses the installed helper.
    return BROWSER_COMMAND_PREFIX + "'e30='));" + body


def _limited_console(line_sizes):
    def run(script, temp):
        assert "[IO.File]::WriteAllText($__fp" not in script
        sent = script.encode("utf-8")
        longest = max(map(len, sent.splitlines()))
        line_sizes.append(longest)
        if longest >= CONSOLE_INPUT_LIMIT:
            return SimpleNamespace(returncode=1, stdout=b"")  # Don't feed an overlong line to PowerShell.
        executable = shutil.which("powershell.exe")
        assert executable, "Windows PowerShell is required on the Windows test leg"
        worker = _acquire_console_worker(executable)
        try:
            completed = worker.run(script, temp)
        finally:
            _release_console_worker(worker)
        return completed
    return run


@pytest.fixture
def stage_scope(monkeypatch):
    token = staged.secrets.token_urlsafe(16)
    monkeypatch.setattr(staged.secrets, "token_urlsafe", lambda _: token)
    name = hashlib.sha256(token.encode("ascii")).hexdigest()[:32]
    scope = Path(os.environ["LOCALAPPDATA"]) / f"padiem-stage-{name}"
    assert not scope.exists()
    yield scope
    if scope.exists():  # Test recovery for this single fixture-owned scope only.
        for path in scope.iterdir():
            path.unlink()
        scope.rmdir()


def _staged_paths(scope):
    return sorted(scope.glob("*.b64"))


def _stage_reply(raw):
    return base64.b64decode(raw.splitlines()[0].rsplit(b":", 1)[-1]) if raw else b""


def _local_port(run):
    return port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=lambda: "fixture", command_runner=lambda argv, **_: run(argv[argv.index("--run") + 1]),
    )


@WINDOWS
@pytest.mark.parametrize("long", [False, True], ids=["inline", "staged"])
def test_classified_browser_never_uses_file_dispatch_even_when_requested(tmp_path, stage_scope, monkeypatch, long):
    marker = tmp_path / "child-ran"
    # The stdin harness does not promise Unicode console input; build an ASCII body for both lanes.
    encoded_marker = base64.b64encode(str(marker).encode()).decode()
    body = ("[IO.File]::WriteAllText([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('"
            + encoded_marker + "')),'fixture');cmd.exe /c exit 0;'child-ran'")
    command = _browser_command(("$null='" + "x" * 13_400 + "';" if long else "") + body)
    monkeypatch.setattr(port, "_file_dispatch_console_script", lambda *_a, **_kw: pytest.fail("browser .ps1 delivery"))
    run = _limited_console([])
    outcome = _local_port(lambda script: run(script, tmp_path)).run_command(
        node_ref="node/fixture/pc", command=command, dispatch_id="dsp_" + uuid4().hex,
        deliver_as_file=True, browser_job_required=True, stage_oversize=True, cancel_probe=lambda: False)
    assert marker.exists()
    assert (outcome.termination, outcome.exit_code, outcome.output.strip()) == ("exited", 0, b"child-ran")
    assert not list(tmp_path.glob("*.ps1"))
    assert not stage_scope.exists()


@WINDOWS
def test_staged_loader_restores_preference_for_noisy_legacy_stub(tmp_path, stage_scope):
    # Model a legacy probe with a harmless native nonzero exit and noisy stderr.
    # A PS 5.1 console wrapper captures stderr; Stop would terminate before the reply.
    body = ("$null='" + "x" * 13_400 + "';"
            "$fixturePreference=$ErrorActionPreference;"
            "$fixtureNoise=& {cmd.exe /d /c 'echo fixture-noise 1>&2&exit 7'} 2>&1;"
            "'{\"ok\":true,\"preference\":\"'+$fixturePreference+'\"}'")
    sizes = []
    run = _limited_console(sizes)
    outcome = _local_port(lambda script: run(script, tmp_path)).run_command(
        node_ref="node/fixture/pc", command=body, dispatch_id="dsp_" + uuid4().hex,
        browser_job_required=True, stage_oversize=True, cancel_probe=lambda: False)
    assert len(sizes) > 1
    assert (outcome.termination, outcome.exit_code) == ("exited", 7), outcome.output
    assert json.loads(outcome.output) == {"ok": True, "preference": "Continue"}
    assert not stage_scope.exists()


@WINDOWS
@pytest.mark.parametrize("lost", ["first", "last"])
def test_cleanup_includes_the_piece_that_wrote_without_acknowledging(tmp_path, stage_scope, capsys, lost):
    run = _limited_console([])
    fixture_command = "$null='" + "x" * 13_400 + "';'must-not-run'"
    expected = base64.b64encode(fixture_command.encode())
    received = expected[:4000] if lost == "first" else expected
    saw_unknown_write = False
    cleanup_replies = []

    def runner(script):
        nonlocal saw_unknown_write
        assert "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" not in script
        if "PADIEM_STAGE_OK:removed" in script:
            tag = "dsp_" + uuid4().hex + ":" + "a" * 16
            reply = run(port._wrap(script, envelope_tag=tag), tmp_path)
            termination, exit_code, output = port.parse_transcript(reply.stdout, tag)
            cleanup_replies.append(output)
            return port.MeshCentralCommandOutcome(termination, exit_code, output)
        reply = run(script, tmp_path)
        if b"".join(p.read_bytes() for p in _staged_paths(stage_scope)) == received:
            saw_unknown_write = True
            if lost == "first":
                raise TimeoutError("fixture lost the acknowledgement after writing")
            return SimpleNamespace(termination="transport_failed", output=b"")
        return SimpleNamespace(termination="exited", output=reply.stdout)

    with pytest.raises(staged.StagedDeliveryFailed) as failure:
        staged.stage_command(runner, fixture_command, cancelled=lambda: False, browser_cleanup=runner, piece_chars=4000)
    assert saw_unknown_write
    assert failure.value.code == ("round_failed" if lost == "first" else "piece_unconfirmed")
    assert cleanup_replies == [b"PADIEM_STAGE_OK:removed\r\n"]
    assert "cleanup=confirmed" in capsys.readouterr().err
    assert not stage_scope.exists()


@WINDOWS
@pytest.mark.parametrize("held", ["seal-locked", "console-dropped"])
def test_lost_upload_ack_retries_cleanup_after_first_round_is_held(tmp_path, stage_scope, capsys, monkeypatch, held):
    ready, release = tmp_path / "upload-ready", tmp_path / "upload-release"
    # The emulated Windows PowerShell console can decode stdin with a legacy code page.
    # Pass the Unicode fixture directory in the child environment, not in the console line.
    pause = (";[IO.File]::WriteAllText([IO.Path]::Combine($env:TEMP,'upload-ready'),'');"
             "$until=[DateTime]::UtcNow.AddSeconds(10);"
             "while(-not [IO.File]::Exists([IO.Path]::Combine($env:TEMP,'upload-release'))){"
             "if([DateTime]::UtcNow -gt $until){throw};Start-Sleep -Milliseconds 20}")
    body = "$null='" + "x" * 13_400 + "';'must-not-run'"
    cleanup = []
    upload = None
    upload_script = None
    run = _limited_console([])

    def release_for_retry(seconds):
        assert seconds > 0 and upload is not None and not upload.done()
        release.touch()
        assert upload.result(timeout=10).returncode == 0

    monkeypatch.setattr(staged, "time", SimpleNamespace(sleep=release_for_retry), raising=False)
    with ThreadPoolExecutor(max_workers=1) as pool:
        def runner(script):
            nonlocal upload, upload_script
            assert "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" not in script
            if "PADIEM_STAGE_OK:removed" in script:
                if not cleanup:
                    assert upload is not None and not upload.done()
                    expected = base64.b64encode(body.encode())[:4000]
                    assert b"".join(p.read_bytes() for p in _staged_paths(stage_scope)) == expected
                    reply = (run(script, tmp_path) if held == "seal-locked"
                             else SimpleNamespace(returncode=1, stdout=b""))
                    assert b"".join(p.read_bytes() for p in _staged_paths(stage_scope)) == expected
                else:
                    reply = run(script, tmp_path)
                cleanup.append(reply.stdout)
                return reply
            if "PADIEM_STAGE_OK:4000" in script:
                upload_script = script
                instrumented = script.replace("pstAcl $p 0 $true}finally", "pstAcl $p 0 $true" + pause + "}finally")
                assert instrumented != script
                upload = pool.submit(run, instrumented, tmp_path)
                until = time.monotonic() + 10
                while not ready.exists():
                    assert not upload.done() and time.monotonic() < until, "upload never reached its fixture gate"
                    time.sleep(.01)
                raise subprocess.TimeoutExpired("fixture upload", 10)
            return run(script, tmp_path)

        try:
            with pytest.raises(port.MeshCentralCommandRefused) as failure:
                _local_port(runner).run_command(node_ref="node/fixture/pc", command=body, dispatch_id="dsp_" + uuid4().hex,
                                               browser_job_required=True, stage_oversize=True, cancel_probe=lambda: False)
        finally:
            release.touch()

    assert [_stage_reply(raw) for raw in cleanup] == [
        b"PADIEM_STAGE_ERROR:cleanup\r\n" if held == "seal-locked" else b"", b"PADIEM_STAGE_OK:removed\r\n"]
    assert staged.refusal_body(failure.value) == b"PADIEM_COMMAND_NOT_EXECUTED=stage_piece_unconfirmed\n"
    assert upload_script is not None
    assert _stage_reply(run(upload_script, tmp_path).stdout) == b"PADIEM_STAGE_ERROR:write\r\n"
    assert not stage_scope.exists()
    assert "cleanup=confirmed" in capsys.readouterr().err


@WINDOWS
@pytest.mark.parametrize("fault", ["unreachable", "lost", "wrong-tag", "malformed", "premature", "failed", "no-code"])
def test_cleanup_confirmation_requires_own_complete_exact_success(tmp_path, stage_scope, capsys, monkeypatch, fault):
    monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    run = _limited_console([])
    cleanup = []
    fixture_body = "$null='" + "x" * 13_400 + "';'fixture-body-not-for-logs'"

    def runner(script, root):
        if "PADIEM_STAGE_OK:removed" not in script:
            return run(script, root)
        if fault == "unreachable":
            cleanup.append(None)
            raise subprocess.TimeoutExpired("fixture cleanup", 12)
        reply = run(script, root)
        cleanup.append(_stage_reply(reply.stdout))
        assert b"__PADIEM_EXIT__0\r\n" in reply.stdout
        if len(cleanup) == 2:
            return reply
        frame = reply.stdout
        if fault == "lost":
            frame = b""
        elif fault == "wrong-tag":
            frame = b"PADIEM_B64=dsp_" + b"a" * 32 + b":" + b"a" * 16 + b":" + frame.split(b":", 2)[-1]
        elif fault == "malformed":
            frame = frame.replace(base64.b64encode(cleanup[0]), base64.b64encode(b" " + cleanup[0]))
        elif fault == "premature":
            frame = frame.split(b"__PADIEM_EXIT__", 1)[0]
        elif fault == "failed":
            frame = frame.replace(b"__PADIEM_EXIT__0", b"__PADIEM_EXIT__1")
        elif fault == "no-code":
            frame = frame.replace(b"__PADIEM_EXIT__0", b"__PADIEM_EXIT__")
        assert frame != reply.stdout
        return SimpleNamespace(returncode=reply.returncode, stdout=frame)

    outcome = _through_queue(tmp_path, _browser_command(fixture_body), "dsp_" + uuid4().hex,
                             ref=BROWSER_REF, run_script=runner)
    assert (outcome.termination, outcome.exit_code, outcome.body) == (
        "exited", 1, b'{"ok":false,"code":"browser_job_unavailable"}')
    if fault == "unreachable":
        assert cleanup == [None, None]
        assert _staged_paths(stage_scope), "unknown is not evidence of deletion"
    else:
        assert cleanup == [b"PADIEM_STAGE_OK:removed\r\n", b"PADIEM_STAGE_OK:absent\r\n"]
        assert not stage_scope.exists()
    err = capsys.readouterr().err
    status = "unknown" if fault == "unreachable" else "confirmed"
    assert [line for line in err.splitlines() if "cleanup=" in line] == [f"oracle-mesh-browser-cleanup cleanup={status}"]
    assert "fixture-body-not-for-logs" not in err and str(stage_scope) not in err and "owner-" not in err


@WINDOWS
def test_cleanup_cannot_confirm_absence_before_setup_ack(tmp_path, stage_scope, capsys):
    run = _limited_console([])
    prepare = []
    cleanup = []

    def runner(script):
        if "PADIEM_STAGE_OK:scope" in script:
            prepare.append(script)
            raise subprocess.TimeoutExpired("fixture setup not delivered yet", 10)
        assert "PADIEM_STAGE_OK:absent" in script
        reply = run(script, tmp_path)
        cleanup.append(_stage_reply(reply.stdout))
        return reply

    with pytest.raises(port.MeshCentralCommandRefused) as failure:
        _local_port(runner).run_command(node_ref="node/fixture/pc", command="$null='" + "x" * 13_400 + "'",
                                       dispatch_id="dsp_" + uuid4().hex, browser_job_required=True, stage_oversize=True,
                                       cancel_probe=lambda: False)
    assert staged.refusal_body(failure.value) == b"PADIEM_COMMAND_NOT_EXECUTED=stage_piece_unconfirmed\n"
    assert cleanup == [b"PADIEM_STAGE_OK:absent\r\n"] * 2
    assert "cleanup=unknown" in capsys.readouterr().err
    assert len(prepare) == 1 and not stage_scope.exists()
    assert _stage_reply(run(prepare[0], tmp_path).stdout) == b"PADIEM_STAGE_OK:scope\r\n"
    assert stage_scope.is_dir() and not _staged_paths(stage_scope)


@WINDOWS
@pytest.mark.parametrize("policy", ["delete-child", "add-subdirectory", "reparse-parent"])
def test_browser_staging_refuses_unsafe_ancestors(tmp_path, policy_root, monkeypatch, policy):
    parent = policy_root / "ordinary-parent"
    base = parent / "clean-looking-child"
    base.mkdir(parents=True)
    monkeypatch.setattr(staged, "_BROWSER_BASE", "$base=" + _quote(base) + ";")
    run = _limited_console([])

    def runner(script):
        reply = run(script, base)
        return SimpleNamespace(termination="exited", output=reply.stdout)

    command = "'unused fixture body'"
    _, token = staged.stage_command(runner, command, cancelled=lambda: False, browser_cleanup=runner)
    assert runner(staged._browser_remove(token, 1)).output.strip() == b"PADIEM_STAGE_OK:removed"
    alias = policy_root / "reparse-parent"
    if policy != "reparse-parent":
        # Grant only a parent right; the child's own ACL stays unchanged.
        right = 64 if policy == "delete-child" else 4
        setup = run("$ErrorActionPreference='Stop';$p=" + _quote(parent) + ";$a=[IO.Directory]::GetAccessControl($p);"
                    "$s=[Security.Principal.SecurityIdentifier]::new('S-1-5-11');"
                    f"$a.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($s,{right},'Allow'));"
                    "[IO.Directory]::SetAccessControl($p,$a)", tmp_path)
        assert setup.returncode == 0
    else:
        setup = run("$null=New-Item -ErrorAction Stop -ItemType Junction -Path " + _quote(alias)
                    + " -Target " + _quote(parent), tmp_path)
        assert setup.returncode == 0
        assert alias.is_junction()
        monkeypatch.setattr(staged, "_BROWSER_BASE", "$base=" + _quote(alias / base.name) + ";")
    try:
        with pytest.raises(staged.StagedDeliveryFailed) as failure:
            staged.stage_command(runner, command, cancelled=lambda: False, browser_cleanup=runner)
        assert failure.value.code == "piece_unconfirmed"
        assert not list(base.iterdir())
    finally:
        if policy == "reparse-parent":
            alias.rmdir()  # Remove the fixture junction, not its isolated target.


@pytest.fixture
def policy_root():
    # TEMP itself can be disallowed. Vary only the fixture-owned descendants of the profile.
    with TemporaryDirectory(dir=os.environ["LOCALAPPDATA"], prefix="padiem-policy-fixture-") as root:
        yield Path(root)


@WINDOWS
@pytest.mark.parametrize("defect, code", [
    ("length", "incomplete"), ("base64", "base64"), ("decoded_length", "incomplete"), ("digest", "digest"),
])
def test_invalid_browser_stage_returns_tagged_failure(tmp_path, stage_scope, defect, code):
    marker = tmp_path / "child-ran"
    command = _browser_command("$null='" + "x" * 13_400 + "';" + _fixture_command(marker))
    corrupted = []

    def before_run(script):
        if "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" in script:
            path = _staged_paths(stage_scope)[-1]
            original = path.read_bytes()
            bad = {"length": original[:-1], "base64": b"!" + original[1:],
                   "decoded_length": original[:-4] + (b"AAAA" if original.endswith(b"=") else b"AA=="),
                   "digest": (b"A" if original[:1] != b"A" else b"B") + original[1:]}[defect]
            path.write_bytes(bad)
            corrupted.append(path)

    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=BROWSER_REF,
                             before_run=before_run, run_script=_limited_console([]))
    assert corrupted, "no loader round to exercise"
    assert (outcome.termination, outcome.exit_code, outcome.body.strip()) == (
        "exited", 1, (staged.STAGE_ERROR + code).encode())
    assert not marker.exists()
    assert not stage_scope.exists()


@WINDOWS
def test_browser_upload_refuses_a_preexisting_scope(tmp_path, stage_scope, capsys):
    marker = tmp_path / "child-ran"
    stage_scope.mkdir()
    run = _limited_console([])
    # Make even an account-owned scope with the exact private ACL insufficient without its seal.
    setup = run("$ErrorActionPreference='Stop';$s=[Security.Principal.WindowsIdentity]::GetCurrent().User.Value;"
                "$a=[Security.AccessControl.DirectorySecurity]::new();"
                "$a.SetSecurityDescriptorSddlForm('O:'+$s+'D:P(A;;FA;;;'+$s+')');"
                "[IO.Directory]::SetAccessControl(" + _quote(stage_scope) + ",$a)", tmp_path)
    assert setup.returncode == 0
    reserved = stage_scope / "0000000000.b64"
    reserved.write_bytes(b"fixture data")
    cleanup = []

    def runner(script, root):
        reply = run(script, root)
        if "PADIEM_STAGE_OK:removed" in script:
            cleanup.append(base64.b64decode(reply.stdout.splitlines()[0].rsplit(b":", 1)[-1]).strip())
        return reply

    outcome = _through_queue(tmp_path, _browser_command("$null='" + "x" * 13_400 + "';" + _fixture_command(marker)),
                             "dsp_" + uuid4().hex, ref=BROWSER_REF, run_script=runner)
    assert (outcome.termination, outcome.body) == ("not_executed", b"PADIEM_COMMAND_NOT_EXECUTED=stage_piece_unconfirmed\n")
    assert not marker.exists()
    assert cleanup == [b"PADIEM_STAGE_ERROR:cleanup"] * 2
    assert "cleanup=unknown" in capsys.readouterr().err
    assert reserved.read_bytes() == b"fixture data"
    assert list(stage_scope.iterdir()) == [reserved]


@WINDOWS
def test_stop_after_last_browser_piece_does_not_send_loader(tmp_path, stage_scope):
    marker = tmp_path / "child-ran"
    command = _browser_command("$null='" + "x" * 13_400 + "';" + _fixture_command(marker))
    expected = base64.b64encode(command.encode())
    stopped = False
    run = _limited_console([])

    def runner(script):
        nonlocal stopped
        assert "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" not in script
        reply = run(script, tmp_path)
        if b"".join(p.read_bytes() for p in _staged_paths(stage_scope)) == expected:
            stopped = True
        return reply

    with pytest.raises(port.MeshCentralCommandRefused) as failure:
        _local_port(runner).run_command(node_ref="node/fixture/pc", command=command, dispatch_id="dsp_" + uuid4().hex,
                                        cancel_probe=lambda: stopped, browser_job_required=True, stage_oversize=True)
    assert stopped, "cancellation was not injected after the complete upload"
    assert staged.refusal_body(failure.value) == b"PADIEM_COMMAND_NOT_EXECUTED=stage_cancelled\n"
    assert not marker.exists()
    assert not stage_scope.exists()


@WINDOWS
@pytest.mark.parametrize("job_fails", [False, True], ids=["completed", "refused"])
def test_broker_sized_browser_dispatch_fits_console_and_keeps_status(tmp_path, stage_scope, monkeypatch, job_fails,
                                                                   record_property):
    marker = tmp_path / "child-ran"
    # #105's single-line broker exceeds the ceiling; match its size without invoking it.
    body = "$null='" + "x" * 13_400 + "';" + _fixture_command(marker, exit_code=1)
    if job_fails:
        monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    line_sizes = []
    uploaded = []

    def before_run(script):
        if "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" in script:
            paths = _staged_paths(stage_scope)
            assert paths
            assert b"".join(p.read_bytes() for p in paths) == base64.b64encode(_browser_command(body).encode())
            uploaded.extend(paths)
        assert not list(tmp_path.glob("*.ps1"))

    outcome = _through_queue(tmp_path, _browser_command(body), "dsp_" + uuid4().hex, ref=BROWSER_REF,
                             before_run=before_run, run_script=_limited_console(line_sizes))

    assert uploaded, "the long browser body never reached the verified loader"
    assert len(line_sizes) == len(uploaded) + 2 + int(job_fails)  # setup + uploads + loader + refusal cleanup
    record_property("longest_console_line", max(line_sizes))
    round_sizes = {"setup": line_sizes[0], "piece": max(line_sizes[1:1 + len(uploaded)]),
                   "loader": line_sizes[1 + len(uploaded)]}
    if job_fails:
        round_sizes["cleanup"] = line_sizes[-1]
    record_property("browser_stage_round_bytes", json.dumps(round_sizes))
    assert max(line_sizes) < CONSOLE_INPUT_LIMIT
    assert not stage_scope.exists()
    assert not list(tmp_path.glob("*.ps1"))
    if job_fails:
        assert not marker.exists()
        assert (outcome.termination, outcome.exit_code, json.loads(outcome.body)) == ("exited", 1, REFUSAL)
    else:
        assert marker.exists()
        assert (outcome.termination, outcome.exit_code, outcome.body.strip()) == ("exited", 1, b"child-ran")


@WINDOWS
@pytest.mark.parametrize("ref, browser_script, refused", [
    pytest.param(BROWSER_REF, True, True, id="browser"),
    pytest.param(BROWSER_REF, False, False, id="ordinary-file-with-browser-ref"),
    pytest.param(None, True, False, id="browser-script-without-ref"),
    pytest.param("fixture:pc_browser:browser_open", True, False, id="non-prefix-ref"),
])
def test_queue_refuses_only_browser_when_job_setup_fails(tmp_path, monkeypatch, ref, browser_script, refused):
    monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    marker = tmp_path / "child-ran"
    command = _fixture_command(marker)
    if browser_script:
        command = _browser_command(command)
    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=ref)

    assert outcome.termination == "exited"
    if refused:
        assert not marker.exists(), "browser body ran without a Job"
        assert outcome.exit_code == 1
        assert json.loads(outcome.body) == REFUSAL
    else:
        assert marker.exists()
        assert outcome.exit_code == 0
        assert outcome.body.strip() == b"child-ran"


@WINDOWS
@pytest.mark.parametrize("delivery", ["queue", "terminal", "file"])
def test_browser_child_inherits_the_actual_named_job(tmp_path, delivery):
    dispatch = "dsp_" + uuid4().hex
    driver = tmp_path / "member.py"
    driver.write_text(
        "import ctypes as c, sys, time\n"
        "from ctypes import wintypes as w\n"
        "k = c.WinDLL('kernel32', use_last_error=True)\n"
        "k.OpenJobObjectW.argtypes = w.DWORD, w.BOOL, w.LPCWSTR\n"
        "k.OpenJobObjectW.restype = w.HANDLE\n"
        "k.GetCurrentProcess.restype = w.HANDLE\n"
        "k.IsProcessInJob.argtypes = w.HANDLE, w.HANDLE, c.POINTER(w.BOOL)\n"
        "k.CloseHandle.argtypes = (w.HANDLE,)\n"
        "job = k.OpenJobObjectW(4, False, sys.argv[1])\n"
        "assert job, c.get_last_error()\n"
        "try:\n"
        "    inside = w.BOOL()\n"
        "    assert k.IsProcessInJob(k.GetCurrentProcess(), job, c.byref(inside)), c.get_last_error()\n"
        "    assert inside.value\n"
        "    time.sleep(.05)\n"
        "    print('child-in-dispatch-job')\n"
        "finally:\n"
        "    k.CloseHandle(job)\n",
        encoding="ascii",
    )
    command = _browser_command("& " + " ".join(map(_quote, (sys.executable, driver, job_name(dispatch)))))
    if delivery == "queue":
        outcome = _through_queue(tmp_path, command, dispatch, ref=BROWSER_REF)
        reply = outcome.termination, outcome.exit_code, outcome.body
    else:
        reply = _wrapped_reply(delivery, command, dispatch, tmp_path)
    assert (*reply[:2], reply[2].strip()) == ("exited", 0, b"child-in-dispatch-job")


def _wrapped_reply(delivery, command, dispatch, tmp_path):
    tag = dispatch + ":" + "a" * 16
    if delivery == "file":
        script = port._file_dispatch_console_script(command, dispatch, None, envelope_tag=tag,
                                                    browser_job_required=True)
    else:
        script = port._wrap(command, dispatch, split_markers=True, envelope_tag=tag,
                            browser_job_required=True)
    return port.parse_transcript(_powershell(script, tmp_path).stdout, tag)


@WINDOWS
@pytest.mark.parametrize("delivery", ["terminal", "file"])
def test_job_setup_failure_cannot_start_a_child_in_other_console_paths(tmp_path, monkeypatch, delivery):
    monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    marker = tmp_path / "child-ran"
    dispatch = "dsp_" + uuid4().hex
    termination, exit_code, output = _wrapped_reply(delivery, _browser_command(_fixture_command(marker)),
                                                    dispatch, tmp_path)
    assert not marker.exists()
    assert (termination, exit_code, json.loads(output)) == ("exited", 1, REFUSAL)


@WINDOWS
@pytest.mark.parametrize("job_fails", [True, False], ids=["refused", "completed"])
def test_oversize_browser_dispatch_removes_the_uploaded_command(tmp_path, stage_scope, monkeypatch, job_fails):
    marker = tmp_path / "child-ran"
    limit = CONSOLE_INPUT_LIMIT
    command = _browser_command("$null='" + "x" * limit + "'; " + _fixture_command(marker))
    monkeypatch.setattr(port, "_MAX_ARGV_ELEMENT_BYTES", limit)
    monkeypatch.setattr(staged, "STAGE_PIECE_CHARS", 2048)
    if job_fails:
        monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    uploaded = []
    cleanup_rounds = []

    def before_run(script):
        if "[scriptblock]::Create([Text.Encoding]::UTF8.GetString($b))" in script:
            paths = _staged_paths(stage_scope)
            assert paths
            assert b"".join(p.read_bytes() for p in paths) == base64.b64encode(command.encode("utf-8"))
            uploaded.extend(paths)
        if "PADIEM_STAGE_OK:removed" in script:
            cleanup_rounds.append(script)

    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=BROWSER_REF, before_run=before_run)

    assert uploaded, "the loader never received the staged command"
    assert all(not path.exists() for path in uploaded), "a staged upload was left on disk"
    assert not stage_scope.exists()
    if job_fails:
        assert not marker.exists()
        assert (outcome.termination, outcome.exit_code, json.loads(outcome.body)) == ("exited", 1, REFUSAL)
        assert len(cleanup_rounds) == 1
    else:
        assert marker.exists()
        assert (outcome.termination, outcome.exit_code, outcome.body.strip()) == ("exited", 0, b"child-ran")
        assert not cleanup_rounds


@WINDOWS
@pytest.mark.parametrize("job_fails", [False, True], ids=["completed", "refused"])
def test_each_oversize_browser_exchange_fits_console(tmp_path, stage_scope, monkeypatch, job_fails, record_property):
    # Exercise the OS-argument fallback without hundreds of console processes.
    # An ordinary staging piece fits this test's argv limit but not the console line limit.
    monkeypatch.setattr(port, "_MAX_ARGV_ELEMENT_BYTES", 16_000)
    monkeypatch.setattr(staged, "STAGE_PIECE_CHARS", 12_000)
    if job_fails:
        monkeypatch.setattr(port, "dispatch_job_create_ps", lambda _: "$__padiem_job=[IntPtr]::Zero;")
    marker = tmp_path / "child-ran"
    command = _browser_command("$null='" + "x" * 16_000 + "';" + _fixture_command(marker, exit_code=1))
    line_sizes = []
    outcome = _through_queue(tmp_path, command, "dsp_" + uuid4().hex, ref=BROWSER_REF,
                             run_script=_limited_console(line_sizes))

    assert len(line_sizes) > 1, "the command should need multiple exchanges"
    record_property("longest_console_line", max(line_sizes))
    assert max(line_sizes) < CONSOLE_INPUT_LIMIT
    assert not stage_scope.exists()
    if job_fails:
        assert not marker.exists()
        assert (outcome.termination, outcome.exit_code, json.loads(outcome.body)) == ("exited", 1, REFUSAL)
    else:
        assert marker.exists()
        assert (outcome.termination, outcome.exit_code, outcome.body.strip()) == ("exited", 1, b"child-ran")
