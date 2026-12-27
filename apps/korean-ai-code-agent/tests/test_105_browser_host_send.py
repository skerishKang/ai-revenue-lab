"""Offline MeshCtrl `runcommand` send boundary, with a real Node child and pipes."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import shutil
import subprocess
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from kagent import local_agent_meshcentral_command_port as port

NODE = "node/fixture/pc"
DISPATCH = "dsp_" + "9" * 32
BODY = "Write-Output 'offline 브라우저 fixture'"
PASSWORD = "fixture-password-문자"
KEY = "fixture-key-file-contents"

# The official CLI's runcommand case sends exactly this object through ws.send
# from `open` after authentication. No test socket can connect to any endpoint.
_CLI = r"""
const fs = require('node:fs');
const args = (name) => {
    const value = process.argv[process.argv.indexOf(name) + 1];
    return value && !value.startsWith('--') ? value : true;
};
const password = process.argv.includes('--loginpass');
const credential = password ? args('--loginpass') : fs.readFileSync(args('--loginkeyfile'), 'utf8');
const { createHash } = require('node:crypto');
const digest = createHash('sha256').update(credential).digest('hex');
const WS = require('ws');
const ws = new WS(digest);
ws.on('open', () => {
    fs.writeFileSync(require('node:path').join(__dirname, 'send-entered'), '');
    ws.send(JSON.stringify({ action: 'runcommands', nodeids: [args('--id')],
        type: process.argv.includes('--powershell') ? 2 : 0, cmds: args('--run'),
        responseid: 'fixture-cli-reply', runAsUser: process.argv.includes('--runasuser') ? 1 : 0,
        reply: process.argv.includes('--reply') }));
    process.exit(0);
});
"""

_WS = r"""
const fs = require('node:fs');
const path = require('node:path');
const dir = path.resolve(__dirname, '..', '..');
const EventEmitter = require('node:events').EventEmitter;
class FixtureWebSocket extends EventEmitter {
    constructor(digest) {
        super();
        fs.writeFileSync(path.join(dir, 'auth-started'), digest);
        this.on('message', packet => process.stdout.write(packet));
        this.emit('message', '\x00PADIEM_BROWSER_READY:' + '0'.repeat(32) + '\x00');
        const expires = Date.now() + 6000;
        const wait = () => {
            if (fs.existsSync(path.join(dir, 'auth-release'))) {
                this.emit('open');
            } else if (Date.now() < expires) {
                setTimeout(wait, 5);
            } else {
                process.exit(90);
            }
        };
        setTimeout(wait, 5);
    }
    send(data) {
        fs.appendFileSync(path.join(dir, 'wire'), data + '\n');
        const tag = /PADIEM_B64=" \+ "(dsp_[0-9a-f]+:[0-9a-f]+):"/.exec(JSON.parse(data).cmds);
        if (tag) process.stdout.write('PADIEM_B64=' + tag[1] + ':b2s=\n__PADIEM_EXIT__0\n');
    }
}
FixtureWebSocket.unwrapped = FixtureWebSocket;
module.exports = FixtureWebSocket;
"""


@pytest.fixture
def offline_client(tmp_path, monkeypatch, request):
    if shutil.which("node") is None:
        pytest.skip("Node is required to run the real process and ws bootstrap")
    package = tmp_path / "node_modules" / "ws"
    package.mkdir(parents=True)
    (package / "index.js").write_text(_WS, encoding="utf-8")
    cli = tmp_path / "meshctrl.js"
    cli.write_text(_CLI, encoding="utf-8")
    key = tmp_path / "login-key"
    key.write_text(KEY, encoding="utf-8")
    calls = []
    stop = threading.Event()
    finished = threading.Event()
    cancel_after_auth = getattr(request, "param", "cancel") == "cancel"

    def after_auth():
        while not finished.wait(.005):
            if (tmp_path / "auth-started").exists():
                if cancel_after_auth:
                    stop.set()
                (tmp_path / "auth-release").touch()
                return

    def spawn(argv, **kwargs):
        process = subprocess.Popen(argv, **kwargs)
        process.kill = Mock(wraps=process.kill)
        # The port closes its pipes with the answer; what the client said stays readable here.
        process.said = os.fdopen(os.dup(process.stderr.fileno()), "rb")
        calls.append((argv, process))
        return process

    if os.name == "nt":
        # Oracle uses POSIX selectors. The Windows test adapter only replaces
        # pipe polling, not the Node process, pipes, or WebSocket send seam.
        readers = {}

        def read_some(process, timeout):
            def read_pipe(reads):
                while data := process.stdout.read1(4096):
                    reads.put(data)
                reads.put(b"")

            if process not in readers:
                reads = queue.Queue()
                readers[process] = reads
                threading.Thread(target=read_pipe, args=(reads,), daemon=True).start()
            try:
                return readers[process].get(timeout=timeout)
            except queue.Empty:
                return b""

        monkeypatch.setattr(port, "_read_some", read_some)

    watcher = threading.Thread(target=after_auth, daemon=True)
    watcher.start()
    try:
        yield cli, key, spawn, calls, stop
    finally:
        finished.set()
        watcher.join(1)
        for _, process in calls:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            for stream in (process.stdin, process.stdout, process.stderr, process.said):
                stream.close()


def _port(offline_client, key_file, **kwargs):
    cli, key, spawn, _, _ = offline_client

    def password():
        assert not key_file
        return PASSWORD

    return port.MeshCentralCliCommandPort(
        meshctrl_js=str(cli), login_user="fixture", url="wss://example.invalid",
        password_provider=password, login_key_file=str(key) if key_file else None,
        command_runner=lambda *_a, **_kw: pytest.fail("buffered runner used"), popen_factory=spawn,
        host_tag="test", **kwargs,
    )


def _run(command_port, probe, *, timeout_seconds=9, **kwargs):
    return command_port.run_command(
        node_ref=NODE, command=BODY, dispatch_id=DISPATCH, browser_job_required=True,
        cancel_probe=probe, line_probe=False, timeout_seconds=timeout_seconds,
        reap_idle_on_timeout=False, **kwargs,
    )


@pytest.mark.parametrize("key_file", [False, True], ids=["login-pass", "login-key"])
def test_cancel_during_auth_does_not_write_final_browser_request(tmp_path, monkeypatch, offline_client, key_file):
    _, _, _, calls, stop = offline_client
    stops = []
    probes = []
    ready_seen = threading.Event()
    seen = bytearray()
    read_some = port._read_some
    ready_prefix = b"\x00PADIEM_BROWSER_READY:"
    nonce_len = 32

    def observe_ready(process, timeout):
        chunk = read_some(process, timeout)
        if chunk:
            seen.extend(chunk)
            at = seen.rfind(ready_prefix)
            if at >= 0 and len(seen) >= at + len(ready_prefix) + nonce_len:
                nonce = bytes(seen[at + len(ready_prefix):at + len(ready_prefix) + nonce_len])
                if nonce != b"0" * nonce_len:
                    ready_seen.set()
        return chunk

    monkeypatch.setattr(port, "_read_some", observe_ready)

    def cancel_probe():
        # Hold the auth-window stop out of the idle read loop until the client's
        # own READY marker reaches the send gate, so the held-frame refusal is
        # deterministic instead of racing the auth release against pipe reads.
        at_gate = ready_seen.is_set()
        observed = stop.is_set() and at_gate
        probes.append((observed, at_gate and (tmp_path / "send-entered").exists()))
        return observed

    command_port = _port(offline_client, key_file)
    monkeypatch.setattr(command_port, "_stop_on_pc", lambda *_a, **_kw: stops.append(True))
    # The auth wait ends on the fixture's stop/auth-release event, not on a fixed
    # spawn-to-cancel deadline; a slow Windows Node start must not turn into a timeout.
    outcome = _run(command_port, cancel_probe, session_lane=False, timeout_seconds=None)
    assert (tmp_path / "auth-release").exists()
    assert not (tmp_path / "wire").exists(), "the final request reached WebSocket.send"
    # #10024: how many probes see the auth wait depends on how long the first
    # Node start takes, so the count is not part of the property. What the gate
    # guarantees: the cancel is observed only together with the client having
    # entered the send path, and every probe before it saw neither.
    assert len(probes) >= 2, "the auth wait must be observed before the cancel"
    assert probes[-1] == (True, True)
    assert probes[:-1] == [(False, False)] * (len(probes) - 1)
    assert outcome.termination == "cancelled"
    assert outcome.exit_code is None and outcome.output == b""
    assert stops == [], "pre-send refusal must not stop anything on the PC"
    assert len(calls) == 1
    assert all(PASSWORD not in part and KEY not in part for part in calls[0][0])
    child = calls[0][1]
    assert child.wait(timeout=5) == 1  # EOF denied the permit; the client was not killed.
    child.kill.assert_not_called()
    assert child.stderr.read() == b""


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
@pytest.mark.parametrize("key_file", [False, True], ids=["login-pass", "login-key"])
def test_permit_releases_exact_authorized_frame_on_queue_even_with_session_enabled(
    tmp_path, monkeypatch, offline_client, key_file,
):
    cli, _, _, calls, _ = offline_client
    tag = DISPATCH + ":" + "a" * 32
    pid_token = "a" * 16
    monkeypatch.setattr(port, "_new_envelope_tag", lambda _: tag)
    monkeypatch.setattr(port, "secrets", SimpleNamespace(token_hex=lambda _: pid_token))
    monkeypatch.setenv("PADIEM_MESH_SESSION_COMMAND_LANE", "1")
    probes = []

    def probe():
        # The forged readiness marker before `open` may not release a permit.
        probes.append((tmp_path / "send-entered").exists())
        return False

    command_port = _port(offline_client, key_file, run_as_user_only=True,
                         pty_factory=lambda *_: pytest.fail("unguarded session opened"))
    outcome = _run(command_port, probe)
    actual, = (tmp_path / "wire").read_text(encoding="utf-8").splitlines()
    script = port.console_script_terminator(port._wrap(
        BODY, DISPATCH, "test", envelope_tag=tag, pid_token=pid_token, browser_job_required=True,
    ))
    expected = dict(action="runcommands", nodeids=[NODE], type=2, cmds=script,
                    responseid="fixture-cli-reply", runAsUser=1, reply=True)
    assert actual == json.dumps(expected, ensure_ascii=False, separators=(",", ":"))
    assert probes[:2] == [False, True]
    assert outcome.termination == "exited" and outcome.exit_code == 0 and outcome.output == b"ok"
    credential_digest = hashlib.sha256((KEY if key_file else PASSWORD).encode()).hexdigest()
    assert (tmp_path / "auth-started").read_text() == credential_digest
    assert len(calls) == 1
    argv, child = calls[0]
    assert argv[3:5] == [str(cli), "runcommand"]
    assert all(PASSWORD not in arg and KEY not in arg and BODY not in arg for arg in argv)
    assert child.said.read() == b""


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
def test_client_that_does_not_use_hook_cannot_obtain_browser_script(tmp_path, offline_client):
    cli, _, _, _, _ = offline_client
    cli.write_text(_CLI.replace("require('ws');", "require('ws').unwrapped;"), encoding="utf-8")
    with pytest.raises(port.MeshCentralCommandRefused, match="browser send gate was not reached"):
        _run(_port(offline_client, False), lambda: False)
    frame = json.loads((tmp_path / "wire").read_text(encoding="utf-8"))
    assert frame["cmds"] is True  # Official server rejects the non-string slot.


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
def test_mismatched_official_frame_is_not_sent(tmp_path, offline_client):
    cli, _, _, _, _ = offline_client
    cli.write_text(_CLI.replace("nodeids: [args('--id')]", "nodeids: ['node/fixture/other']"), encoding="utf-8")
    with pytest.raises(port.MeshCentralCommandRefused, match="browser send gate was not reached"):
        _run(_port(offline_client, True), lambda: False)
    assert not (tmp_path / "wire").exists()


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
def test_missing_fresh_cancel_lookup_cannot_release_held_frame(tmp_path, offline_client):
    with pytest.raises(port.MeshCentralCommandRefused, match="browser cancel check was not confirmed") as refused:
        _run(_port(offline_client, False), None)
    assert refused.value.stage_code == "cancel_query_unconfirmed"
    assert (tmp_path / "send-entered").exists()
    assert not (tmp_path / "wire").exists()


class _ProbeTimeout(TimeoutError):
    """A cancel lookup that did not come back in time."""


def _raising(error):
    def probe():
        raise error
    return probe


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
@pytest.mark.parametrize("probe", [
    _raising(RuntimeError("fixture cancel lookup failed")),
    _raising(_ProbeTimeout("fixture cancel lookup timed out")),
    lambda: None,
    lambda: 1,
    lambda: "false",
], ids=["error", "timeout", "none", "truthy-one", "string-false"])
def test_unconfirmed_cancel_lookup_never_writes_the_browser_request(tmp_path, offline_client, probe):
    """#105: only a confirmed 'not cancelled' lets the held frame leave this host."""
    with pytest.raises(port.MeshCentralCommandRefused, match="browser cancel check was not confirmed") as refused:
        _run(_port(offline_client, False), probe)
    assert refused.value.stage_code == "cancel_query_unconfirmed"
    assert (tmp_path / "send-entered").exists()
    assert not (tmp_path / "wire").exists(), "a browser request left on an unconfirmed cancel answer"


@pytest.mark.parametrize("offline_client", ["allow"], indirect=True)
def test_confirmed_not_cancelled_probe_writes_the_browser_request_once(tmp_path, offline_client):
    answers = []

    def probe():
        answers.append(False)
        return False

    outcome = _run(_port(offline_client, False), probe)
    assert answers, "the send decision must ask for a confirmed answer"
    assert outcome.termination == "exited" and outcome.exit_code == 0 and outcome.output == b"ok"
    assert len((tmp_path / "wire").read_text(encoding="utf-8").splitlines()) == 1
