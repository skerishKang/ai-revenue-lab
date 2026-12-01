"""The console minute line: what is counted, what is printed, and when it stays silent."""
from __future__ import annotations

import ast
import calendar
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import kagent.local_agent_mesh_concurrency as concurrency
from kagent import local_agent_mesh_console_minute as minute_line
from kagent import local_agent_meshcentral_detached as detached
from kagent.local_agent_meshcentral_command_port import MeshCentralCommandOutcome
from kagent.local_agent_oracle_background_shell import run_dispatch_command
from kagent.local_agent_oracle_user_mode import _control_exchange

WAIT = 5.0  # every blocking wait in this file ends by this bound
MINUTE = calendar.timegm((2026, 12, 1, 8, 26, 0))
SOURCES = Path(detached.__file__).resolve().parent
DISPATCH_ID = "dsp_" + "c" * 32
NONCE = "d" * 32
NOTHING = "start:0,status:0,output:0,ack:0,control:0,read:0"
LINE = re.compile(
    r"oracle-mesh-executor console_minute minute=\d{4}-\d\d-\d\dT\d\d:\d\dZ"
    r" exchanges=\d+ pcs=\d+ busy_ms=\d+"
    r"(?: (?:user|system)(?:_ms)?=(?:(?:start|status|output|ack|control|read):\d+,?){6}){4}"
)


class _Clock:
    def __init__(self, at=MINUTE):
        self.at = float(at)

    def __call__(self):
        return self.at


@pytest.fixture
def counting():
    """The counter is on for the test; calling the fixture ends the minute and returns its lines."""
    lines, clock = [], _Clock()
    with minute_line.reporting(emit=lines.append, now=clock) as minute:
        def finish():
            clock.at += 60
            minute.flush()
            return lines

        yield finish


def _answer(text: bytes):
    return MeshCentralCommandOutcome("no_exit_code", None, text)


def _detached(replies, *, cancel_probe=lambda: False, **options):
    answers = iter(replies)
    port = SimpleNamespace(run_command=lambda **_: _answer(next(answers)))
    return detached.run_detached_shell(
        port, node_ref="pc-a", dispatch_id=DISPATCH_ID, nonce=NONCE, command="Write-Output fixture",
        console_lock=threading.Lock(), on_started=lambda: True, cancel_probe=cancel_probe,
        phase_observer=lambda _: None, **options,
    )


def _finished():
    tag = detached.detached_envelope_tag(DISPATCH_ID, NONCE).encode("ascii")
    return b"PADIEM_DETACHED:finished\r\nPADIEM_B64=" + tag + b":ZmluaXNoZWQ=\r\n__PADIEM_EXIT__3\r\n"


def test_a_finished_minute_is_one_line_with_counts_by_kind_and_mode():
    lines, clock = [], _Clock()
    minute = minute_line.ConsoleMinute(emit=lines.append, now=clock)
    for kind, pc, user_mode, seconds in (
        ("start", "pc-a", True, 3.5), ("status", "pc-a", True, 1.2), ("status", "pc-a", True, 1.2),
        ("output", "pc-a", True, 1.1), ("ack", "pc-a", True, 0.8),
        ("start", "pc-b", False, 4.0), ("read", "pc-b", False, 0.9),
    ):
        minute.record(kind, pc, user_mode, seconds)
    assert minute.flush() == 0 and lines == [], "the minute still running is not printed"

    clock.at += 60
    minute.record("control", "pc-a", True, 0.5)
    assert minute.flush() == 1
    assert lines == [
        "oracle-mesh-executor console_minute minute=2026-12-01T08:26Z exchanges=7 pcs=2 busy_ms=12700"
        " user=start:1,status:2,output:1,ack:1,control:0,read:0"
        " user_ms=start:3500,status:2400,output:1100,ack:800,control:0,read:0"
        " system=start:1,status:0,output:0,ack:0,control:0,read:1"
        " system_ms=start:4000,status:0,output:0,ack:0,control:0,read:900"
    ]

    clock.at += 60
    assert minute.flush() == 1
    assert " minute=2026-12-01T08:27Z exchanges=1 pcs=1 busy_ms=500 " in lines[1]
    clock.at += 600
    assert minute.flush() == 0 and len(lines) == 2, "a minute with no exchange prints nothing"


def test_the_line_carries_counts_and_durations_only():
    lines, clock = [], _Clock()
    minute = minute_line.ConsoleMinute(emit=lines.append, now=clock)
    minute.record("start", "node//secret-pc-name\\C:\\Users\\someone", True, 2.0)
    clock.at += 60
    minute.flush()
    line, = lines
    assert LINE.fullmatch(line), line
    assert "secret-pc-name" not in line and "Users" not in line


def test_what_cannot_be_counted_is_dropped_without_raising():
    lines, clock = [], _Clock()
    minute = minute_line.ConsoleMinute(emit=lines.append, now=clock)
    minute.record("launch", "pc-a", True, 1.0)  # not one of the kinds
    minute.record("start", "pc-a", True, float("nan"))
    minute.record("start", ["not", "hashable"], True, 1.0)
    clock.at += 60
    assert minute.flush() == 0 and lines == []

    def broken(_line):
        raise OSError("stderr is closed")

    deaf = minute_line.ConsoleMinute(emit=broken, now=clock)
    deaf.record("start", "pc-a", True, 1.0)
    clock.at += 60
    assert deaf.flush() == 0
    assert deaf.flush(everything=True) == 0, "a minute that could not be printed is not kept"


def test_outside_the_service_loop_nothing_is_counted_and_no_clock_is_read(monkeypatch, capsys):
    def clock_was_read():
        raise AssertionError("the clock was read while the counter is off")

    monkeypatch.setattr(minute_line, "time", SimpleNamespace(monotonic=clock_was_read, time=clock_was_read))
    assert not minute_line.active()
    with minute_line.console_exchange("start", "pc-a", True) as seen:
        assert seen.kind == "start"
    assert capsys.readouterr().err == ""


def test_an_exchange_the_port_refused_is_not_counted(counting):
    with pytest.raises(RuntimeError):
        with minute_line.console_exchange("start", "pc-a", True):
            raise RuntimeError("refused before the PC was asked")
    assert counting() == []


def test_a_detached_task_counts_its_launch_its_polls_and_the_answer(counting, monkeypatch):
    monkeypatch.setattr(detached, "POLL_INTERVAL_SECONDS", 0)
    outcome = _detached(
        [b"PADIEM_DETACHED:started\r\n", b"PADIEM_DETACHED:running\r\n",
         b"PADIEM_DETACHED:running\r\n", _finished()],
        user_mode=True,
    )
    assert (outcome.termination, outcome.exit_code) == ("exited", 3) and b"finished" in outcome.output
    line, = counting()
    assert " exchanges=4 pcs=1 " in line
    assert " user=start:1,status:2,output:1,ack:0,control:0,read:0 " in line
    assert " system=" + NOTHING + " " in line


def test_a_task_that_ends_inside_its_launch_is_one_start(counting):
    outcome = _detached([_finished()])
    assert (outcome.termination, outcome.exit_code) == ("exited", 3)
    line, = counting()
    assert " exchanges=1 " in line and " user=" + NOTHING + " " in line
    assert " system=start:1,status:0,output:0,ack:0,control:0,read:0 " in line


def test_a_stop_sent_to_a_detached_task_is_control(counting, monkeypatch):
    monkeypatch.setattr(detached, "POLL_INTERVAL_SECONDS", 0)
    stops = iter([False, True])  # the entry check, then the first round of the loop
    outcome = _detached(
        [b"PADIEM_DETACHED:started\r\n", b"PADIEM_DETACHED:stopped\r\n"],
        cancel_probe=lambda: next(stops), user_mode=True,
    )
    assert outcome.termination == "cancelled"
    line, = counting()
    assert " user=start:1,status:0,output:0,ack:0,control:1,read:0 " in line


@pytest.mark.parametrize("user_mode, row", [(True, " user=start:1,"), (False, " system=start:1,")])
def test_a_synchronous_command_is_one_start_in_its_own_mode(counting, user_mode, row):
    executor = SimpleNamespace(_command_port=SimpleNamespace(
        run_command=lambda **_: MeshCentralCommandOutcome("exited", 0, b"")))
    dispatch = SimpleNamespace(node_ref="pc-a", shell_detached=None, user_mode=user_mode)
    run_dispatch_command(executor, dispatch, renew_path="/renew", command="whoami")
    line, = counting()
    assert " exchanges=1 " in line and row in line


@pytest.mark.parametrize("action, row", [("ack", "ack:1,control:0"), ("stop", "ack:0,control:1")])
def test_the_helper_acknowledgement_and_stop_are_counted(counting, action, row):
    calls = []
    executor = SimpleNamespace(
        build_user_helper_pipe_client_ps=lambda **_: "client",
        _node_execution_lock=lambda _dispatch: threading.Lock(),
        _command_port=SimpleNamespace(
            run_command=lambda **options: calls.append(options) or _answer(b"{}")),
    )
    dispatch = SimpleNamespace(node_ref="pc-a", dispatch_id=DISPATCH_ID, shell_detached=True)
    _control_exchange(executor, dispatch, {}, "e" * 64, action, token="a" * 32 if action == "ack" else "")
    # The exchange itself is what it was: one call, still without a phase observer.
    assert len(calls) == 1 and calls[0]["phase_observer"] is None
    line, = counting()
    assert " user=start:0,status:0,output:0," + row + ",read:0 " in line


def _console_calls():
    """(file, counted?, kind literal or None) for every call that reaches the console port."""
    found = []
    for path in sorted(SOURCES.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if ".run_command(" not in text:
            continue
        tree = ast.parse(text)
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "run_command"):
                continue
            label, scope = None, node
            while label is None and scope in parents:
                scope = parents[scope]
                if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                    break
                if isinstance(scope, ast.With):
                    label = next((
                        item.context_expr for item in scope.items
                        if isinstance(item.context_expr, ast.Call)
                        and getattr(item.context_expr.func, "id", "") == "console_exchange"
                    ), None)
            kind = label.args[0].value if label and isinstance(label.args[0], ast.Constant) else None
            found.append((path.name, label is not None, kind))
    return found


def test_every_console_exchange_in_the_source_is_counted():
    calls = _console_calls()
    files = {name for name, _, _ in calls}
    assert {
        "local_agent_meshcentral_detached.py", "local_agent_oracle_background_shell.py",
        "local_agent_oracle_mesh_executor.py", "local_agent_oracle_user_mode.py",
    } <= files, "the search no longer finds the known console exchanges"
    uncounted = sorted({name for name, counted, _ in calls if not counted})
    assert uncounted == [], (
        "wrap the new console exchange in console_exchange(...) so the minute line counts it: %s" % uncounted)
    reads = [kind for name, _, kind in calls if name == "local_agent_oracle_mesh_executor.py"]
    assert reads and set(reads) == {"read"}, "the executor's own console exchanges are the read lane's"


def test_the_service_loop_turns_the_counter_on_and_off_again(monkeypatch):
    seen = []
    monkeypatch.setattr(concurrency, "_serial_round",
                        lambda _executor, _idle: seen.append(minute_line.active()))
    assert not minute_line.active()
    concurrency.run_service_loop(object(), {}, idle=0, environ={})
    assert seen == [True] and not minute_line.active()

    class _Stop(Exception):
        pass

    def stopped(_executor, _idle):
        raise _Stop()

    monkeypatch.setattr(concurrency, "_serial_round", stopped)
    with pytest.raises(_Stop):
        concurrency.run_service_loop(object(), {}, idle=0, environ={})
    assert not minute_line.active()
    assert all(thread.name != minute_line.THREAD_NAME for thread in threading.enumerate())


def test_a_finished_minute_is_printed_without_being_asked(monkeypatch):
    assert minute_line._until_next_minute(lambda: MINUTE + 59.0) == 1.5
    assert minute_line._until_next_minute(lambda: float(MINUTE)) == 60.5
    monkeypatch.setattr(minute_line, "_until_next_minute", lambda _now: 0.01)
    printed = threading.Event()
    lines, clock = [], _Clock()

    def emit(line):
        lines.append(line)
        printed.set()

    with minute_line.reporting(emit=emit, now=clock):
        with minute_line.console_exchange("ack", "pc-a", True):
            pass
        clock.at += 60
        assert printed.wait(WAIT), "the finished minute was never printed"
    assert len(lines) == 1
    assert " user=start:0,status:0,output:0,ack:1,control:0,read:0 " in lines[0]
