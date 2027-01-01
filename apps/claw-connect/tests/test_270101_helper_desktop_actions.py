"""New desktop actions are exercised through the inert Windows stand-in only."""
from __future__ import annotations

from desktop_stand_in import StandIn, desktop_action, monitor
from claw_connect.helper_desktop_input import act
from claw_connect.helper_desktop_layout import Layout


def test_right_click_and_double_click_each_press_exactly_once_or_twice():
    for op, wanted in (("right_click", "right"), ("double_click", "left")):
        win = StandIn()
        got = act(win, desktop_action(op, 20, 30), sleep=lambda _: None)
        presses = [event for event in win.pressed() if event[0] == "button" and not event[2]]
        assert got.state == "acted" and len(presses) == (2 if op == "double_click" else 1)
        assert all(event[1] == wanted for event in presses)


def test_scroll_and_drag_use_checked_coordinates():
    win = StandIn()
    got = act(win, desktop_action("scroll", 20, 30, delta=120), sleep=lambda _: None)
    assert got.state == "acted" and ("wheel", 120, False) in win.sent
    win = StandIn()
    got = act(win, desktop_action("drag", 10, 20, end_x=30, end_y=40), sleep=lambda _: None)
    assert got.state == "acted" and win.pressed()[-2:] == [
        ("button", "left", False), ("button", "left", True)]


def test_drag_refuses_cross_monitor_end_and_releases_after_stop():
    layout = Layout((monitor(0, 0, 100, 100, 100, True), monitor(100, 0, 100, 100)))
    win = StandIn(layout)
    outside = desktop_action("drag", 10, 10, layout, end_x=150, end_y=10)
    got = act(win, outside, sleep=lambda _: None)
    assert got.state == "not_executed" and win.pressed() == []

    win = StandIn()
    calls = 0
    def stopped():
        nonlocal calls
        calls += 1
        return calls >= 3
    got = act(win, desktop_action("drag", 10, 10, end_x=40, end_y=40), stopped=stopped,
              sleep=lambda _: None)
    assert got.state in {"not_executed", "unknown"}
    assert not win.still_down()
