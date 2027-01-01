"""New desktop actions are exercised through the inert Windows stand-in only."""
from __future__ import annotations

from desktop_stand_in import StandIn, desktop_action
from claw_connect.helper_desktop_input import act


def test_unknown_drag_is_refused_without_input():
    win = StandIn()
    got = act(win, desktop_action("drag", 20, 30), sleep=lambda _: None)
    assert got.state == "not_executed" and not win.pressed()


def test_double_click_sends_two_left_pairs_in_one_input_call():
    win = StandIn()
    got = act(win, desktop_action("double_click", 20, 30), sleep=lambda _: None)
    assert got.state == "acted"
    assert win.calls == 2  # one pointer move and one atomic four-event button batch
    assert [event for event in win.sent if event[0] == "button"] == [
        ("button", "left", False), ("button", "left", True),
        ("button", "left", False), ("button", "left", True),
    ]


def test_right_click_sends_right_button():
    win = StandIn()
    got = act(win, desktop_action("right_click", 20, 30), sleep=lambda _: None)
    assert got.state == "acted"
    assert [event for event in win.sent if event[0] == "button"] == [
        ("button", "right", False), ("button", "right", True),
    ]


def test_scroll_uses_checked_coordinates():
    win = StandIn()
    got = act(win, desktop_action("scroll", 20, 30, direction="up", steps=2), sleep=lambda _: None)
    assert got.state == "acted" and ("wheel", 240, False) in win.sent
