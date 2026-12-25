"""#105: a stop discovered during setup must not send the browser loader."""
from __future__ import annotations

import base64
from dataclasses import asdict
from io import BytesIO
from types import SimpleNamespace

import pytest

from kagent import local_agent_meshcentral_command_port as port


DISPATCH = "dsp_" + "9" * 32
NODE = "node/fixture/pc"
COMMAND = "Write-Output 'fixture'"
CANCELLED = port.MeshCentralCommandOutcome(termination="cancelled", exit_code=None, output=b"")


def _port(*, run=None, popen=None, pty=None, password_provider=lambda: "fixture"):
    return port.MeshCentralCliCommandPort(
        meshctrl_js="unused.js", url="wss://example.invalid", login_user="fixture",
        password_provider=password_provider,
        command_runner=run or (lambda *a, **kw: pytest.fail("unexpected buffered runner")),
        popen_factory=popen, pty_factory=pty, host_tag="test",
    )


@pytest.mark.parametrize("stop_at", ["password", "spawn-phase"])
def test_buffered_browser_stop_during_setup_does_not_call_runner(stop_at):
    stopped = False
    phases = []
    calls = []

    def password_provider():
        nonlocal stopped
        if stop_at == "password":
            stopped = True
        return "fixture"

    def phase(name):
        nonlocal stopped
        phases.append(name)
        if stop_at == "spawn-phase" and name == port.phases.SPAWN:
            stopped = True

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(returncode=1)

    outcome = _port(run=run, password_provider=password_provider).run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH, browser_job_required=True,
        session_lane=False, cancel_probe=lambda: stopped, phase_observer=phase,
    )
    assert stopped
    assert calls == []
    assert outcome == CANCELLED
    assert phases[-1] == port.phases.CANCEL


def test_streaming_browser_stop_in_preflight_does_not_spawn_loader(monkeypatch):
    stopped = False
    calls = []
    phases = []

    def sweep(**kwargs):
        nonlocal stopped
        assert kwargs["mode"] == port.SWEEP_MODE_ABANDONED
        stopped = True
        return port.MeshCentralLineSweep(
            mode=kwargs["mode"], ran=True, observed=True, running=False,
            found=({"pid": 101},), killed=(101,),
        )

    def popen(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdin=None, stdout=None, poll=lambda: 0)

    command_port = _port(popen=popen)
    monkeypatch.setattr(command_port, "sweep_agent_children", sweep)
    outcome = command_port.run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH, browser_job_required=True,
        session_lane=False, line_probe=True, cancel_probe=lambda: stopped,
        phase_observer=phases.append,
    )
    assert stopped
    assert calls == []
    assert asdict(outcome) == {**asdict(CANCELLED), "line_blocked": 1, "line_cleared": 1}
    assert phases == [port.phases.CANCEL]


@pytest.mark.parametrize("browser", [True, False], ids=["browser", "ordinary"])
def test_unanswered_send_stays_unconfirmed_and_never_resends_a_browser(monkeypatch, browser):
    """#105: no answer after a send is 'unconfirmed', never a second send."""
    stopped = False
    calls = []
    sweeps = []
    callbacks = []

    def phase(name, **fields):
        nonlocal stopped
        callbacks.append((name, fields))
        if name == port.phases.LINE_RETRY:
            stopped = True

    def sweep(**kwargs):
        mode = kwargs["mode"]
        sweeps.append(mode)
        return port.MeshCentralLineSweep(mode=mode, ran=True, observed=True, running=False)

    first_child = SimpleNamespace(stdin=BytesIO() if browser else None, stdout=None,
                                  poll=lambda: None, kill=lambda: None)
    finished_child = SimpleNamespace(stdin=None, stdout=None, poll=lambda: 0)

    def popen(*args, **kwargs):
        calls.append((args, kwargs))
        return first_child if len(calls) == 1 else finished_child

    command_port = _port(popen=popen)
    monkeypatch.setattr(port, "LINE_STALL_WAIT_SECONDS", 0)
    monkeypatch.setattr(command_port, "sweep_agent_children", sweep)
    outcome = command_port.run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH, browser_job_required=browser,
        session_lane=False, line_probe=True, line_guard=lambda: True,
        cancel_probe=lambda: stopped, phase_observer=phase,
    )
    assert sweeps == [port.SWEEP_MODE_ABANDONED, port.SWEEP_MODE_HELD]
    unconfirmed = port.MeshCentralCommandOutcome(termination="no_reply", exit_code=None, output=b"")
    if browser:
        assert not stopped, "a browser send has no retry transition to stop at"
        assert len(calls) == 1, "the browser loader must not spawn again without an answer"
        assert outcome == unconfirmed
        assert callbacks == [(port.phases.SPAWN, {}), (port.phases.LINE_STALLED, {})]
    else:
        assert stopped
        assert len(calls) == 2
        assert calls[0] == calls[1]
        assert outcome == unconfirmed
        common = [(name, {}) for name in (port.phases.SPAWN, port.phases.LINE_STALLED, port.phases.LINE_RETRY)]
        # The second client had ended by itself, and the journal says so.
        assert callbacks == common + [(name, {}) for name in (
            port.phases.SPAWN, port.phases.CLIENT_EXIT, port.phases.REPLY)]


def test_inline_browser_stop_with_session_lane_enabled_does_not_open_session_or_spawn():
    calls = []
    phases = []
    def pty(_payload):
        pytest.fail("browser commands must not open the unguarded session lane")

    def popen(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(stdin=None, stdout=None, poll=lambda: 0)

    outcome = _port(popen=popen, pty=pty).run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH, browser_job_required=True,
        session_lane=True, line_probe=False, cancel_probe=lambda: True, phase_observer=phases.append,
    )
    assert calls == []
    assert outcome == CANCELLED
    assert phases == [port.phases.CANCEL]


@pytest.mark.parametrize("case", ["ordinary", "browser-not-stopped"])
def test_buffered_success_keeps_tagged_output_and_phase_schema(monkeypatch, case):
    body = b" fixture output\r\n"
    tag = port._envelope_tag(DISPATCH, "1" * 32)
    transcript = (f"{port.ENVELOPE_PREFIX}{tag}:".encode() + base64.b64encode(body)
                  + f"\n{port.EXIT_SENTINEL}0\n".encode())
    monkeypatch.setattr(port, "_new_envelope_tag", lambda _: tag)
    calls = []
    probes = []
    callbacks = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=0, stdout=transcript)

    def cancel_probe():
        probes.append(True)
        return case == "ordinary"

    outcome = _port(run=run).run_command(
        node_ref=NODE, command=COMMAND, dispatch_id=DISPATCH,
        browser_job_required=case != "ordinary", session_lane=False, cancel_probe=cancel_probe,
        phase_observer=lambda name, **fields: callbacks.append((name, fields)),
    )
    assert len(calls) == 1
    if case == "ordinary":
        assert probes == []
    else:
        assert probes == [True]  # a confirmed False is the only non-stop answer
    assert outcome == port.MeshCentralCommandOutcome(termination="exited", exit_code=0, output=body)
    assert callbacks == [(port.phases.SPAWN, {}), (port.phases.REPLY, {})]


@pytest.mark.parametrize("wire", ["below-limit", "at-limit", "multiline"])
def test_stage_round_uses_browser_console_limit_without_changing_the_wrapper(monkeypatch, wire):
    tag = port._envelope_tag(DISPATCH, "1" * 32)
    monkeypatch.setattr(port, "_new_envelope_tag", lambda _: tag)
    sent = []

    def run(argv, **_):
        sent.append(argv[argv.index("--run") + 1])
        return SimpleNamespace(returncode=1)

    command_port = _port(run=run)
    command_port.run_command(node_ref=NODE, command="Write-Output ''", session_lane=False)
    limit = port.BROWSER_CONSOLE_INPUT_LIMIT_BYTES
    if wire == "multiline":
        command = "Write-Output 'fixture'\nWrite-Output 'more'"
    else:
        nbytes = limit - len(sent.pop().encode("utf-8")) - (wire == "below-limit")
        multi, ascii_tail = divmod(nbytes, len("가".encode("utf-8")))
        command = "Write-Output '" + "가" * multi + "x" * ascii_tail + "'"

    command_port.run_command(node_ref=NODE, command=command, session_lane=False)
    ordinary = sent[-1]
    if wire == "multiline":
        assert "\n" in ordinary
    else:
        assert len(ordinary.encode("utf-8")) == limit - (wire == "below-limit")
        assert len(ordinary) < limit  # character count would miss the UTF-8 boundary
    command_port.run_command(node_ref=NODE, command=command, session_lane=False, browser_stage_round=False)
    assert sent[-1] == ordinary

    if wire == "below-limit":
        command_port.run_command(node_ref=NODE, command=command, session_lane=False, browser_stage_round=True)
        assert sent[-1] == ordinary  # the round does not add a browser Job gate
    else:
        prior_count = len(sent)
        with pytest.raises(port.MeshCentralCommandRefused, match="console input limit"):
            command_port.run_command(node_ref=NODE, command=command, session_lane=False, browser_stage_round=True)
        assert len(sent) == prior_count
