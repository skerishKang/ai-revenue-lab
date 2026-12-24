"""#9124 desktop: an input is begun once, each step waits for its stop look, and nothing private is said."""
from __future__ import annotations

import base64
import json
import logging
import threading

import pytest

from desktop_stand_in import LOOK, StandIn, click, keys, typed

from claw_connect import helper_desktop_step as steps
from claw_connect.helper_desktop_step import StartMarks, run_desktop_step, run_desktop_steps, serve_desktop_step

LATER, NOW = 2_000, 1_000


@pytest.fixture
def marks(tmp_path):
    return StartMarks(tmp_path / "marks", now=lambda: NOW)


def _run(request, win, marks, confirm=lambda: "running", expires=LATER, **more):
    return run_desktop_step(request, win=win, marks=marks, confirm=confirm, expires=expires, **more)


def _files(marks):
    return sorted(path.name for path in marks._directory.glob("*"))


@pytest.mark.parametrize("request_", [click(5, 5), keys("enter"), typed("비밀")], ids=["click", "keys", "type"])
def test_an_input_met_twice_is_done_once(request_, marks):
    win = StandIn()
    assert _run(request_, win, marks).state == "acted"
    sent = list(win.sent)
    # Again by this helper, and by the one that starts after a crash: same folder, new object.
    for again in (marks, StartMarks(marks._directory, now=lambda: NOW)):
        got = _run(request_, win, again)
        assert (got.state, got.reason) == ("unknown", "already_started")
    assert win.sent == sent


def test_a_half_done_text_is_not_done_again(marks):
    win = StandIn()
    win.accept = {2: 0}
    assert _run(typed("가나"), win, marks).state == "unknown"
    assert _run(typed("가나"), win, marks).reason == "already_started"


def test_a_helper_that_died_after_the_mark_leaves_an_unknown(marks):
    win = StandIn()
    win.before_send = lambda call: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        _run(keys("enter"), win, marks)
    win.before_send = lambda call: None
    assert _run(keys("enter"), win, marks).reason == "already_started"


def test_an_input_that_certainly_did_nothing_may_come_again(marks):
    win = StandIn()
    win.states = ["screen_locked", None]
    assert _run(keys("enter"), win, marks).reason == "screen_locked" and _files(marks) == []
    assert _run(keys("enter"), win, marks).state == "acted"


def test_a_capture_may_run_again_and_leaves_no_mark(marks):
    win = StandIn()
    assert [_run(LOOK, win, marks).state for _ in range(2)] == ["captured", "captured"]
    assert not marks._directory.exists()


def test_no_mark_no_input(tmp_path):
    (tmp_path / "file").write_text("x")
    win = StandIn()
    got = _run(keys("enter"), win, StartMarks(tmp_path / "file", now=lambda: NOW))
    assert (got.state, got.reason, win.sent) == ("not_executed", "start_mark_failed", [])


def test_marks_go_when_their_job_can_no_longer_come(marks):
    first, second = "dsp_" + "1" * 32, "dsp_" + "2" * 32
    assert marks.begin(first, LATER) and not marks.begin(first, LATER)
    (marks._directory / ("dsp_" + "3" * 32 + ".desktop-started")).write_text("")
    later = StartMarks(marks._directory, now=lambda: LATER + 1)
    assert later.begin(second, LATER + 9)
    assert [name[4] for name in _files(marks)] == ["2", "3"]  # an unreadable mark still says "begun"
    win = StandIn()
    assert _run(keys("enter"), win, marks, expires=NOW - 1).reason == "job_expired" and win.sent == []


@pytest.mark.parametrize("said, state, reason", [
    ("cancelled", "cancelled", "stopped"), ("unconfirmed", "not_executed", "cancel_query_unconfirmed"),
    (None, "not_executed", "cancel_query_unconfirmed")])
def test_only_a_confirmed_running_begins(marks, said, state, reason):
    win = StandIn()
    for request in (keys("enter"), LOOK):
        got = _run(request, win, marks, confirm=lambda: said)
        assert (got.state, got.reason, win.sent) == (state, reason, [])


def test_a_stop_look_that_breaks_is_no_confirmation(marks):
    def broken():
        raise RuntimeError("down")

    assert _run(keys("enter"), StandIn(), marks, confirm=broken).reason == "cancel_query_unconfirmed"


def test_steps_in_a_row_ask_before_each_and_end_at_the_stop(marks):
    asked, win = iter(["running", "running", "cancelled", "running"]), StandIn()
    rows = [LOOK, *(keys("enter", "dsp_" + digit * 32) for digit in "123")]
    got = run_desktop_steps(rows, win=win, marks=marks, expires=LATER, confirm=lambda: next(asked))
    assert [outcome.state for outcome in got] == ["captured", "acted", "cancelled"]
    assert len(win.sent) == 2 and next(asked) == "running"


def test_steps_in_a_row_end_at_the_first_that_failed(marks):
    win = StandIn()
    win.front = None
    got = run_desktop_steps([keys("enter"), LOOK], win=win, marks=marks, expires=LATER, confirm=lambda: "running")
    assert [outcome.reason for outcome in got] == ["no_target_window"]


def test_never_as_the_machine_account(marks, monkeypatch):
    monkeypatch.setattr(steps, "running_as_system", lambda: True)
    assert _run(LOOK, StandIn(), marks).reason == "not_user_session"


class _Sink:
    def __init__(self):
        self.frames, self.stop = [], threading.Event()

    def send(self, frame):
        self.frames.append(frame)
        return True


def _served(request, marks, win=None, confirm=lambda: "running"):
    sink = _Sink()
    serve_desktop_step(request, sink, win=win or StandIn(), marks=marks, expires=LATER, confirm=confirm)
    return sink.frames


def test_the_sink_hears_the_frame_and_the_end(marks):
    started, output, end = _served(LOOK, marks)
    raw = base64.b64decode(output["data_b64"])
    size = int.from_bytes(raw[:4], "big")
    assert started == {"status": "started"} and end == {"status": "ok", "exit_code": 0}
    assert json.loads(raw[4:4 + size])["state"] == "captured" and raw[4 + size:].startswith(b"\xff\xd8\xff")
    locked = StandIn()
    locked.states = ["screen_locked"]
    assert _served(LOOK, marks, locked)[-1] == {"status": "ok", "exit_code": 1}
    assert _served(LOOK, marks, confirm=lambda: "cancelled")[1:] == [{"status": "cancelled", "exit_code": None}]


def test_the_log_has_sizes_and_reasons_and_nothing_the_member_wrote(marks, caplog):
    caplog.set_level(logging.DEBUG)
    text = "아주 비밀스러운 글"
    win = StandIn()
    win.before_send = lambda call: (_ for _ in ()).throw(OSError(text)) if call == 3 else None
    frames = _served(typed(text), marks, win)
    said = caplog.text + "".join(base64.b64decode(f.get("data_b64", "")).decode("latin-1") for f in frames)
    assert "op=type state=unknown reason=input_failed chars=10" in caplog.text
    for part in ("비밀", "아주", text, text.encode("utf-8").decode("latin-1")):
        assert part not in said
    caplog.clear()
    _run(keys("ctrl+shift+f7", "dsp_" + "b" * 32), StandIn(), marks)
    _run(click(1234, 987, dispatch="dsp_" + "c" * 32), StandIn(), marks)
    assert "f7" not in caplog.text and "1234" not in caplog.text and "987" not in caplog.text
